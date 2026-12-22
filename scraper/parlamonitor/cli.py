"""Command-line workflow for the Parlamonitor scraper.

Stages are individually runnable and idempotent (requirements SCR-1/SCR-2); a
whole run is guarded by a lockfile and writes an ingestion log (SCR-3). All
politeness/transport knobs come from the environment or flags, never hard-coded
(SCR-4 / OPS-4).

    # Proceedings: download + transform the current cycle's sittings
    python -m parlamonitor proceedings --cycle 43 ./data

    # Just re-run the (offline) transform over already-downloaded raw files
    python -m parlamonitor proceedings --cycle 43 --transform-only ./data

    # Representative registry (roster only, fast)
    python -m parlamonitor representatives --cycle 43 --no-details ./data

    # Full representative registry with per-MP detail + photos
    python -m parlamonitor representatives --cycle 43 --photos ./data

    # Backfill an already-scraped cycle with the MPs whose mandate ended mid-cycle
    # (REP-14) — reuses the details on file, so it costs a handful of requests
    python -m parlamonitor representatives --cycle 42 --only-new ./data

    # Bills (irományok) of the current cycle
    python -m parlamonitor bills --cycle 43 ./data

    # The 1994-98 irományok, which the API has none of: parsed off the static
    # archive parlament.hu still serves from that term
    python -m parlamonitor bills --cycle 35 --archive ./data

    # The document FILES behind those irományok — text extracted for NLP.
    # Off by default everywhere (it is ~870 MB of PDF per cycle); `--documents
    # text` keeps only the extracted text, which is ~4 MB.
    python -m parlamonitor documents --cycle 43 --documents text ./data

    # Nationality advocates (szószólók) — one cycle, or backfill every cycle
    python -m parlamonitor advocates --cycle 43 ./data
    python -m parlamonitor advocates --all-cycles ./data

    # Committees (bizottságok): bodies, membership, meetings and irományok
    python -m parlamonitor committees --cycle 43 ./data

    # The committees' reports on bills: what they said to each amendment point
    python -m parlamonitor committee-reports --cycle 43 ./data

    # Office holders (tisztségviselők): every office term with its real dates
    python -m parlamonitor officeholders ./data

    # The Aktuális page: the next sitting's order paper (napirend), parsed
    python -m parlamonitor aktualis ./data

    # Asset declarations filed in the EVNYR system (vagyonnyilatkozat-pub)
    python -m parlamonitor asset-declarations ./data

    # What each törvényjavaslat changes in the law (against njt.hu), how the
    # bill changed through its motions, and each amendment as a diff
    python -m parlamonitor law-changes --cycle 43 ./data
    python -m parlamonitor law-changes --cycle 43 --bill T/438 ./data
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import whisper_align
from .config import (DEFAULT_DOCUMENTS_PER_SYNC, DEFAULT_LAW_CHANGES_PER_SYNC,
                     DOCUMENT_RETENTIONS, Paths,
                     RuntimeConfig, documents_compression, documents_max_mb,
                     documents_retention, session_cycle, timing_backend,
                     whisper_language, whisper_model)
from .felicitas import FelicitasClient
from .http_client import CaptchaWall, HttpClient
from .lockfile import acquire
from .advocates.scrape import advocate_cycles, fetch_advocates, save_advocates
from .aktualis.scrape import fetch_aktualis, load_previous, save_aktualis
from .bills.legacy import CYCLE as ARCHIVE_CYCLE
from .bills.legacy import faction_ids_from_registries, fetch_legacy_bills
from .bills.scrape import DEFAULT_MAIN_TYPES, fetch_bills, save_bills
from .lawdiff.scrape import fetch_law_changes, save_law_changes, save_law_texts
from .committees.scrape import (fetch_committees, save_committees,
                                load_previous as load_committees_file)
from .committees.minutes_scrape import (fetch_minutes, meetings_with_minutes,
                                        save_minutes)
from .committees.reports_scrape import fetch_reports, save_reports
from .committees.videos import (fetch_videos, save_videos,
                                load_previous as load_videos_file)
from .committees.timing import (build_timing, save_timing,
                                load_previous as load_timing_file)
from .declarations.scrape import (fetch_declarations, save_declarations,
                                  load_previous as load_declarations_file)
from .documents.scrape import fetch_documents, load_registry
from .officeholders.scrape import fetch_office_holders, save_office_holders
from .votes.scrape import fetch_votes, save_votes
from .proceedings.scrape import download_period
from .proceedings.transform import transform_day
from .representatives.scrape import fetch_representatives, save_representatives
from .speaker_photos import fetch_nonroster_photos
from .sync import DEFAULT_REPS_MAX_AGE, latest_cycle, run_sync

logger = logging.getLogger("parlamonitor")


def _client(args) -> FelicitasClient:
    cfg = RuntimeConfig.from_env(
        sleep=args.sleep, retry_count=args.retry_count, proxy=args.proxy,
        captcha_retries=args.captcha_retries,
        ssh_host=args.ssh_host, ssh_port=args.ssh_port, ssh_user=args.ssh_user,
        ssh_key=args.ssh_key, ssh_known_hosts=args.ssh_known_hosts)
    return FelicitasClient(HttpClient(cfg))


def _resolve_range(felicitas: FelicitasClient, cycle: int, args) -> tuple[str, str]:
    ranges = felicitas.cycle_ranges()
    rng = ranges.get(cycle) or {}
    start = args.date_from or rng.get("start")
    end = args.date_to or rng.get("end") or datetime.now(timezone.utc).date().isoformat()
    if not start:
        raise SystemExit(f"Cannot resolve start date for cycle {cycle}; "
                         f"pass --from explicitly")
    return start, end


def _latest_cycle_or_none(felicitas: FelicitasClient) -> int | None:
    """The newest cycle upstream, or ``None`` when it can't be resolved. Only used
    to scope the Modal offload (``PARLAMONITOR_MODAL_CYCLES``), which then falls
    back to the newest cycle on disk — so a failure here must never abort the run.
    The client memoizes the underlying fetch, so in a normal scrape this is free."""
    try:
        return latest_cycle(felicitas)
    except Exception as e:
        logger.debug("Could not resolve the latest cycle (%s); the Modal scope "
                     "falls back to the newest cycle on disk", e)
        return None


def _write_log(paths: Paths, payload: dict) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    (paths.logs / f"ingest-{ts}.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False))


# --- transform stage -------------------------------------------------------

def _pending_builds(paths: Paths, *, force: bool,
                    cycle: int | None = None) -> list[str]:
    """Sessions whose session record is missing or older than its raw bundle (all,
    when ``force``), restricted to ``cycle`` when one is given. The align and
    transform stages act on this same set so their work stays in step.

    The scope matters because the data directory accumulates *every* cycle ever
    scraped: an unscoped sweep silently pulls archive sittings into a run asked to
    do one cycle, and since the align stage runs over the same set, that means
    hours of Whisper (or a metered Modal bill) on days the caller never named."""
    pending: list[str] = []
    for raw_path in sorted(paths.raw_plenary.glob("raw-*-day.json")):
        session = raw_path.name[len("raw-"):-len("-day.json")]
        if cycle is not None and session_cycle(session) != cycle:
            continue
        out_path = paths.session_file(session)
        if (not force and out_path.exists()
                and out_path.stat().st_mtime >= raw_path.stat().st_mtime):
            continue
        pending.append(session)
    return pending


def align_all(paths: Paths, sessions: list[str], *, backend: str, force: bool,
              latest_cycle: int | None = None) -> dict[str, list]:
    """Ensure a Whisper transcription is cached for each session's recording,
    returning ``{session: words}`` for those that have one (TIM-1). A no-op returning
    ``{}`` when the backend resolves to ``character`` or nothing needs building.

    ``latest_cycle`` scopes the (metered) Modal offload — see
    :func:`whisper_align.ensure_words`; without it the newest cycle on disk stands
    in, so backfilling an old cycle into an existing corpus is still recognised as
    out of scope."""
    days: list[tuple[str, str | None, str | None]] = []
    for session in sessions:
        try:
            raw = json.loads(paths.raw_day(session).read_text())
        except (OSError, ValueError):
            continue
        video = raw.get("video") or {}
        days.append((session, video.get("m3u8"), video.get("playseq")))
    if not days:
        return {}
    return whisper_align.ensure_words(
        paths, days, backend=backend, model=whisper_model(),
        language=whisper_language(), force=force, latest_cycle=latest_cycle)


def transform_all(paths: Paths, sessions: list[str], *,
                  words_by_session: dict[str, list] | None = None) -> list[str]:
    """Transform the given raw day bundles into session records, applying Whisper
    forced-alignment timing where a transcription is available for the session."""
    words_by_session = words_by_session or {}
    built: list[str] = []
    for session in sessions:
        raw_path = paths.raw_day(session)
        out_path = paths.session_file(session)
        raw = json.loads(raw_path.read_text())
        record = transform_day(raw, words=words_by_session.get(session))
        tmp = out_path.with_suffix(out_path.suffix + ".tmp")
        tmp.write_text(json.dumps(record, indent=2, ensure_ascii=False))
        tmp.replace(out_path)
        built.append(session)
        logger.info("Built %s: %d speeches (%s)", session,
                    record["meta"]["counts"]["speeches"],
                    record["meta"]["timingMethod"])
    return built


# --- subcommands -----------------------------------------------------------

def cmd_proceedings(args) -> None:
    paths = Paths(args.data_dir)
    paths.ensure()
    felicitas = _client(args)
    errors: list[str] = []
    downloaded: list[str] = []

    try:
        with acquire(paths.lockfile, force=args.force_lock):
            if not args.transform_only:
                start, end = _resolve_range(felicitas, args.cycle, args)
                logger.info("Downloading cycle %s sittings in [%s, %s]",
                            args.cycle, start, end)
                try:
                    downloaded = download_period(
                        felicitas, paths, args.cycle, start, end,
                        force=args.force, resolve_offsets=not args.no_offsets,
                        reuse_text=args.reuse_text,
                        allow_renumber=args.allow_renumber,
                        prune=not args.no_prune)
                except Exception as e:
                    logger.exception("Download failed")
                    errors.append(f"download: {e}")

            built = []
            words_by_session: dict[str, list] = {}
            if not args.download_only:
                pending = _pending_builds(paths, force=args.force,
                                          cycle=args.cycle)
                logger.info("Cycle %s: %d sitting(s) to build", args.cycle,
                            len(pending))
                if pending and not args.no_align:
                    try:
                        backend = args.timing_backend or timing_backend()
                        # Only the (metered) Modal path needs to know which cycle is
                        # the newest, so nothing else pays for the lookup.
                        latest = (_latest_cycle_or_none(felicitas)
                                  if whisper_align.resolve_backend(backend)
                                  == "whisper-modal" else None)
                        words_by_session = align_all(
                            paths, pending, backend=backend, force=args.force,
                            latest_cycle=latest)
                    except Exception as e:
                        logger.exception("Whisper alignment failed; falling back "
                                         "to positional timing")
                        errors.append(f"align: {e}")
                built = transform_all(paths, pending,
                                      words_by_session=words_by_session)
    finally:
        felicitas.close()

    _write_log(paths, {
        "command": "proceedings",
        "cycle": args.cycle,
        "ranAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "backend": "felicitas-json",
        "timingBackend": args.timing_backend or timing_backend(),
        "downloaded": downloaded,
        "built": built,
        "aligned": sorted(words_by_session),
        "errors": errors,
    })
    logger.info("Proceedings run done: %d downloaded, %d built, %d errors",
                len(downloaded), len(built), len(errors))
    if errors:
        sys.exit(1)


def cmd_representatives(args) -> None:
    paths = Paths(args.data_dir)
    paths.ensure()
    felicitas = _client(args)
    photos_dir = (paths.data / "media" / "photos") if args.photos else None

    # `--only-new` reuses the per-MP details already on file and spends requests
    # only on people the stored registry does not hold — how the MPs whose mandate
    # ended mid-cycle (REP-14) are backfilled into an already-scraped cycle without
    # re-fetching ~2 600 detail queries for the 199 sitting ones (SCR-4).
    previous = None
    if args.only_new:
        try:
            previous = json.loads(paths.representatives_file(args.cycle).read_text())
        except (OSError, ValueError) as e:
            sys.exit(f"representatives --only-new: no readable registry on file "
                     f"for cycle {args.cycle} ({e}); run a full scrape first")

    try:
        with acquire(paths.lockfile, force=args.force_lock):
            registry = fetch_representatives(
                felicitas, args.cycle,
                details=not args.no_details, limit=args.limit,
                photos_dir=photos_dir, link_wikidata=not args.no_wikidata,
                changes=not args.no_changes, previous=previous)
            save_representatives(paths, args.cycle, registry)
    finally:
        felicitas.close()

    _write_log(paths, {
        "command": "representatives",
        "cycle": args.cycle,
        "ranAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "count": registry["meta"]["count"],
        "departed": registry["meta"]["departed"],
        "detailsReused": registry["meta"]["detailsReused"],
        "withDetails": registry["meta"]["withDetails"],
    })


def cmd_advocates(args) -> None:
    """Scrape the nationality-advocate registry (nemzetiségi szószólók).

    ``--cycle`` does one cycle; ``--all-cycles`` backfills every cycle that has
    advocates (cycle 40 onward), which is what an already-scraped corpus needs to
    catch up — the sittings themselves are untouched, since the advocates already
    appear in them as speakers under the very ids this registry is keyed by.
    Portraits are downloaded by default: there are only ~13 advocates per cycle,
    so it costs a handful of requests and is what makes their profiles look like
    an MP's."""
    paths = Paths(args.data_dir)
    paths.ensure()
    felicitas = _client(args)
    photos_dir = None if args.no_photos else (paths.data / "media" / "photos")
    written: list[dict] = []

    try:
        with acquire(paths.lockfile, force=args.force_lock):
            if args.all_cycles:
                cycles = advocate_cycles(felicitas)
            elif args.cycle is not None:
                cycles = [args.cycle]
            else:
                sys.exit("advocates: pass --cycle N or --all-cycles")
            for cycle in cycles:
                registry = fetch_advocates(
                    felicitas, cycle, details=not args.no_details,
                    limit=args.limit, photos_dir=photos_dir,
                    link_wikidata=not args.no_wikidata)
                # A cycle that legitimately has none (or one whose query came back
                # empty) is not written: an empty registry file would only teach the
                # loader to forget the advocates it already holds for that cycle.
                if not registry["data"]:
                    logger.info("Cycle %s has no advocates; nothing written", cycle)
                    continue
                save_advocates(paths, cycle, registry)
                written.append({"cycle": cycle, "count": registry["meta"]["count"]})
    finally:
        felicitas.close()

    _write_log(paths, {
        "command": "advocates",
        "ranAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cycles": written,
        "withDetails": not args.no_details,
    })
    logger.info("Advocates: wrote %d cycle registr(y/ies) — %s",
                len(written), written)


def cmd_officeholders(args) -> None:
    """Scrape the office-holder registry (tisztségviselők): every government /
    House office term with its real start and end date.

    Cycle-less and cheap (a handful of paged requests for the whole archive), and
    the only source that dates the office of a **non-MP** minister or state
    secretary — who is in no roster, so nothing else does."""
    paths = Paths(args.data_dir)
    paths.ensure()
    felicitas = _client(args)
    registry = None
    try:
        with acquire(paths.lockfile, force=args.force_lock):
            registry = fetch_office_holders(felicitas, as_of=args.as_of)
            # An empty registry is never written: it would only teach the loader to
            # forget the office terms it already holds (cf. the advocates stage).
            if registry["data"]:
                save_office_holders(paths, registry)
            else:
                logger.warning("Office-holder registry came back empty; "
                               "nothing written")
    finally:
        felicitas.close()

    meta = (registry or {}).get("meta", {})
    _write_log(paths, {
        "command": "officeholders",
        "ranAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "asOf": meta.get("asOf"),
        "people": meta.get("count", 0),
        "terms": meta.get("terms", 0),
    })
    logger.info("Office holders: %s people, %s office terms",
                meta.get("count", 0), meta.get("terms", 0))


def cmd_bills(args) -> None:
    paths = Paths(args.data_dir)
    paths.ensure()
    if args.archive:
        return _cmd_bills_archive(args, paths)
    felicitas = _client(args)
    main_types = (tuple(t.strip() for t in args.main_types.split(",") if t.strip())
                  if args.main_types else DEFAULT_MAIN_TYPES)

    try:
        with acquire(paths.lockfile, force=args.force_lock):
            registry = fetch_bills(felicitas, args.cycle, main_types=main_types,
                                   with_detail=not args.no_detail,
                                   cache_path=paths.bills_file(args.cycle),
                                   force=args.force)
            save_bills(paths, args.cycle, registry)
    finally:
        felicitas.close()

    _write_log(paths, {
        "command": "bills",
        "cycle": args.cycle,
        "ranAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mainTypes": list(main_types) if main_types else "all",
        "count": registry["meta"]["count"],
        "detailFetched": registry["meta"].get("detailFetched"),
        "detailReused": registry["meta"].get("detailReused"),
    })


def cmd_documents(args) -> None:
    """Mirror the cycle's iromány document files and extract their text (DOC-1).

    Reads the links out of the saved ``bills-<cycle>.json``, so it is always run
    *after* ``bills``. It stores nothing unless asked to: retention defaults to
    ``off`` (``PARLAMONITOR_DOCUMENTS``), which is what keeps the live server's
    disk usage unchanged while a dev box opts in with ``--documents text``."""
    paths = Paths(args.data_dir)
    paths.ensure()
    retention = args.documents or documents_retention()
    if retention == "off":
        logger.info("Document mirroring is off (PARLAMONITOR_DOCUMENTS / "
                    "--documents); nothing downloaded or stored")
        return
    compression = args.documents_compression or documents_compression()
    max_mb = documents_max_mb() if args.documents_max_mb is None \
        else args.documents_max_mb

    registry = load_registry(paths, args.cycle)
    http = HttpClient(RuntimeConfig.from_env(
        sleep=args.sleep, retry_count=args.retry_count, proxy=args.proxy,
        captcha_retries=args.captcha_retries, ssh_host=args.ssh_host,
        ssh_port=args.ssh_port, ssh_user=args.ssh_user, ssh_key=args.ssh_key,
        ssh_known_hosts=args.ssh_known_hosts))
    try:
        with acquire(paths.lockfile, force=args.force_lock):
            meta = fetch_documents(http, paths, args.cycle, registry,
                                   retention=retention, compression=compression,
                                   max_mb=max_mb, force=args.force,
                                   limit=args.limit)
    finally:
        http.close()

    _write_log(paths, {"command": "documents",
                       "ranAt": datetime.now(timezone.utc).isoformat(
                           timespec="seconds"),
                       **meta})


def cmd_law_changes(args) -> None:
    """What each törvényjavaslat changes (BILL-14..16).

    Reads the documents out of the saved ``bills-<cycle>.json``, so it is run
    *after* ``bills``. Not capped unless ``--limit`` is given (a sync pass is);
    every document and njt.hu state it reads is cached, so a re-run fetches only
    what is new, and ``--bill`` recomputes just the bills named."""
    paths = Paths(args.data_dir)
    paths.ensure()
    registry = load_registry(paths, args.cycle)
    http = HttpClient(RuntimeConfig.from_env(
        sleep=args.sleep, retry_count=args.retry_count, proxy=args.proxy,
        captcha_retries=args.captcha_retries, ssh_host=args.ssh_host,
        ssh_port=args.ssh_port, ssh_user=args.ssh_user, ssh_key=args.ssh_key,
        ssh_known_hosts=args.ssh_known_hosts))
    try:
        with acquire(paths.lockfile, force=args.force_lock):
            result = fetch_law_changes(http, paths, args.cycle, registry,
                                       limit=args.limit, force=args.force,
                                       only=set(args.bill) if args.bill else None)
            save_law_changes(paths, args.cycle, result)
            save_law_texts(paths, args.cycle, result)
    finally:
        http.close()

    _write_log(paths, {"command": "law-changes", "cycle": args.cycle,
                       "ranAt": datetime.now(timezone.utc).isoformat(
                           timespec="seconds"),
                       **(result["meta"].get("counts") or {})})


def cmd_aktualis(args) -> None:
    """Read the Aktuális page and the napirend PDF behind it (NR-1).

    Cycle-less and cheap: one HTML request, plus the PDF only when the House has
    published a new one since the last run. Safe to poll often — which is the
    point, since what it carries is a *schedule*, and a schedule is only worth
    anything before it happens."""
    paths = Paths(args.data_dir)
    paths.ensure()
    http = HttpClient(RuntimeConfig.from_env(
        sleep=args.sleep, retry_count=args.retry_count, proxy=args.proxy,
        captcha_retries=args.captcha_retries, ssh_host=args.ssh_host,
        ssh_port=args.ssh_port, ssh_user=args.ssh_user, ssh_key=args.ssh_key,
        ssh_known_hosts=args.ssh_known_hosts))
    try:
        with acquire(paths.lockfile, force=args.force_lock):
            registry = fetch_aktualis(http, previous=load_previous(paths),
                                      force=args.force)
            save_aktualis(paths, registry)
    finally:
        http.close()

    _write_log(paths, {"command": "aktualis",
                       "ranAt": datetime.now(timezone.utc).isoformat(
                           timespec="seconds"),
                       **registry["meta"]})


def cmd_asset_declarations(args) -> None:
    """Read the EVNYR asset-declaration system's daily snapshot (REP-18).

    Cycle-less: the snapshot is every public declaration the system holds, MPs
    and non-MP officials alike. A hand run reads every declaration page it needs
    in one go; `sync` paces the same work over several passes."""
    paths = Paths(args.data_dir)
    paths.ensure()
    http = HttpClient(RuntimeConfig.from_env(
        sleep=args.sleep, retry_count=args.retry_count, proxy=args.proxy,
        captcha_retries=args.captcha_retries, ssh_host=args.ssh_host,
        ssh_port=args.ssh_port, ssh_user=args.ssh_user, ssh_key=args.ssh_key,
        ssh_known_hosts=args.ssh_known_hosts))
    try:
        with acquire(paths.lockfile, force=args.force_lock):
            previous = load_declarations_file(paths)
            registry = fetch_declarations(http, previous=previous, force=args.force,
                                          page_limit=args.page_limit)
            # An empty snapshot is never written over a non-empty one: it would
            # only teach the loader to forget every declaration it holds (cf. the
            # office-holder stage).
            if registry["data"] or not (previous or {}).get("data"):
                save_declarations(paths, registry)
            else:
                logger.warning("EVNYR snapshot lists no declarations; the %d on "
                               "file are kept", len(previous["data"]))
    finally:
        http.close()

    _write_log(paths, {"command": "asset-declarations",
                       "ranAt": datetime.now(timezone.utc).isoformat(
                           timespec="seconds"),
                       **registry["meta"]})


def _cmd_bills_archive(args, paths: Paths) -> None:
    """``bills --archive``: cycle 35 off the static 1994-98 site, which is the
    only place those irományok exist (the Felicitas API returns none)."""
    if args.cycle != ARCHIVE_CYCLE:
        raise SystemExit(f"--archive only covers cycle {ARCHIVE_CYCLE} "
                         f"(1994-98); got --cycle {args.cycle}")
    cfg = RuntimeConfig.from_env(
        sleep=args.sleep, retry_count=args.retry_count, proxy=args.proxy,
        captcha_retries=args.captcha_retries,
        ssh_host=args.ssh_host, ssh_port=args.ssh_port, ssh_user=args.ssh_user,
        ssh_key=args.ssh_key, ssh_known_hosts=args.ssh_known_hosts)
    # Faction ids come off every MP registry on disk, not just cycle 35's — see
    # faction_ids_from_registries.
    registries = sorted(paths.processed.glob("representatives-*.json"))
    faction_ids = faction_ids_from_registries(registries)
    if not faction_ids:
        logger.warning("No representatives-*.json in %s, so submitters get no "
                       "faction link; run the representatives stage first",
                       paths.processed)

    with HttpClient(cfg) as http:
        with acquire(paths.lockfile, force=args.force_lock):
            registry = fetch_legacy_bills(
                http, with_detail=not args.no_detail,
                with_motions=not args.no_motions,
                with_speakers=args.speakers,
                cache_path=paths.bills_file(ARCHIVE_CYCLE),
                force=args.force, faction_ids=faction_ids, limit=args.limit)
            save_bills(paths, ARCHIVE_CYCLE, registry)

    meta = registry["meta"]
    _write_log(paths, {
        "command": "bills",
        "cycle": ARCHIVE_CYCLE,
        "source": meta["source"],
        "ranAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "count": meta["count"],
        "detailFetched": meta.get("detailFetched"),
        "detailReused": meta.get("detailReused"),
        "withMotions": meta.get("withMotions"),
        "withSpeakers": meta.get("withSpeakers"),
    })


def cmd_votes(args) -> None:
    paths = Paths(args.data_dir)
    paths.ensure()
    felicitas = _client(args)

    try:
        with acquire(paths.lockfile, force=args.force_lock):
            start, end = _resolve_range(felicitas, args.cycle, args)
            registry = fetch_votes(felicitas, args.cycle, start, end,
                                   with_detail=not args.no_detail,
                                   cache_path=paths.votes_file(args.cycle),
                                   force=args.force)
            save_votes(paths, args.cycle, registry)
    finally:
        felicitas.close()

    _write_log(paths, {
        "command": "votes",
        "cycle": args.cycle,
        "ranAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "count": registry["meta"]["count"],
        "detailFetched": registry["meta"].get("detailFetched"),
        "detailReused": registry["meta"].get("detailReused"),
    })


def cmd_committees(args) -> None:
    paths = Paths(args.data_dir)
    paths.ensure()
    felicitas = _client(args)

    try:
        with acquire(paths.lockfile, force=args.force_lock):
            start, end = _resolve_range(felicitas, args.cycle, args)
            registry = fetch_committees(
                felicitas, args.cycle, start, end,
                with_detail=not args.no_detail, as_of=args.as_of,
                # Only read when the detail is skipped, but always passed: the
                # stage decides, not the caller.
                previous=load_committees_file(paths, args.cycle))
            save_committees(paths, args.cycle, registry)
    finally:
        felicitas.close()

    _write_log(paths, {
        "command": "committees",
        "cycle": args.cycle,
        "ranAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        **registry["meta"]["counts"],
    })


def cmd_committee_minutes(args) -> None:
    """Read the cycle's committee jegyzőkönyv PDFs into a parsed record (BIZ-15).

    Reads the meeting list out of the saved ``committees-<cycle>.json``, so it
    is always run *after* ``committees``. The stored text is the cache: a
    re-run re-parses from disk and fetches only what is new (SCR-2), and
    ``--limit`` paces a first pass over a full cycle across several runs."""
    paths = Paths(args.data_dir)
    paths.ensure()
    registry = load_committees_file(paths, args.cycle)
    if not registry:
        raise SystemExit(
            f"No committees-{args.cycle}.json under {paths.processed}; run "
            f"`committees --cycle {args.cycle}` first")
    meetings = meetings_with_minutes(registry)
    if not meetings:
        logger.info("Cycle %s: no meeting in the registry published minutes",
                    args.cycle)
        return

    http = HttpClient(RuntimeConfig.from_env(
        sleep=args.sleep, retry_count=args.retry_count, proxy=args.proxy,
        captcha_retries=args.captcha_retries, ssh_host=args.ssh_host,
        ssh_port=args.ssh_port, ssh_user=args.ssh_user, ssh_key=args.ssh_key,
        ssh_known_hosts=args.ssh_known_hosts))
    try:
        with acquire(paths.lockfile, force=args.force_lock):
            parsed = fetch_minutes(http, paths, args.cycle, meetings,
                                   limit=args.limit, force=args.force,
                                   keep_pdf=args.keep_pdf)
            save_minutes(paths, args.cycle, parsed)
    finally:
        http.close()

    _write_log(paths, {"command": "committee-minutes", "cycle": args.cycle,
                       "ranAt": datetime.now(timezone.utc).isoformat(
                           timespec="seconds"),
                       **parsed["meta"]["counts"]})


def cmd_committee_reports(args) -> None:
    """Read the committees' reports on the cycle's bills (BIZ-36).

    The list comes from the saved ``bills-<cycle>.json`` (every report is a
    dependent motion of its bill), so it runs after ``bills``. The stored
    extraction is the cache: a re-run parses from disk and fetches only what is
    new (SCR-2)."""
    paths = Paths(args.data_dir)
    paths.ensure()
    registry = load_registry(paths, args.cycle)
    http = None if args.offline else HttpClient(RuntimeConfig.from_env(
        sleep=args.sleep, retry_count=args.retry_count, proxy=args.proxy,
        captcha_retries=args.captcha_retries, ssh_host=args.ssh_host,
        ssh_port=args.ssh_port, ssh_user=args.ssh_user, ssh_key=args.ssh_key,
        ssh_known_hosts=args.ssh_known_hosts))
    try:
        with acquire(paths.lockfile, force=args.force_lock):
            result = fetch_reports(http, paths, args.cycle, registry,
                                   limit=args.limit, force=args.force)
            save_reports(paths, args.cycle, result)
    finally:
        if http:
            http.close()
    _write_log(paths, {"command": "committee-reports", "cycle": args.cycle,
                       "ranAt": datetime.now(timezone.utc).isoformat(
                           timespec="seconds"),
                       **result["meta"]["counts"]})


def cmd_committee_videos(args) -> None:
    """Read the Országgyűlés YouTube channel into a video registry (BIZ-16).

    Cycle-less: the channel is one stream of recordings covering every cycle it
    has existed for, and which committee a video belongs to is decided when the
    loader matches it, not here."""
    paths = Paths(args.data_dir)
    paths.ensure()
    http = HttpClient(RuntimeConfig.from_env(
        sleep=args.sleep, retry_count=args.retry_count, proxy=args.proxy,
        captcha_retries=args.captcha_retries, ssh_host=args.ssh_host,
        ssh_port=args.ssh_port, ssh_user=args.ssh_user, ssh_key=args.ssh_key,
        ssh_known_hosts=args.ssh_known_hosts))
    try:
        with acquire(paths.lockfile, force=args.force_lock):
            registry = fetch_videos(http, channel=args.channel,
                                    backfill=args.backfill,
                                    previous=load_videos_file(paths))
            save_videos(paths, registry)
    finally:
        http.close()

    _write_log(paths, {"command": "committee-videos",
                       "ranAt": datetime.now(timezone.utc).isoformat(
                           timespec="seconds"),
                       **registry["meta"]["counts"]})


def cmd_committee_timing(args) -> None:
    """Time committee sittings' sentences against their recordings (BIZ-30).

    Works on the sittings that have both a parsed jegyzőkönyv and a YouTube
    recording, so it runs after ``committee-minutes`` and ``committee-videos``.
    It makes no parlament.hu request at all: the audio comes from YouTube and
    the words are cached per video, so a repeat run transcribes nothing."""
    paths = Paths(args.data_dir)
    paths.ensure()
    with acquire(paths.lockfile, force=args.force_lock):
        registry = build_timing(
            paths, backend=args.timing_backend or timing_backend(),
            force=args.force, meetings=set(args.meeting) if args.meeting else None,
            previous=load_timing_file(paths))
        save_timing(paths, registry)
    _write_log(paths, {"command": "committee-timing",
                       "ranAt": datetime.now(timezone.utc).isoformat(
                           timespec="seconds"),
                       **registry["meta"]["counts"]})


def _documents_summary(documents) -> object:
    """The document stage's line in a sync summary: ``False`` when it is off (the
    default), else just the counts that say whether the pass did any work — the
    full manifest meta belongs in the ingest log, not in a one-line status.

    ``pending`` rides along because a paced pass is *supposed* to stop early:
    without it a run that fetched its budget and quit looks the same as one that
    finished the cycle, and there would be nothing in the log saying the backlog
    is still coming down."""
    if not documents:
        return False
    return {k: documents.get(k) for k in
            ("fetched", "reused", "pending", "errors", "bytesStored")}


def cmd_sync(args) -> None:
    """Low-load continuous sync of the latest cycle (SCR-2/SCR-4).

    Cheaply checks parlament.hu and re-scrapes only what changed, refreshing the
    processed JSON. The DB is brought up to date separately by the loader's
    incremental ``--update`` (kept decoupled so either half can run alone)."""
    paths = Paths(args.data_dir)
    paths.ensure()
    felicitas = _client(args)
    reps_max_age = (args.reps_max_age if args.reps_max_age is not None
                    else float(os.environ.get("PARLAMONITOR_SYNC_REPS_MAX_AGE",
                                              DEFAULT_REPS_MAX_AGE)))
    try:
        with acquire(paths.lockfile, force=args.force_lock):
            cycle = args.cycle or latest_cycle(felicitas)
            logger.info("Sync check for latest cycle %s", cycle)
            summary = run_sync(
                felicitas, paths, cycle, force=args.force,
                no_detail=args.no_detail, no_offsets=args.no_offsets,
                reps_max_age=reps_max_age, skip_bills=args.skip_bills,
                skip_votes=args.skip_votes,
                skip_committees=args.skip_committees,
                skip_reps=args.skip_reps,
                skip_advocates=args.skip_advocates,
                skip_office_holders=args.skip_officeholders,
                skip_aktualis=args.skip_aktualis,
                skip_asset_declarations=args.skip_asset_declarations,
                documents=args.documents,
                documents_compression=args.documents_compression,
                documents_max_mb=args.documents_max_mb,
                documents_limit=args.documents_per_pass,
                skip_law_changes=args.skip_law_changes,
                law_changes_limit=args.law_changes_per_pass)
            # Top up portraits for non-roster speakers of this cycle (ministers /
            # nationality advocates who aren't in the MP roster). Cheap on an idle
            # poll: already-downloaded ids are skipped and 404s are negative-cached,
            # so only a genuinely new speaker triggers a request.
            try:
                summary["speakerPhotos"] = fetch_nonroster_photos(
                    felicitas, paths, cycle)
            except Exception as e:  # never let a photo hiccup fail the sync (SCR-5)
                logger.warning("non-roster photo top-up failed: %s", e)
    finally:
        felicitas.close()

    _write_log(paths, {"command": "sync", **summary,
                       "ranAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       "backend": "felicitas-json"})
    logger.info("Sync done: %d sitting(s) changed, %d removed, bills=%s votes=%s "
                "reps=%s advocates=%s docs=%s, %d error(s)",
                len(summary["sessions"]), len(summary["removedSessions"]),
                summary["bills"], summary["votes"],
                summary["representatives"], summary["advocates"],
                _documents_summary(summary["documents"]),
                len(summary["errors"]))
    # Machine-readable one-liner for a wrapping script / cron log.
    print(json.dumps({"changed": summary["changed"],
                      "sessions": summary["sessions"],
                      "removedSessions": summary["removedSessions"],
                      "bills": summary["bills"], "votes": summary["votes"],
                      "representatives": summary["representatives"],
                      "advocates": summary["advocates"],
                      "documents": _documents_summary(summary["documents"]),
                      "errors": summary["errors"]}))
    if summary["errors"]:
        sys.exit(1)


def cmd_speaker_photos(args) -> None:
    """Download portraits for speakers who aren't in the MP roster (REP-2).

    Ministers and nationality advocates (nemzetiségi szószólók) speak in plenary
    but aren't in the roster, so they otherwise show only a placeholder. This
    fetches whatever portrait the image resource has for each (advocates resolve;
    portrait-less ministers 404 and are negative-cached). The loader wires the
    on-disk file onto the person row on the next build/update."""
    paths = Paths(args.data_dir)
    paths.ensure()
    felicitas = _client(args)
    try:
        result = fetch_nonroster_photos(felicitas, paths, args.cycle)
    finally:
        felicitas.close()
    print(json.dumps(result))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="parlamonitor",
                                description="Parlamonitor scraper")
    p.add_argument("--debug", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    def _common(sp, *, cycle_required=True):
        sp.add_argument("data_dir", type=Path, help="output data directory")
        sp.add_argument("--cycle", type=int, required=cycle_required, default=None,
                        help="electoral cycle number (e.g. 43)")
        sp.add_argument("--sleep", type=float, default=None,
                        help="politeness delay between requests (s)")
        sp.add_argument("--retry-count", type=int, default=None)
        sp.add_argument("--captcha-retries", type=int, default=None,
                        help="how many 10-minute retries to spend waiting out a "
                             "CAPTCHA (rate-limit) wall before abandoning the "
                             "run (default 9, i.e. ~1.5h)")
        sp.add_argument("--proxy", type=str, default=None)
        sp.add_argument("--ssh-host", default=None,
                        help="route parlament.hu traffic through this SSH host "
                             "(needs --ssh-user and --ssh-key)")
        sp.add_argument("--ssh-port", type=int, default=None,
                        help="SSH port (default 22)")
        sp.add_argument("--ssh-user", default=None, help="SSH username")
        sp.add_argument("--ssh-key", default=None,
                        help="path to the SSH private key")
        sp.add_argument("--ssh-known-hosts", default=None,
                        help="known_hosts file (default: trust on first use)")
        sp.add_argument("--force-lock", action="store_true",
                        help="run even while another run holds the lockfile")

    def _documents_opts(sp):
        """Retention knobs for the iromány document mirror (DOC-1).

        Shared by `documents` and `sync` so the stage is configured the same way
        whichever runs it. All three default to ``None`` → fall back to the
        environment, whose own default is `off`: nothing is stored unless this
        run was explicitly told to store it."""
        sp.add_argument("--documents", choices=DOCUMENT_RETENTIONS, default=None,
                        help="what to keep of each iromány document file: "
                             "off (default) | text (extracted text only, ~4 MB "
                             "per cycle) | pdf (~870 MB) | all. Env: "
                             "PARLAMONITOR_DOCUMENTS")
        sp.add_argument("--documents-compression", choices=("xz", "gzip", "none"),
                        default=None,
                        help="codec for the stored text (default xz). Env: "
                             "PARLAMONITOR_DOCUMENTS_COMPRESSION")
        sp.add_argument("--documents-max-mb", type=float, default=None,
                        help="skip any single document larger than this (0 = no "
                             "limit, the default). Env: "
                             "PARLAMONITOR_DOCUMENTS_MAX_MB")

    sp = sub.add_parser("proceedings", help="scrape plenary proceedings")
    _common(sp)
    sp.add_argument("--from", dest="date_from", default=None,
                    help="ISO start date (default: cycle start)")
    sp.add_argument("--to", dest="date_to", default=None,
                    help="ISO end date (default: cycle end or today)")
    sp.add_argument("--force", action="store_true",
                    help="re-download and rebuild even if cached")
    sp.add_argument("--no-offsets", action="store_true",
                    help="skip per-speech video-offset resolution (faster)")
    sp.add_argument("--allow-renumber", action="store_true",
                    help="let a sitting overwrite a session key currently held by "
                         "a different date. Refused by default: a source-side "
                         "renumbering silently destroys the day the key meant. "
                         "Use (with --force) only to repair a mis-numbered cycle")
    sp.add_argument("--no-prune", action="store_true",
                    help="keep sittings the source no longer lists. By default a "
                         "day that has vanished from the day list — an announced "
                         "sitting since cancelled — has its local files deleted, "
                         "freeing its ülésnap number for the day announced in its "
                         "place (a day that already has speeches is never pruned)")
    sp.add_argument("--reuse-text", action="store_true",
                    help="with --force: re-list every day but keep the speech "
                         "text/offsets already downloaded, fetching only speeches "
                         "the raw file lacks (cheap archive backfill)")
    sp.add_argument("--timing-backend", default=None,
                    choices=["auto", "whisper-modal", "whisper-local", "character"],
                    help="sentence-timing method (default: env "
                         "PARLAMONITOR_TIMING_BACKEND or 'auto' — Whisper forced "
                         "alignment where available, else the character estimate)")
    sp.add_argument("--no-align", action="store_true",
                    help="skip Whisper alignment; use the positional character "
                         "estimate (equivalent to --timing-backend character)")
    sp.add_argument("--download-only", action="store_true")
    sp.add_argument("--transform-only", action="store_true")
    sp.set_defaults(func=cmd_proceedings)

    sp = sub.add_parser("representatives", help="scrape the MP registry")
    _common(sp)
    sp.add_argument("--no-details", action="store_true",
                    help="roster only, skip per-MP detail queries")
    sp.add_argument("--no-wikidata", action="store_true",
                    help="skip the Wikidata/Wikipedia link query")
    sp.add_argument("--photos", action="store_true", help="download MP portraits")
    sp.add_argument("--limit", type=int, default=None,
                    help="cap number of MPs (for testing)")
    sp.add_argument("--no-changes", action="store_true",
                    help="skip the composition-changes queries — the roster alone, "
                         "without the MPs whose mandate ended mid-cycle")
    sp.add_argument("--only-new", action="store_true",
                    help="reuse the details already on file and fetch only people "
                         "the stored registry lacks (backfill, e.g. the departed)")
    sp.set_defaults(func=cmd_representatives)

    sp = sub.add_parser("advocates",
                        help="scrape the nationality-advocate registry "
                             "(nemzetiségi szószólók)")
    _common(sp, cycle_required=False)
    sp.add_argument("--all-cycles", action="store_true",
                    help="scrape every cycle that has advocates (cycle 40 on) — "
                         "the backfill for an already-scraped corpus")
    sp.add_argument("--no-details", action="store_true",
                    help="roster only, skip the per-person detail queries")
    sp.add_argument("--no-wikidata", action="store_true",
                    help="skip the Wikidata/Wikipedia link query")
    sp.add_argument("--no-photos", action="store_true",
                    help="skip portrait downloads (on by default: ~13 per cycle)")
    sp.add_argument("--limit", type=int, default=None,
                    help="cap number of advocates (for testing)")
    sp.set_defaults(func=cmd_advocates)

    sp = sub.add_parser("officeholders",
                        help="scrape the office-holder registry (tisztségviselők): "
                             "every office term with its real dates, MPs and "
                             "non-MPs alike")
    _common(sp, cycle_required=False)
    sp.add_argument("--as-of", default=None,
                    help="upper date bound of the listing, YYYY-MM-DD "
                         "(default: today)")
    sp.set_defaults(func=cmd_officeholders)

    sp = sub.add_parser("aktualis",
                        help="read the Aktuális page: the next sitting's order "
                             "paper (napirend), parsed from its PDF, plus the "
                             "House Committee's next meeting")
    _common(sp, cycle_required=False)
    sp.add_argument("--force", action="store_true",
                    help="re-download and re-parse the napirend PDF even when "
                         "its slug is the one already on file")
    sp.set_defaults(func=cmd_aktualis)

    sp = sub.add_parser("asset-declarations",
                        help="read the EVNYR asset-declaration system "
                             "(vagyonnyilatkozat-pub.parlament.hu): every public "
                             "declaration from its daily XML export, plus each "
                             "one's PDF link")
    _common(sp, cycle_required=False)
    sp.add_argument("--force", action="store_true",
                    help="re-download the snapshot and re-read every "
                         "declaration page, even when nothing changed")
    sp.add_argument("--page-limit", type=int, default=None,
                    help="read at most this many declaration pages (for the "
                         "PDF links); the rest wait for the next run "
                         "(default: no limit)")
    sp.set_defaults(func=cmd_asset_declarations)

    sp = sub.add_parser("bills", help="scrape the cycle's irományok (all document types)")
    _common(sp)
    sp.add_argument("--main-types", default=None,
                    help="comma-separated Felicitas fotipus codes to restrict to "
                         "(e.g. T,H); default: all iromány types")
    sp.add_argument("--no-detail", action="store_true",
                    help="skip per-document detail (events/votes/committees/…) "
                         "for a fast list-only refresh")
    sp.add_argument("--force", action="store_true",
                    help="re-fetch every bill's detail, ignoring the cache "
                         "(default: reuse cached detail for unchanged bills)")
    sp.add_argument("--archive", action="store_true",
                    help=f"read cycle {ARCHIVE_CYCLE} (1994-98) off the static "
                         f"iromany archive instead of the API, which has none "
                         f"of it; only valid with --cycle {ARCHIVE_CYCLE}")
    sp.add_argument("--no-motions", action="store_true",
                    help="--archive only: skip each document's non-self-standing "
                         "motions (módosítók) listing")
    sp.add_argument("--speakers", action="store_true",
                    help="--archive only: also read each document's speaker "
                         "listing (a request per document; parsed and saved, but "
                         "the current schema has nowhere to load it)")
    sp.add_argument("--limit", type=int, default=None,
                    help="--archive only: stop after this many documents "
                         "(smoke run)")
    sp.set_defaults(func=cmd_bills)

    sp = sub.add_parser("documents",
                        help="mirror the cycle's iromány document files and "
                             "extract their text (off unless --documents is set)")
    _common(sp)
    _documents_opts(sp)
    sp.add_argument("--force", action="store_true",
                    help="re-fetch every document, ignoring what is already "
                         "stored (default: skip documents already in the index)")
    sp.add_argument("--limit", type=int, default=None,
                    help="stop after this many freshly-fetched documents "
                         "(smoke run)")
    sp.set_defaults(func=cmd_documents)

    sp = sub.add_parser("law-changes",
                        help="what each törvényjavaslat changes in the law "
                             "(njt.hu), how it changed through its motions, and "
                             "each amendment as a diff")
    _common(sp)
    sp.add_argument("--bill", action="append", default=None, metavar="T/438",
                    help="only (re)compute this bill; repeatable")
    sp.add_argument("--limit", type=int, default=None,
                    help="stop after this many requests (default: no cap)")
    sp.add_argument("--force", action="store_true",
                    help="re-read every document and recompute every bill, "
                         "ignoring the caches")
    sp.set_defaults(func=cmd_law_changes)

    sp = sub.add_parser("votes", help="scrape the cycle's roll-call votes (szavazások)")
    _common(sp)
    sp.add_argument("--from", dest="date_from", default=None,
                    help="ISO start date (default: cycle start)")
    sp.add_argument("--to", dest="date_to", default=None,
                    help="ISO end date (default: cycle end or today)")
    sp.add_argument("--no-detail", action="store_true",
                    help="skip per-vote detail (per-MP roll call + faction "
                         "breakdown) for a fast list-only refresh")
    sp.add_argument("--force", action="store_true",
                    help="re-fetch every vote's detail, ignoring the cache "
                         "(default: only new votes are fetched)")
    sp.set_defaults(func=cmd_votes)

    sp = sub.add_parser("committees",
                        help="scrape the cycle's committees (bizottságok): bodies, "
                             "membership, meetings and irományok")
    _common(sp)
    sp.add_argument("--from", dest="date_from", default=None,
                    help="ISO start date (default: cycle start)")
    sp.add_argument("--to", dest="date_to", default=None,
                    help="ISO end date (default: cycle end or today)")
    sp.add_argument("--as-of", default=None,
                    help="date the membership snapshot is taken on "
                         "(default: the end of the range)")
    sp.add_argument("--no-detail", action="store_true",
                    help="skip the per-committee requests (type, contact and the "
                         "iromány listings) for a fast bodies+members refresh; "
                         "whatever the previous run fetched is carried forward")
    sp.set_defaults(func=cmd_committees)

    sp = sub.add_parser("committee-minutes",
                        help="download and parse the cycle's committee "
                             "jegyzőkönyv PDFs (who spoke in committee)")
    _common(sp)
    sp.add_argument("--limit", type=int, default=None,
                    help="stop after fetching this many NEW documents, leaving "
                         "the rest for the next pass (default: no cap)")
    sp.add_argument("--force", action="store_true",
                    help="re-fetch and re-parse everything, ignoring the stored "
                         "text (default: only new minutes are downloaded)")
    sp.add_argument("--keep-pdf", action="store_true",
                    help="also keep the source PDFs on disk; they are ~20x the "
                         "size of the text in them and stay linked either way")
    sp.set_defaults(func=cmd_committee_minutes)

    sp = sub.add_parser("committee-reports",
                        help="download and parse the committees' reports on "
                             "bills (what they decided on each amendment)")
    _common(sp)
    sp.add_argument("--limit", type=int, default=None,
                    help="stop after fetching this many NEW documents, leaving "
                         "the rest for the next pass (default: no cap)")
    sp.add_argument("--force", action="store_true",
                    help="fetch every report again, ignoring the stored "
                         "extractions (default: only new reports are downloaded)")
    sp.add_argument("--offline", action="store_true",
                    help="re-parse the stored extractions without any request")
    sp.set_defaults(func=cmd_committee_reports)

    sp = sub.add_parser("committee-videos",
                        help="read the Országgyűlés YouTube channel for "
                             "committee recordings (BIZ-16)")
    _common(sp, cycle_required=False)
    sp.add_argument("--channel", default=None,
                    help="YouTube channel id (default: the Országgyűlés one)")
    sp.add_argument("--backfill", action="store_true",
                    help="also walk the channel's whole upload history rather "
                         "than only the 15 videos the RSS feed carries")
    sp.set_defaults(func=cmd_committee_videos)

    sp = sub.add_parser("committee-timing",
                        help="time committee sittings' sentences against their "
                             "YouTube recordings with Whisper (BIZ-30)")
    sp.add_argument("data_dir", type=Path, help="output data directory")
    sp.add_argument("--timing-backend", default=None,
                    choices=("auto", "whisper-modal", "whisper-local", "character"),
                    help="where to transcribe (default: env "
                         "PARLAMONITOR_TIMING_BACKEND, else auto); `character` "
                         "transcribes nothing and only re-aligns cached words")
    sp.add_argument("--meeting", action="append", default=None,
                    help="only this meeting id (repeatable); the rest of the "
                         "previous file is kept as it was")
    sp.add_argument("--force", action="store_true",
                    help="re-transcribe and re-align even what is cached")
    sp.add_argument("--force-lock", action="store_true",
                    help="run even while another run holds the lockfile")
    sp.set_defaults(func=cmd_committee_timing)

    sp = sub.add_parser("sync", help="one low-load sync pass over the latest cycle "
                                     "(re-scrape only what changed)")
    _common(sp, cycle_required=False)
    sp.add_argument("--force", action="store_true",
                    help="ignore all caches/signatures and re-scrape everything")
    sp.add_argument("--no-detail", action="store_true",
                    help="skip per-item bill/vote detail + per-MP detail "
                         "(fast list-only refresh)")
    sp.add_argument("--no-offsets", action="store_true",
                    help="skip per-speech video-offset resolution (faster)")
    sp.add_argument("--reps-max-age", type=float, default=None,
                    help="only refresh representatives when the last refresh is "
                         "older than this many seconds "
                         f"(default {DEFAULT_REPS_MAX_AGE}, env "
                         "PARLAMONITOR_SYNC_REPS_MAX_AGE)")
    sp.add_argument("--skip-bills", action="store_true")
    sp.add_argument("--skip-votes", action="store_true")
    sp.add_argument("--skip-committees", action="store_true")
    sp.add_argument("--skip-reps", action="store_true")
    sp.add_argument("--skip-advocates", action="store_true",
                    help="skip the nationality-advocate refresh")
    sp.add_argument("--skip-officeholders", action="store_true",
                    help="skip the office-holder (tisztségviselők) refresh")
    sp.add_argument("--skip-aktualis", action="store_true",
                    help="skip the Aktuális page / napirend pass")
    sp.add_argument("--skip-asset-declarations", action="store_true",
                    help="skip the EVNYR asset-declaration snapshot check")
    _documents_opts(sp)
    # Only `sync` is paced: a hand-run `documents` mirrors the cycle in one go
    # (that is what it is for), while a poll every half hour must not spend the
    # whole politeness budget draining a backlog it is in no hurry for.
    sp.add_argument("--documents-per-pass", type=int, default=None,
                    help="cap how many documents ONE sync pass newly fetches "
                         f"(default {DEFAULT_DOCUMENTS_PER_SYNC}, 0 = no cap); "
                         "the rest is picked up by the passes after it. Env: "
                         "PARLAMONITOR_DOCUMENTS_PER_SYNC")
    sp.add_argument("--skip-law-changes", action="store_true",
                    help="skip the law-changes pass (BILL-14..16). Env: "
                         "PARLAMONITOR_LAW_CHANGES=off")
    sp.add_argument("--law-changes-per-pass", type=int, default=None,
                    help="cap the requests ONE sync pass spends on law changes "
                         f"(default {DEFAULT_LAW_CHANGES_PER_SYNC}, 0 = no cap). "
                         "Env: PARLAMONITOR_LAW_CHANGES_PER_SYNC")
    sp.set_defaults(func=cmd_sync)

    sp = sub.add_parser("speaker-photos",
                        help="download portraits for non-roster speakers "
                             "(ministers / nationality advocates)")
    _common(sp, cycle_required=False)
    sp.set_defaults(func=cmd_speaker_photos)
    return p


def main(argv=None) -> None:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        args.func(args)
    except CaptchaWall as e:
        # parlament.hu has been serving CAPTCHAs for hours, so there is nothing
        # left to try: stop, with an exit code of its own so a wrapping cron job
        # can tell "we're rate-limited" from "some items failed". Nothing is lost —
        # every stage is idempotent and resumes where this run stopped (SCR-1/2).
        logger.error("Scrape abandoned: %s", e)
        sys.exit(3)


if __name__ == "__main__":
    main()
