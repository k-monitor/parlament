"""Fetch and parse the committees' reports on bills (BIZ-36).

The irományok registry (``bills-<cycle>.json``) names every report as a
dependent motion of its bill, with the committee that filed it. This stage walks
a saved registry, downloads each report's PDF once and hands its lines to
:mod:`.reports`; the result is ``processed/committee-reports-<cycle>.json``.

**Cost.** About 185 reports in the running cycle's first half-year and 800–1 350
in a full one (cycles 40–43 hold some 3 600). The extraction — lines with their
markup, a few kB — is kept and the PDF is not, so a parser change re-reads disk
(:data:`.reports.PARSER_VERSION`) and a repeat pass fetches only what is new.
``limit`` caps the downloads of one pass (SCR-4).

**Degradation (SCR-5 / SCR-6).** Reading the insert/delete markup needs PyMuPDF;
without it the stage keeps its previous output. A report that cannot be fetched
or read keeps its row, with the reason (BIZ-9's rule).
"""

from __future__ import annotations

import hashlib
import json
import logging
import lzma
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from ..config import Paths
from ..documents.scrape import document_id
from ..http_client import HttpClient
from ..lawdiff import pdftext
from . import reports as parser

logger = logging.getLogger(__name__)

SOURCE = "parlament-hu-bizottsagi-jelentes"
# The largest report seen, a budget's, is under 10 MB; far past that it is not
# the document asked for.
MAX_PDF_BYTES = 60 * 1024 * 1024
_REFERER = {"Referer": "https://www.parlament.hu/"}
# Bumped when `extract` changes its output: the PDFs are then fetched again.
EXTRACT_VERSION = 1


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def extract(pdf: bytes) -> list[dict]:
    """Every line of the document as marked runs with its place on the page. A
    scanned page's lines (its OCR layer) carry ``scan`` and no marks."""
    scanned, _pages = pdftext.scanned_pages(pdf)
    out = pdftext.marked_lines(pdf, skip=scanned)
    if scanned:
        out += [{"runs": [["", ln["text"]]], "x0": ln["x"], "x1": ln["x1"],
                 "y": ln["y"], "page": ln["page"], "scan": True}
                for ln in pdftext.lines(pdf) if ln["page"] in scanned]
    return out


# --- which documents ---------------------------------------------------------------

def candidates(registry: dict) -> list[dict]:
    """Every report a saved irományok registry lists, newest first, with what
    the registry knows of it."""
    out = []
    for rec in registry.get("data") or []:
        motions = (rec.get("detail") or {}).get("motions") or []
        # Who tabled which motion, so a point's submitter — a name in the PDF —
        # gets the id the registry has for that very motion.
        tabled = {m.get("billNumber"): m.get("sponsors") or [] for m in motions}
        for m in motions:
            kind = parser.report_kind(m.get("type"))
            if not kind or not m.get("textUrl") or not m.get("iromanyId"):
                continue
            by = next((s for s in m.get("sponsors") or [] if s.get("committeeId")), {})
            label = by.get("label") or next(
                (s.get("label") for s in m.get("sponsors") or [] if s.get("label")), None)
            out.append({
                "head": {"reportId": m["iromanyId"], "billId": rec["billId"],
                         "billNumber": rec.get("billNumber"), "number": m.get("billNumber"),
                         "numberSort": m.get("billNumberSort"),
                         "kind": kind, "type": m.get("type"),
                         "committeeId": by.get("committeeId"), "committeeName": label,
                         "submittedDate": m.get("submittedDate"), "url": m["textUrl"]},
                "tabled": tabled})
    out.sort(key=lambda c: c["head"]["submittedDate"] or "", reverse=True)
    return out


def _name_key(name: str | None) -> str:
    """A name without its title and faction: the registry labels an MP "Dr. Bóka
    János (Fidesz)", and the two sources disagree on "Dr."."""
    key = parser.squash(re.sub(r"\s*\([^()]*\)\s*$", "", name or ""))
    while key.startswith("dr"):
        key = key[2:]
    return key


def _link_submitters(points: list[dict], tabled: dict[str, list]) -> None:
    """Give each point's submitters the ids the registry holds for the motion
    the point is of. A name that motion does not have stays a name."""
    for p in points:
        ids: dict[str, dict] = {}
        for number, _point in p["refs"]:
            for s in tabled.get(number) or []:
                ids.setdefault(_name_key(s.get("label")), s)
        for s in p["submitters"]:
            hit = ids.get(_name_key(s["name"]))
            if hit and hit.get("personID"):
                s["personID"] = hit["personID"]
            elif hit and hit.get("committeeId"):
                s["committeeId"] = hit["committeeId"]


# --- the store -----------------------------------------------------------------------

def _cache_file(paths: Paths, cycle: int, url: str) -> Path:
    return paths.committee_reports_dir(cycle) / f"{document_id(url)}.json.xz"


def read_lines(paths: Paths, cycle: int, url: str) -> list[dict] | None:
    """A report's stored extraction, or ``None`` where it has to be fetched."""
    f = _cache_file(paths, cycle, url)
    if not f.exists():
        return None
    try:
        got = json.loads(lzma.decompress(f.read_bytes()))
    except (OSError, ValueError, lzma.LZMAError) as e:
        logger.warning("Could not read %s (%s)", f, e)
        return None
    if got.get("url") != url or got.get("extractVersion") != EXTRACT_VERSION:
        return None
    return got["lines"]


def _write_lines(paths: Paths, cycle: int, url: str, lines: list[dict]) -> None:
    f = _cache_file(paths, cycle, url)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_bytes(lzma.compress(json.dumps(
        {"url": url, "extractVersion": EXTRACT_VERSION, "fetchedAt": _now_iso(),
         "lines": lines}, ensure_ascii=False).encode("utf-8")))
    tmp.replace(f)


def _fetch(http: HttpClient, url: str) -> tuple[list[dict] | None, str | None]:
    got = http.get_capped(url, max_bytes=MAX_PDF_BYTES, headers=_REFERER)
    http.polite_sleep()
    if got.over_cap:
        return None, "document exceeds %d bytes" % MAX_PDF_BYTES
    if got.data is None:
        return None, "HTTP %s" % got.status
    if got.data[:5] != b"%PDF-":
        return None, "not a PDF (%s)" % (got.content_type or "unknown type")
    return extract(got.data), None


# --- the pass --------------------------------------------------------------------------

def fetch_reports(http: HttpClient | None, paths: Paths, cycle: int, registry: dict, *,
                  limit: int | None = None, force: bool = False) -> dict:
    """Read every report of the cycle; returns the processed registry.

    ``limit`` caps this pass's downloads (``None``: no cap); a report past it is
    counted ``pending`` and left out. ``http=None`` reads the cache only."""
    previous = {r["reportId"]: r for r in (load_previous(paths, cycle) or {}).get("data") or []}
    found = candidates(registry)
    if not pdftext.available():
        logger.warning("PyMuPDF is not installed — committee reports cannot be read; "
                       "keeping %d previous record(s)", len(previous))
        return _registry(cycle, [previous[c["head"]["reportId"]] for c in found
                                 if c["head"]["reportId"] in previous],
                         {"reports": len(found), "fetched": 0, "reused": 0, "errors": 0,
                          "pending": 0}, pymupdf=False)
    records: list[dict] = []
    fetched = reused = errors = pending = 0
    for c in found:
        head = c["head"]
        stored = read_lines(paths, cycle, head["url"])
        lines = None
        if (stored is None or force) and http is not None \
                and (limit is None or fetched < limit):
            fetched += 1
            try:
                lines, why = _fetch(http, head["url"])
            except Exception as e:                           # noqa: BLE001 (SCR-5)
                lines, why = None, f"fetch failed: {type(e).__name__}"
            if lines is not None:
                _write_lines(paths, cycle, head["url"], lines)
            else:
                logger.warning("Committee report %s: %s", head["url"], why)
                if stored is None:
                    # Not remembered as the answer: the next pass asks again.
                    records.append({**head, "error": why})
                    errors += 1
                    continue
            if fetched % 50 == 0:
                logger.info("  …%d committee report(s) fetched", fetched)
        elif stored is None:
            pending += 1
            continue
        if lines is None:
            lines = stored
            reused += 1
        if not lines:
            records.append({**head, "error": "no text could be extracted"})
            errors += 1
            continue
        try:
            parsed = parser.parse(lines)
        except Exception:                                    # noqa: BLE001 (SCR-5)
            logger.exception("Could not parse %s", head["url"])
            records.append({**head, "error": "parse failed"})
            errors += 1
            continue
        _link_submitters(parsed["points"], c["tabled"])
        records.append({**head, **parsed})
    return _registry(cycle, records, {"reports": len(found), "fetched": fetched,
                                      "reused": reused, "errors": errors, "pending": pending})


def _registry(cycle: int, records: list[dict], counts: dict, *, pymupdf: bool = True) -> dict:
    points = [p for r in records for p in r.get("points") or []]
    verdicts = Counter((p["positions"].get("committee") or {}).get("code") or "none"
                       for p in points)
    counts = {**counts, "points": len(points), "scans": sum(1 for r in records if r.get("scan")),
              "unread": sum(r.get("unread") or 0 for r in records), **{
                  k: verdicts[k] for k in ("supported", "modified", "rejected",
                                           "inadmissible", "other", "none")}}
    logger.info("Cycle %s committee reports: %d of %d read (%d fetched, %d reused, %d error(s), "
                "%d pending) — %d amendment point(s): %d supported, %d modified, %d rejected",
                cycle, len(records), counts["reports"], counts["fetched"], counts["reused"],
                counts["errors"], counts["pending"], len(points), verdicts["supported"],
                verdicts["modified"], verdicts["rejected"])
    return {"meta": {"cycle": cycle, "source": SOURCE, "scrapedAt": _now_iso(),
                     "pymupdf": pymupdf, "parserVersion": parser.PARSER_VERSION,
                     "count": len(records), "counts": counts},
            "data": records}


def input_fingerprint(registry: dict) -> str:
    """What a pass would read — the reports listed, their submitters' ids, the
    parser. Unchanged, a finished pass has nothing to do."""
    return hashlib.sha256(json.dumps(
        [parser.PARSER_VERSION, EXTRACT_VERSION, candidates(registry)], sort_keys=True,
        ensure_ascii=False).encode("utf-8")).hexdigest()[:20]


def content_fingerprint(registry: dict) -> str:
    """What the loader would see, so a pass that changed nothing rewrites
    nothing."""
    return hashlib.sha256(json.dumps(registry.get("data") or [], sort_keys=True,
                                     ensure_ascii=False).encode("utf-8")).hexdigest()[:20]


def load_previous(paths: Paths, cycle: int) -> dict | None:
    f = paths.committee_reports_file(cycle)
    if not f.exists():
        return None
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.warning("Could not read %s (%s)", f, e)
        return None


def save_reports(paths: Paths, cycle: int, registry: dict) -> None:
    out = paths.committee_reports_file(cycle)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(json.dumps(registry, ensure_ascii=False), encoding="utf-8")
    tmp.replace(out)
    logger.info("Wrote %s (%d reports, %d points)", out, registry["meta"]["count"],
                registry["meta"]["counts"]["points"])
