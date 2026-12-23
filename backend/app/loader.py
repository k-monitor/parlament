"""Loader: scraper JSON records -> normalized SQLite (ING-1).

This is the *only* writer to the production database (ING-2); the API treats the
file as read-only. The loader is deliberately separate from fetching/parsing so
the scrape and the DB build can run and be tested independently (ING-1).

Design points satisfied here:

* **Atomic per sitting (ING-3):** every session loads inside one transaction;
  a crash mid-load leaves no half-imported sitting.
* **Re-ingest replaces (ING-4):** loading a sitting deletes its derived rows
  first (keyed on session id / originID), so upstream corrections propagate.
* **Regenerable cache (DB-3) / atomic swap (DB-4):** ``build_database`` writes a
  fresh file and atomically renames it over the live DB.
* **Precomputed aggregates (REP-7):** statistics tables are rebuilt from the
  loaded speeches on every run, never computed live.

Usage::

    python -m app.loader ../data backend/parlamonitor.db          # full rebuild
    python -m app.loader ../data backend/parlamonitor.db --session 43003
"""

from __future__ import annotations

import argparse
import bisect
import contextlib
import errno
import glob
import gzip
import hashlib
import json
import logging
import lzma
import os
import re
import shutil
import sqlite3
import unicodedata
import zlib
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

try:                                    # POSIX only; the writer lock degrades to
    import fcntl                        # a no-op where it is unavailable.
except ImportError:                     # pragma: no cover - non-POSIX
    fcntl = None

from . import (interjections, kmonitor, lemma_cache, morph, nlp, nlp_modal, parlacap,
               portfolios, readability, settlements, valasztas, wikidata)
from .config import settings
from .parlament_links import bill_page_url, evnyr_declaration_id
from .wordfreq import STOPWORDS, count_words

logger = logging.getLogger("parlamonitor.loader")

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

# Consistent faction colours for charts (REP-4). Unknown factions fall back to a
# deterministic palette slot so every faction still renders a stable colour.
FACTION_COLORS = {
    "Fidesz": "#FF6A13",
    "KDNP": "#0B4C8C",
    "TISZA": "#00A6A6",
    "DK": "#1E5BC6",
    "Jobbik": "#5A3B1C",
    "MSZP": "#C8102E",
    "Momentum": "#8E44AD",
    "LMP": "#3DA639",
    "Párbeszéd": "#1B9E77",
    "Mi Hazánk": "#2E5E2E",
    "MHM": "#2E5E2E",
    "függetlatlen": "#888888",
    "független": "#888888",
}
_FALLBACK_PALETTE = [
    "#7F8C8D", "#D35400", "#16A085", "#9B59B6", "#2C3E50",
    "#E67E22", "#27AE60", "#2980B9", "#C0392B", "#F39C12",
]


def _faction_color(label: str, idx: int) -> str:
    if label in FACTION_COLORS:
        return FACTION_COLORS[label]
    return _FALLBACK_PALETTE[idx % len(_FALLBACK_PALETTE)]


# ---------------------------------------------------------------------------
# Connection / schema
# ---------------------------------------------------------------------------

def connect(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # Expose the transcript half of the STAT-1 rule to SQL, so a set-based
    # re-derivation over an existing DB (migrate_procedural_types) decides
    # exactly as the row-by-row load does, instead of restating the match as a
    # `LIKE` that would only fold the ASCII half of "ELNÖK".
    conn.create_function("looks_like_chairing", 1,
                         settings.looks_like_chairing, deterministic=True)
    return conn


# The first sentence of a speech, as a scalar subquery — the argument
# `looks_like_chairing` expects. `{a}` is the alias of the `speech` row in scope.
# Kept next to the function it feeds so the two cannot drift apart.
FIRST_SENTENCE_SQL = ("(SELECT text FROM sentence WHERE speech_id = {a}.uid "
                      "ORDER BY ord LIMIT 1)")


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_PATH.read_text())


# ---------------------------------------------------------------------------
# Faction / person helpers (shared core entities)
# ---------------------------------------------------------------------------

def _get_or_create_faction(conn: sqlite3.Connection, label: str | None,
                           ext_id=None) -> int | None:
    if not label:
        return None
    label = label.strip()
    if not label:
        return None
    row = conn.execute("SELECT id FROM faction WHERE label = ?", (label,)).fetchone()
    if row:
        if ext_id is not None:
            conn.execute("UPDATE faction SET ext_id = COALESCE(ext_id, ?) WHERE id = ?",
                         (ext_id, row["id"]))
        return row["id"]
    count = conn.execute("SELECT COUNT(*) AS c FROM faction").fetchone()["c"]
    color = _faction_color(label, count)
    cur = conn.execute(
        "INSERT INTO faction(ext_id, label, color) VALUES (?, ?, ?)",
        (ext_id, label, color))
    return cur.lastrowid


def _ensure_person(conn: sqlite3.Connection, person_id: str, label: str,
                   firstname=None, lastname=None) -> None:
    """Create a stub person if absent (speakers may not be in the MP roster —
    e.g. the President of the Republic or invited guests)."""
    if not person_id:
        return
    exists = conn.execute("SELECT 1 FROM person WHERE person_id = ?",
                          (person_id,)).fetchone()
    if not exists:
        conn.execute(
            "INSERT INTO person(person_id, label, firstname, lastname) "
            "VALUES (?, ?, ?, ?)",
            (person_id, label or person_id, firstname, lastname))


# ---------------------------------------------------------------------------
# Representatives registry
# ---------------------------------------------------------------------------

def _ensure_person_office(conn: sqlite3.Connection) -> None:
    """Create ``person_office`` on a pre-existing DB, so the office-term history
    (REP-2) lands on an **already-built** deployment through the incremental update
    alone (dropping in ``officeholders.json``), with no full rebuild."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS person_office (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            person_id     TEXT NOT NULL REFERENCES person(person_id),
            title         TEXT NOT NULL,
            category      TEXT,
            date_start    TEXT,
            date_end      TEXT,
            source        TEXT NOT NULL DEFAULT 'registry'
        )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_person_office_person "
                 "ON person_office(person_id)")
    # `category` post-dates the table, so an already-built DB gets it added here
    # (the next registry load fills it in) rather than needing a rebuild.
    cols = {r[1] for r in conn.execute("PRAGMA table_info(person_office)")}
    if "category" not in cols:
        conn.execute("ALTER TABLE person_office ADD COLUMN category TEXT")
    # The office listing pages by start date within a category (REP-11).
    conn.execute("CREATE INDEX IF NOT EXISTS idx_person_office_listing "
                 "ON person_office(source, category, date_start)")


def _load_person_offices(conn: sqlite3.Connection, person_id: str,
                         offices, source: str) -> int:
    """Replace ``person_id``'s office terms **from this source** (REP-2).

    ``offices`` is a list of ``{title, category, start, end}`` — the shape both the
    MP roster's ``offices`` and the office-holder registry use. The delete is
    source-scoped, so reloading one source never drops what the other supplied;
    a term with no title is skipped (there would be nothing to show).

    ``category`` is the registry's own office grouping (miniszter / államtitkár /
    parlamenti / …); the MP roster does not report it, so a roster-sourced term
    has none — which is why the office listing reads the registry rows (REP-11)."""
    conn.execute("DELETE FROM person_office WHERE person_id = ? AND source = ?",
                 (person_id, source))
    n = 0
    for o in offices or []:
        if not isinstance(o, dict):
            continue
        title = (o.get("title") or "").strip()
        if not title:
            continue
        conn.execute("INSERT INTO person_office(person_id, title, category, "
                     "date_start, date_end, source) VALUES (?,?,?,?,?,?)",
                     (person_id, title, o.get("category"), o.get("start"),
                      o.get("end"), source))
        n += 1
    return n


def _ensure_person_mandate(conn: sqlite3.Connection) -> None:
    """Create ``person_mandate`` on a pre-existing DB (REP-14).

    Same reasoning as ``_ensure_person_office``: the incremental ``--update`` path
    snapshots the live DB rather than re-running ``schema.sql``, so without this the
    first registry carrying mandates would fail on the missing table — and this is
    what lets a deployment pick up the departed MPs by dropping in a re-scraped
    ``representatives-*.json``, with no full rebuild. A no-op on a fresh DB."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS person_mandate (
            person_id      TEXT NOT NULL REFERENCES person(person_id),
            period_number  INTEGER,
            date_start     TEXT,
            date_end       TEXT,
            terminated     INTEGER NOT NULL DEFAULT 0,
            end_reason     TEXT,
            constituency   TEXT,
            predecessor_id    TEXT,
            predecessor_label TEXT,
            successor_id      TEXT,
            successor_label   TEXT,
            PRIMARY KEY (person_id, period_number)
        )""")


def _load_person_mandate(conn: sqlite3.Connection, person_id: str,
                         period: int | None, mandate) -> None:
    """Replace ``person_id``'s mandate row for ``period`` (REP-14).

    Period-scoped like the membership row beside it: an MP serving in several cycles
    holds one mandate per cycle, each loaded from that cycle's own registry, so a
    blanket delete-by-person would drop the others every time one is reloaded.
    A registry scraped before mandates existed simply carries none, and the row is
    then removed rather than left stale."""
    conn.execute("DELETE FROM person_mandate WHERE person_id = ? AND period_number IS ?",
                 (person_id, period))
    if not isinstance(mandate, dict):
        return
    pre = mandate.get("predecessor") or {}
    suc = mandate.get("successor") or {}
    conn.execute(
        """INSERT INTO person_mandate(person_id, period_number, date_start, date_end,
                                      terminated, end_reason, constituency,
                                      predecessor_id, predecessor_label,
                                      successor_id, successor_label)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (person_id, period, mandate.get("start"), mandate.get("end"),
         1 if mandate.get("terminated") else 0, mandate.get("endReason"),
         mandate.get("constituency"), pre.get("personID"), pre.get("label"),
         suc.get("personID"), suc.get("label")))


def _ensure_person_document_columns(conn: sqlite3.Connection) -> None:
    """Add ``person.cv_url`` / ``person.asset_declarations_json`` to a pre-existing
    DB (REP-13).

    Same reasoning as ``_ensure_advocate_columns``: the incremental ``--update``
    path snapshots the live DB instead of re-running ``schema.sql``, so the
    declarations land on an already-built deployment by re-loading the registry
    alone — no full rebuild. A no-op on a freshly-built DB."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(person)")]
    if not cols:
        return
    if "cv_url" not in cols:
        conn.execute("ALTER TABLE person ADD COLUMN cv_url TEXT")
    if "asset_declarations_json" not in cols:
        conn.execute("ALTER TABLE person ADD COLUMN asset_declarations_json TEXT")
    # The published monthly remuneration (REP-17), same reasoning again: it lands
    # on a built deployment by re-loading the registry alone.
    if "remuneration_json" not in cols:
        conn.execute("ALTER TABLE person ADD COLUMN remuneration_json TEXT")


def _ensure_person_birth_columns(conn: sqlite3.Connection) -> None:
    """Add ``person.date_of_birth`` / ``zodiac_sign`` / ``chinese_zodiac_sign`` to a
    pre-existing DB.

    Same reasoning as ``_ensure_person_document_columns``: the incremental
    ``--update`` path snapshots the live DB instead of re-running ``schema.sql``,
    so a freshly-scraped registry carrying the Wikidata birth date lands on an
    already-built deployment without a full rebuild. A no-op on a fresh DB."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(person)")]
    if not cols:
        return
    if "date_of_birth" not in cols:
        conn.execute("ALTER TABLE person ADD COLUMN date_of_birth TEXT")
    if "zodiac_sign" not in cols:
        conn.execute("ALTER TABLE person ADD COLUMN zodiac_sign TEXT")
    if "chinese_zodiac_sign" not in cols:
        conn.execute("ALTER TABLE person ADD COLUMN chinese_zodiac_sign TEXT")


def load_representatives(conn: sqlite3.Connection, registry: dict) -> int:
    """Upsert the MP registry. Adds bio/enrichment to person rows and faction
    membership history; safe to re-run (replaces each MP's derived rows)."""
    _ensure_person_office(conn)
    _ensure_person_mandate(conn)
    _ensure_person_document_columns(conn)
    _ensure_person_birth_columns(conn)
    meta = registry.get("meta", {})
    period = meta.get("cycle")
    data = registry.get("data", [])
    for rec in data:
        pid = rec.get("personID")
        if not pid:
            continue
        fac = rec.get("faction") or {}
        _get_or_create_faction(conn, fac.get("label"), fac.get("id"))

        # external per-cycle stats (e.g. bills submitted) kept for the profile;
        # "bills submitted" stays hidden in the UI until the Bills module (REP-3).
        ext_stats = rec.get("statistics")

        # Only the locally-downloaded portrait (served at /media/photos), never the
        # upstream resource URL, as for advocates and non-MP speakers: the
        # scraper saves every portrait that exists, so a record without one is
        # one parlament.hu 404s on (20 of the 22 the site used to hot-link).
        photo_uri = f"/media/photos/{rec['photoFile']}" if rec.get("photoFile") else None

        conn.execute(
            """
            INSERT INTO person(person_id, label, label_full, firstname, lastname,
                               wikidata_id, wikipedia_url, date_of_birth, zodiac_sign,
                               chinese_zodiac_sign,
                               photo_uri, photo_file, constituency, seat, email,
                               website, highest_education, active, is_mp, cv_url,
                               education_json, committees_json, offices_json,
                               faction_history_json, election_history_json,
                               external_stats_json, asset_declarations_json,
                               remuneration_json)
            VALUES (:pid, :label, :label_full, :firstname, :lastname,
                    :wikidata_id, :wikipedia_url, :date_of_birth, :zodiac_sign,
                    :chinese_zodiac_sign, :photo_uri,
                    :photo_file, :constituency, :seat, :email, :website,
                    :highest_education, :active, 1, :cv_url, :education, :committees,
                    :offices, :faction_history, :election_history, :external_stats,
                    :asset_declarations, :remuneration)
            ON CONFLICT(person_id) DO UPDATE SET
                label=excluded.label, label_full=excluded.label_full,
                firstname=excluded.firstname, lastname=excluded.lastname,
                wikidata_id=excluded.wikidata_id, wikipedia_url=excluded.wikipedia_url,
                date_of_birth=excluded.date_of_birth, zodiac_sign=excluded.zodiac_sign,
                chinese_zodiac_sign=excluded.chinese_zodiac_sign,
                photo_uri=excluded.photo_uri, photo_file=excluded.photo_file,
                constituency=excluded.constituency, seat=excluded.seat,
                email=excluded.email, website=excluded.website,
                highest_education=excluded.highest_education,
                active=excluded.active, is_mp=1, cv_url=excluded.cv_url,
                education_json=excluded.education_json,
                committees_json=excluded.committees_json,
                offices_json=excluded.offices_json,
                faction_history_json=excluded.faction_history_json,
                election_history_json=excluded.election_history_json,
                external_stats_json=excluded.external_stats_json,
                asset_declarations_json=excluded.asset_declarations_json,
                remuneration_json=excluded.remuneration_json
            """,
            {
                "pid": pid,
                "label": (rec.get("label") or pid).strip(),
                "label_full": rec.get("labelFull"),
                "firstname": rec.get("firstname"),
                "lastname": rec.get("lastname"),
                "wikidata_id": rec.get("wikidataId"),
                "wikipedia_url": rec.get("wikipediaUrl"),
                "date_of_birth": rec.get("dateOfBirth"),
                "zodiac_sign": rec.get("zodiacSign"),
                "chinese_zodiac_sign": rec.get("chineseZodiacSign"),
                "photo_uri": photo_uri,
                "photo_file": rec.get("photoFile"),
                "constituency": rec.get("constituency"),
                "seat": rec.get("seat"),
                "email": rec.get("email"),
                "website": rec.get("website"),
                "highest_education": rec.get("highestEducation"),
                "active": _as_bool(rec.get("active")),
                "cv_url": rec.get("cvUrl"),
                "education": _json_or_none(rec.get("education")),
                "committees": _json_or_none(rec.get("committeeMemberships")
                                            or rec.get("committees")),
                "offices": _json_or_none(rec.get("offices")),
                "faction_history": _json_or_none(rec.get("factionHistory")),
                "election_history": _json_or_none(rec.get("electionHistory")),
                "external_stats": _json_or_none(ext_stats),
                "asset_declarations": _json_or_none(rec.get("assetDeclarations")),
                "remuneration": _json_or_none(rec.get("remuneration")),
            },
        )

        # Rebuild this MP's membership row FOR THIS REGISTRY'S CYCLE only. The
        # registry's factionHistory `cycle` is a date-range *string* ("2026-"),
        # not a period number, so it can't drive integer period filters. We
        # therefore store ONE canonical membership row per cycle, keyed on the
        # registry's electoral period (the MP's faction in that cycle); the
        # richer, display-only history lives in faction_history_json (surfaced by
        # the profile endpoint). We still register every historical faction in
        # the faction table so its colour is known (REP-4).
        #
        # The delete MUST be period-scoped: an MP serving in several cycles has a
        # membership row per cycle (loaded from each cycle's registry), and a
        # blanket delete-by-person would wipe the other cycles' rows when this
        # registry is loaded — leaving the per-cycle list/faction scope (§4A)
        # showing only MPs unique to the last-loaded cycle.
        # The MP's own office (tisztség) terms, as term rows the profile can list
        # (REP-2). `offices_json` keeps the same data for older readers.
        _load_person_offices(conn, pid, rec.get("offices"), "roster")
        # The seat they held in this cycle — its term, whether it ended early and
        # why, and who stood on either side of the handover (REP-14).
        _load_person_mandate(conn, pid, period, rec.get("mandate"))

        conn.execute("DELETE FROM membership WHERE person_id = ? AND period_number IS ?",
                     (pid, period))
        for h in rec.get("factionHistory") or []:
            _get_or_create_faction(conn, h.get("label"))
        # The membership row is what puts this person in the cycle's scope (§4A), so
        # it is written whether or not the registry knows their faction — an MP with
        # no faction on record must still appear in the cycle they served in, not
        # vanish from it. `faction_id` is then simply NULL.
        fid = (_get_or_create_faction(conn, fac.get("label"), fac.get("id"))
               if fac.get("label") else None)
        conn.execute(
            "INSERT INTO membership(person_id, faction_id, period_number, "
            "position) VALUES (?, ?, ?, ?)",
            (pid, fid, period, fac.get("position")))
    conn.commit()
    logger.info("Loaded %d representatives (cycle %s)", len(data), period)
    return len(data)


# ---------------------------------------------------------------------------
# Nationality advocates (nemzetiségi szószólók)
# ---------------------------------------------------------------------------

def _ensure_advocate_columns(conn: sqlite3.Connection) -> None:
    """Add ``person.is_advocate`` / ``person.nationality`` to a pre-existing DB.

    Same reasoning as ``_ensure_session_status``: the incremental ``--update`` path
    snapshots the live DB instead of re-running ``schema.sql``, so without this the
    first advocate registry loaded after a code deploy would fail on the missing
    columns. This is what lets the whole feature land on an **already-scraped,
    already-built** deployment by just dropping in the new ``advocates-*.json`` —
    no full rebuild. A no-op on a freshly-built DB."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(person)")]
    if not cols:
        return
    if "is_advocate" not in cols:
        conn.execute("ALTER TABLE person ADD COLUMN is_advocate INTEGER DEFAULT 0")
    if "nationality" not in cols:
        conn.execute("ALTER TABLE person ADD COLUMN nationality TEXT")


# The upstream per-cycle counters that come as a list of one row per cycle.
_CYCLE_STAT_KEYS = ("speeches", "billsSubmitted")


def _merge_external_stats(existing: dict | None, incoming: dict | None) -> dict | None:
    """Merge upstream per-cycle counters, the incoming rows winning per cycle.

    An advocate registry is scraped **per cycle**, so a ``--no-details`` run knows
    only its own cycle's counts; a blind overwrite would drop the other cycles an
    earlier file (or the MP roster, for someone who has been both) contributed.
    Non-cycle-keyed entries are replaced wholesale when the incoming one is
    non-empty."""
    if not incoming:
        return existing
    if not existing:
        return incoming
    out = dict(existing)
    for key, rows in incoming.items():
        if key in _CYCLE_STAT_KEYS and isinstance(rows, list):
            by_cycle = {r.get("cycle"): r
                        for r in (existing.get(key) or []) if isinstance(r, dict)}
            by_cycle.update({r.get("cycle"): r for r in rows if isinstance(r, dict)})
            out[key] = sorted(by_cycle.values(),
                              key=lambda r: (r.get("cycle") is None,
                                             -(r.get("cycle") or 0)))
        elif rows:
            out[key] = rows
    return out


def load_advocates(conn: sqlite3.Connection, registry: dict) -> int:
    """Upsert a cycle's nationality-advocate registry (nemzetiségi szószólók).

    Advocates share the ``person`` table with MPs — their upstream id is the very
    id the transcripts already carry, so this **enriches the speaker stubs**
    (``_ensure_person``) the proceedings loader created rather than adding a
    parallel entity (EXT-2). They are marked ``is_advocate`` and carry the
    ``nationality`` they speak for; ``is_mp`` is left untouched, so someone who has
    been both (an advocate in one cycle, an MP in another) keeps both marks, and
    every optional field is COALESCE-merged so an advocate load never nulls out
    what the richer MP roster supplied.

    A membership row per cycle (with no faction — an advocate belongs to none)
    keeps them inside the cycle scope every period-aware view filters on (§4A).
    Safe to re-run: it replaces only this cycle's advocate rows (ING-4)."""
    _ensure_advocate_columns(conn)
    _ensure_person_office(conn)
    _ensure_person_document_columns(conn)
    _ensure_person_birth_columns(conn)
    meta = registry.get("meta", {})
    period = meta.get("cycle")
    data = registry.get("data", [])

    if period is not None:
        conn.execute("INSERT INTO electoral_period(number) VALUES (?) "
                     "ON CONFLICT(number) DO NOTHING", (period,))

    for rec in data:
        pid = rec.get("personID")
        if not pid:
            continue

        # Only the locally-downloaded portrait is used: hot-linking parlament.hu's
        # image resource is avoided, and leaving it NULL lets `wire_nonmp_photos`
        # fill it in once the scraper's photo step has fetched the file.
        photo_file = rec.get("photoFile")
        photo_uri = f"/media/photos/{photo_file}" if photo_file else None

        prev = conn.execute("SELECT external_stats_json FROM person WHERE person_id=?",
                            (pid,)).fetchone()
        stats = _merge_external_stats(
            _loads_json(prev["external_stats_json"]) if prev else None,
            rec.get("statistics"))

        conn.execute(
            """
            INSERT INTO person(person_id, label, label_full, firstname, lastname,
                               wikidata_id, wikipedia_url, date_of_birth, zodiac_sign,
                               chinese_zodiac_sign, photo_uri, photo_file,
                               seat, email, website, highest_education, active,
                               is_advocate, nationality, cv_url,
                               education_json, committees_json, offices_json,
                               external_stats_json, asset_declarations_json,
                               remuneration_json)
            VALUES (:pid, :label, :label_full, :firstname, :lastname,
                    :wikidata_id, :wikipedia_url, :date_of_birth, :zodiac_sign,
                    :chinese_zodiac_sign, :photo_uri, :photo_file,
                    :seat, :email, :website, :highest_education, :active,
                    1, :nationality, :cv_url, :education, :committees, :offices,
                    :external_stats, :asset_declarations, :remuneration)
            ON CONFLICT(person_id) DO UPDATE SET
                label=excluded.label,
                label_full=COALESCE(excluded.label_full, person.label_full),
                firstname=COALESCE(excluded.firstname, person.firstname),
                lastname=COALESCE(excluded.lastname, person.lastname),
                wikidata_id=COALESCE(excluded.wikidata_id, person.wikidata_id),
                wikipedia_url=COALESCE(excluded.wikipedia_url, person.wikipedia_url),
                date_of_birth=COALESCE(excluded.date_of_birth, person.date_of_birth),
                zodiac_sign=COALESCE(excluded.zodiac_sign, person.zodiac_sign),
                chinese_zodiac_sign=COALESCE(excluded.chinese_zodiac_sign,
                                             person.chinese_zodiac_sign),
                photo_uri=COALESCE(excluded.photo_uri, person.photo_uri),
                photo_file=COALESCE(excluded.photo_file, person.photo_file),
                seat=COALESCE(excluded.seat, person.seat),
                email=COALESCE(excluded.email, person.email),
                website=COALESCE(excluded.website, person.website),
                highest_education=COALESCE(excluded.highest_education,
                                           person.highest_education),
                active=COALESCE(excluded.active, person.active),
                is_advocate=1,
                nationality=COALESCE(excluded.nationality, person.nationality),
                cv_url=COALESCE(excluded.cv_url, person.cv_url),
                education_json=COALESCE(excluded.education_json, person.education_json),
                committees_json=COALESCE(excluded.committees_json, person.committees_json),
                offices_json=COALESCE(excluded.offices_json, person.offices_json),
                external_stats_json=excluded.external_stats_json,
                asset_declarations_json=COALESCE(excluded.asset_declarations_json,
                                                 person.asset_declarations_json),
                remuneration_json=COALESCE(excluded.remuneration_json,
                                           person.remuneration_json)
            """,
            {
                "pid": pid,
                "label": (rec.get("label") or pid).strip(),
                "label_full": rec.get("labelFull") or None,
                "firstname": rec.get("firstname"),
                "lastname": rec.get("lastname"),
                "wikidata_id": rec.get("wikidataId"),
                "wikipedia_url": rec.get("wikipediaUrl"),
                "date_of_birth": rec.get("dateOfBirth"),
                "zodiac_sign": rec.get("zodiacSign"),
                "chinese_zodiac_sign": rec.get("chineseZodiacSign"),
                "photo_uri": photo_uri,
                "photo_file": photo_file,
                "seat": rec.get("seat"),
                "email": rec.get("email"),
                "website": rec.get("website"),
                "highest_education": rec.get("highestEducation"),
                "active": _as_bool(rec.get("active")),
                "nationality": rec.get("nationality"),
                "cv_url": rec.get("cvUrl"),
                "education": _json_or_none(rec.get("education")),
                "committees": _json_or_none(rec.get("committeeMemberships")
                                            or rec.get("committees")),
                "offices": _json_or_none(rec.get("offices")),
                "external_stats": _json_or_none(stats),
                "asset_declarations": _json_or_none(rec.get("assetDeclarations")),
                "remuneration": _json_or_none(rec.get("remuneration")),
            },
        )

        _load_person_offices(conn, pid, rec.get("offices"), "roster")

        # The advocate's factionless membership row for this cycle. Scoped to
        # `faction_id IS NULL` on delete so it can never wipe a faction membership
        # the MP roster loaded for the same person and cycle.
        conn.execute("DELETE FROM membership WHERE person_id = ? "
                     "AND period_number IS ? AND faction_id IS NULL", (pid, period))
        conn.execute("INSERT INTO membership(person_id, faction_id, period_number, "
                     "position) VALUES (?, NULL, ?, ?)",
                     (pid, period, rec.get("mandate")))
    conn.commit()
    logger.info("Loaded %d nationality advocates (cycle %s)", len(data), period)
    return len(data)


# ---------------------------------------------------------------------------
# Office holders (tisztségviselők)
# ---------------------------------------------------------------------------

def _load_office_holders_file(conn: sqlite3.Connection, data_dir: Path) -> int:
    """Load ``processed/officeholders.json`` if the scrape has produced one.
    Returns the number of people whose name it corrected.

    Absent on a corpus scraped before this stage existed, which is not an error —
    profiles then fall back to dating an office from its speeches."""
    path = Path(data_dir) / "processed" / "officeholders.json"
    if not path.exists():
        logger.info("No officeholders.json in %s — skipping office terms",
                    path.parent)
        return 0
    return load_office_holders(conn, json.loads(path.read_text()))


def _correct_registry_name(conn: sqlite3.Connection, rec: dict) -> bool:
    """Bring a non-MP's stored name in line with the registry's current spelling.

    The registry corrects itself: Hoffman István was first published as
    "Hoffmann". Declarations and committee minutes are joined to a person by name
    (REP-18, BIZ-15), so a kept misspelling silently costs a profile both. MPs and
    advocates are left alone, their rosters own their names. A missing
    ``label_full`` stays missing: this corrects names, it does not add titles."""
    label = rec.get("label")
    if not label:
        return False
    full = rec.get("labelFull") or label
    new = (label, rec.get("firstname"), rec.get("lastname"))
    row = conn.execute(
        "SELECT label, firstname, lastname, label_full FROM person "
        "WHERE person_id = ? AND NOT COALESCE(is_mp, 0) "
        "AND NOT COALESCE(is_advocate, 0)", (rec["personID"],)).fetchone()
    if row is None or (tuple(row)[:3] == new and row[3] in (None, full)):
        return False
    conn.execute(
        "UPDATE person SET label = ?, firstname = ?, lastname = ?, "
        "label_full = CASE WHEN label_full IS NOT NULL THEN ? END "
        "WHERE person_id = ?", (*new, full, rec["personID"]))
    logger.info("Office-holder registry renames %s: %s -> %s",
                rec["personID"], row[3] or row[0], full)
    return True


def load_office_holders(conn: sqlite3.Connection, registry: dict) -> int:
    """Load the office-holder registry: every office (*tisztség*) term with its
    upstream start/end dates, for MPs and non-MPs alike (REP-2).

    This is what dates the office of a **non-MP** minister or state secretary: they
    are in no roster, so before this their profile could only bound the office by
    the speeches carrying it — never saying when it really began, nor that they
    still hold it.

    A registry entry for someone **not yet** in ``person`` is inserted as a stub
    (name + the split name, no mandate): over half of this registry never spoke in
    the House — MNB and Közbeszerzési Hatóság members, ministers who only ever
    appeared in writing — and the office listing (REP-11) is the parliament's own
    all-time listing, so leaving them out would silently halve it. Their profile is
    an office history and nothing else, which is what the source says about them.

    A non-MP already in ``person`` takes the registry's current name (see
    ``_correct_registry_name``). Returns how many did, because rows matched to a
    person by name have to be matched again after that.

    Safe to re-run — it replaces the registry-sourced terms of every person it names
    (ING-4), leaving the roster-sourced ones alone."""
    _ensure_person_office(conn)
    _ensure_advocate_columns(conn)
    data = registry.get("data", [])
    known = {r[0] for r in conn.execute("SELECT person_id FROM person")}
    people = terms = added = renamed = 0
    for rec in data:
        pid = rec.get("personID")
        if not pid:
            continue
        if pid not in known:
            _ensure_person(conn, pid, rec.get("label") or rec.get("labelFull"),
                           firstname=rec.get("firstname"),
                           lastname=rec.get("lastname"))
            # The registry is the only source of a non-MP's full (honorific) name.
            conn.execute("UPDATE person SET label_full = COALESCE(label_full, ?) "
                         "WHERE person_id = ?", (rec.get("labelFull"), pid))
            known.add(pid)
            added += 1
        elif _correct_registry_name(conn, rec):
            renamed += 1
        n = _load_person_offices(conn, pid, rec.get("offices"), "registry")
        if n:
            people += 1
            terms += n
    conn.commit()
    logger.info("Loaded %d office term(s) for %d people (%d new to the corpus, "
                "%d renamed)", terms, people, added, renamed)
    return renamed


# ---------------------------------------------------------------------------
# Bills (irományok) registry
# ---------------------------------------------------------------------------

# The dated child records an iromány's last update is read from (BILL-17), next
# to its own submission and promulgation dates. Deadlines are left out: they say
# what is due, not what happened.
_BILL_UPDATE_SOURCES = (("bill_event", "event_date"),
                        ("bill_committee_event", "event_date"),
                        ("bill_vote", "vote_date"),
                        ("bill_document", "doc_date"),
                        ("bill_motion", "submitted_date"))


def _bill_updated_date_missing(conn: sqlite3.Connection) -> bool:
    """Whether this DB's ``bill`` table predates ``updated_date`` (BILL-17)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(bill)")}
    return bool(cols) and "updated_date" not in cols


def _ensure_bill_updated_date(conn: sqlite3.Connection) -> None:
    """Add ``bill.updated_date`` in place if missing and fill it for every cycle.

    All cycles at once, because the archive ones have no other occasion: their
    bills files never change again, so no incremental update reloads them."""
    if _bill_updated_date_missing(conn):
        conn.execute("ALTER TABLE bill ADD COLUMN updated_date TEXT")
        refresh_bill_updated_dates(conn)


def _ensure_bill_texts(conn: sqlite3.Connection) -> None:
    """Add ``bill.texts_json`` in place if missing (BILL-2). Nothing to fill for
    the other cycles: the parts of a text come from the bills file itself."""
    if "texts_json" not in {r[1] for r in conn.execute("PRAGMA table_info(bill)")}:
        conn.execute("ALTER TABLE bill ADD COLUMN texts_json TEXT")


def refresh_bill_updated_dates(conn: sqlite3.Connection,
                               periods: list[int | None] | None = None) -> None:
    """Derive each iromány's last update — the latest date on its record — for
    ``periods``, or for every cycle when omitted (BILL-17).

    Upstream publishes no modification date, so this is the newest of the
    submission, the promulgation and the dated child records. A date still ahead
    of the load is passed over: the source has mistyped years ("2121-11-26" on a
    2021 committee event) that would otherwise head the list for a century."""
    dates = " UNION ALL ".join(
        ["SELECT bill.submitted_date AS d", "SELECT bill.promulgation_date"]
        + [f"SELECT {column} FROM {table} WHERE bill_id = bill.id"
           for table, column in _BILL_UPDATE_SOURCES])
    sql = f"UPDATE bill SET updated_date = (SELECT MAX(d) FROM ({dates}) WHERE d <= ?)"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if periods is None:
        conn.execute(sql, (now,))
    else:
        for period in periods:
            conn.execute(f"{sql} WHERE period_number IS ?", (now, period))


def load_bills(conn: sqlite3.Connection, registry: dict) -> int:
    """Load a cycle's bills + sponsors (Bills module). Re-ingesting a cycle
    replaces its bills (idempotent, ING-4). Sponsors join to the shared person
    and faction tables (EXT-2); a sponsor whose kepviseloId isn't a known MP
    (or a government/committee submitter) keeps its display label but no link."""
    meta = registry.get("meta", {})
    period = meta.get("cycle")
    data = registry.get("data", [])

    if period is not None:
        conn.execute("INSERT INTO electoral_period(number) VALUES (?) "
                     "ON CONFLICT(number) DO NOTHING", (period,))
    # A pre-existing DB predates the motion-number index the vote subjects resolve
    # through (schema.sql); it lands with the next bills load, no rebuild needed.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bill_motion_number "
                 "ON bill_motion(bill_number)")
    _ensure_bill_updated_date(conn)
    _ensure_bill_texts(conn)

    # Replace this cycle's bills (delete children first for the FK). Every
    # per-bill child table is cleared so a re-ingest is fully idempotent.
    # bill_motion_sponsor keys on motion_id (not bill_id), so clear it first
    # via its parent motions before the bill-id-keyed tables are wiped.
    conn.execute(
        "DELETE FROM bill_motion_sponsor WHERE motion_id IN "
        "(SELECT id FROM bill_motion WHERE bill_id IN "
        "(SELECT id FROM bill WHERE period_number IS ?))", (period,))
    # The derived §6C links reference these bills; clear them so the delete below
    # isn't blocked by a foreign key (rebuild_portfolios re-derives them).
    _drop_portfolio_links(
        conn, "portfolio_bill",
        "bill_id IN (SELECT id FROM bill WHERE period_number IS ?)", (period,))
    # An order paper's items point at the bills they announce (NR-3). That link
    # is derived from the printed iromány number, so it is re-resolved below
    # rather than being something this delete may not step on.
    _unlink_agenda_bills(conn, period)
    # The iromány topic labels (TOPIC-8) key on these bills as well. They are
    # derived too: an update that reloads a cycle's bills re-runs
    # rebuild_bill_topics for exactly that cycle right after, so clear them here
    # rather than let them block the delete. A DB from before TOPIC-8 has none.
    if _table_exists(conn, "bill_topic"):
        conn.execute(
            "DELETE FROM bill_topic WHERE bill_id IN "
            "(SELECT id FROM bill WHERE period_number IS ?)", (period,))
    child_tables =("bill_sponsor", "bill_event", "bill_committee_event",
                    "bill_vote", "bill_deadline", "bill_committee",
                    "bill_document", "bill_motion_summary", "bill_motion")
    for tbl in child_tables:
        conn.execute(
            f"DELETE FROM {tbl} WHERE bill_id IN "
            "(SELECT id FROM bill WHERE period_number IS ?)", (period,))
    conn.execute("DELETE FROM bill WHERE period_number IS ?", (period,))

    def _person(pid):
        """A kepviseloId, but only if it's a known MP (so the FK holds)."""
        if pid and conn.execute(
                "SELECT 1 FROM person WHERE person_id=?", (pid,)).fetchone():
            return pid
        return None

    for rec in data:
        bid = rec.get("billId")
        if not bid:
            continue
        text_url = rec.get("textUrl")
        h = (rec.get("detail") or {}).get("header") or {}
        conn.execute(
            """INSERT INTO bill(id, bill_number, number_sort, period_number,
                   title, type, main_type, status, submitted_date, text_url,
                   text_caption, texts_json, source_url, no_text, stages_json,
                   subtype, character, negotiation_mode, status_type,
                   current_event, promulgation_number, mk_number,
                   promulgation_date, remark, last_modifier,
                   kozlony_url, kozlony_doc_url)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                   bill_number=excluded.bill_number, number_sort=excluded.number_sort,
                   period_number=excluded.period_number, title=excluded.title,
                   type=excluded.type, main_type=excluded.main_type,
                   status=excluded.status, submitted_date=excluded.submitted_date,
                   text_url=excluded.text_url, text_caption=excluded.text_caption,
                   texts_json=excluded.texts_json,
                   source_url=excluded.source_url, no_text=excluded.no_text,
                   stages_json=excluded.stages_json,
                   subtype=excluded.subtype, character=excluded.character,
                   negotiation_mode=excluded.negotiation_mode,
                   status_type=excluded.status_type, current_event=excluded.current_event,
                   promulgation_number=excluded.promulgation_number,
                   mk_number=excluded.mk_number, promulgation_date=excluded.promulgation_date,
                   remark=excluded.remark, last_modifier=excluded.last_modifier,
                   kozlony_url=excluded.kozlony_url,
                   kozlony_doc_url=excluded.kozlony_doc_url""",
            (bid, rec.get("billNumber"), rec.get("billNumberSort"), period,
             rec.get("title"), rec.get("type"), rec.get("mainType"),
             rec.get("status"), rec.get("submittedDate"), text_url,
             rec.get("textCaption"), _json_or_none(rec.get("texts")),
             bill_page_url(bid) or rec.get("sourceUrl") or text_url
             or _BILL_PORTAL_FALLBACK,
             1 if rec.get("noText") else 0, _json_or_none(rec.get("stages")),
             h.get("subtype"), h.get("character"), h.get("negotiationMode"),
             h.get("statusType"), h.get("currentEvent"), h.get("promulgationNumber"),
             h.get("mkNumber"), h.get("promulgationDate"), h.get("remark"),
             h.get("lastModifier"), _kozlony_url(h), h.get("kozlonyDocUrl")))

        for i, sp in enumerate(rec.get("sponsors") or []):
            pid = _person(sp.get("personID"))
            faction_id = None
            ext = sp.get("factionId")
            if ext is not None:
                frow = conn.execute("SELECT id FROM faction WHERE ext_id=?",
                                    (ext,)).fetchone()
                faction_id = frow["id"] if frow else None
            conn.execute(
                "INSERT INTO bill_sponsor(bill_id, person_id, faction_id, label, ord) "
                "VALUES (?,?,?,?,?)",
                (bid, pid, faction_id, sp.get("label"), i))

        _load_bill_detail(conn, bid, rec.get("detail") or {}, _person)
    refresh_bill_updated_dates(conn, [period])
    _relink_agenda_bills(conn)
    conn.commit()
    logger.info("Loaded %d bills (cycle %s)", len(data), period)
    return len(data)


def _load_bill_detail(conn: sqlite3.Connection, bill_id: str, detail: dict,
                      resolve_person) -> None:
    """Insert one bill's adatlap detail (events, votes, committees, deadlines,
    documents, motion summary, and the individual non-self-standing motions with
    their submitters) into the child tables. ``resolve_person`` maps a
    kepviseloId to a known person_id or None (EXT-2)."""
    for i, e in enumerate(detail.get("events") or []):
        conn.execute(
            """INSERT INTO bill_event(bill_id, ord, event_date, name, person_id,
                   related_label, committee_id, speech_number, speech_id,
                   vote_id, remark)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (bill_id, i, e.get("date"), e.get("name"),
             resolve_person(e.get("personID")), e.get("relatedLabel"),
             e.get("committeeId"), e.get("speechNumber"), e.get("speechId"),
             e.get("voteId"), e.get("remark")))

    for i, e in enumerate(detail.get("committeeEvents") or []):
        conn.execute(
            """INSERT INTO bill_committee_event(bill_id, ord, event_date, name,
                   committee, committee_id, person_id, person_label, amendment,
                   overreaching_amendment, report)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (bill_id, i, e.get("date"), e.get("name"), e.get("committee"),
             e.get("committeeId"), resolve_person(e.get("personID")),
             e.get("personLabel"), e.get("amendment"),
             e.get("overreachingAmendment"), e.get("report")))

    for i, v in enumerate(detail.get("votes") or []):
        conn.execute(
            """INSERT INTO bill_vote(bill_id, ord, vote_id, vote_date, subject,
                   yes, no, abstain, result)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (bill_id, i, v.get("voteId"), v.get("date"), v.get("subject"),
             v.get("yes"), v.get("no"), v.get("abstain"), v.get("result")))

    for i, d in enumerate(detail.get("deadlines") or []):
        conn.execute(
            "INSERT INTO bill_deadline(bill_id, ord, name, deadline, reference, remark) "
            "VALUES (?,?,?,?,?,?)",
            (bill_id, i, d.get("name"), d.get("deadline"), d.get("reference"),
             d.get("remark")))

    for i, c in enumerate(detail.get("committees") or []):
        conn.execute(
            "INSERT INTO bill_committee(bill_id, ord, committee, committee_id, "
            "role, reference, parts) VALUES (?,?,?,?,?,?,?)",
            (bill_id, i, c.get("committee"), c.get("committeeId"), c.get("role"),
             c.get("reference"), c.get("parts")))

    for i, d in enumerate(detail.get("documents") or []):
        conn.execute(
            "INSERT INTO bill_document(bill_id, ord, kind, title, url, doc_date, "
            "published) VALUES (?,?,?,?,?,?,?)",
            (bill_id, i, d.get("kind"), d.get("title"), d.get("url"),
             d.get("date"), d.get("published")))

    for i, m in enumerate(detail.get("motionSummary") or []):
        conn.execute(
            "INSERT INTO bill_motion_summary(bill_id, ord, type, valid, withdrawn, "
            "total) VALUES (?,?,?,?,?,?)",
            (bill_id, i, m.get("type"), m.get("valid"), m.get("withdrawn"),
             m.get("total")))

    def _faction(ext):
        if ext is None:
            return None
        frow = conn.execute("SELECT id FROM faction WHERE ext_id=?", (ext,)).fetchone()
        return frow["id"] if frow else None

    # The individual non-self-standing motions (each its own iromány with a PDF);
    # their submitters link to an MP profile where the kepviseloId is a known MP.
    for i, m in enumerate(detail.get("motions") or []):
        cur = conn.execute(
            """INSERT INTO bill_motion(bill_id, ord, iromany_id, bill_number,
                   number_sort, main_type, type, submitted_date, text_url,
                   text_caption, no_text, has_vote, note)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (bill_id, i, m.get("iromanyId"), m.get("billNumber"),
             m.get("billNumberSort"), m.get("mainType"), m.get("type"),
             m.get("submittedDate"), m.get("textUrl"), m.get("textCaption"),
             1 if m.get("noText") else 0, 1 if m.get("hasVote") else 0,
             m.get("note")))
        motion_id = cur.lastrowid
        for j, sp in enumerate(m.get("sponsors") or []):
            conn.execute(
                "INSERT INTO bill_motion_sponsor(motion_id, person_id, faction_id, "
                "label, ord) VALUES (?,?,?,?,?)",
                (motion_id, resolve_person(sp.get("personID")),
                 _faction(sp.get("factionId")), sp.get("label"), j))


# ---------------------------------------------------------------------------
# What a bill changes (BILL-14..16)
# ---------------------------------------------------------------------------

_LAW_CHANGE_TABLES = ("amendment_point", "amendment_doc", "bill_evolution",
                      "law_change_unresolved", "law_change", "law_change_law",
                      "law_change_bill")


# Columns added to a law-change table after it first shipped: a DB that has the
# table from before gets them in place.
_LAW_CHANGE_ADDED_COLUMNS = (("law_change", "after_units", "TEXT"),
                             ("law_change", "anchor", "TEXT"),
                             ("bill_evolution", "provision_from", "TEXT"),
                             ("law_change_law", "includes_json", "TEXT"),
                             ("law_change", "before_units", "TEXT"),
                             ("amendment_point", "page", "INTEGER"))


def _ensure_law_change_tables(conn: sqlite3.Connection) -> None:
    """Create the law-change tables in place if missing, so the feature also
    lands through the incremental ``--update`` path (which snapshots the live DB
    instead of re-running schema.sql). The DDL is read out of schema.sql's own
    law-change block rather than copied here, so the two cannot drift."""
    if not _table_exists(conn, "law_text"):
        schema = SCHEMA_PATH.read_text(encoding="utf-8")
        start = schema.index("CREATE TABLE law_change_bill")
        end = schema.index("-- Votes module (szavazások)")
        block = schema[start:end].rsplit("-- ----", 1)[0]
        conn.executescript(block.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ")
                           .replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS "))
    for table, column, decl in _LAW_CHANGE_ADDED_COLUMNS:
        if column not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def load_law_changes(conn: sqlite3.Connection, registry: dict) -> int:
    """Load one cycle's law changes (``processed/law-changes-<cycle>.json``),
    replacing that cycle's rows. Bills are referenced by id only (no foreign
    key, see schema.sql), so this neither needs the bills loaded first nor is
    disturbed by their reload."""
    _ensure_law_change_tables(conn)
    period = (registry.get("meta") or {}).get("cycle")
    conn.execute("DELETE FROM amendment_point WHERE amendment_id IN "
                 "(SELECT id FROM amendment_doc WHERE period_number IS ?)", (period,))
    conn.execute("DELETE FROM law_change WHERE period_number IS ?", (period,))
    for tbl in ("amendment_doc", "bill_evolution", "law_change_unresolved",
                "law_change_law", "law_change_bill"):
        conn.execute(f"DELETE FROM {tbl} WHERE period_number IS ?", (period,))

    n = 0
    for rec in registry.get("data") or []:
        bid = rec.get("billId")
        if not bid:
            continue
        n += 1
        src = rec.get("source") or {}
        act = rec.get("act") or {}
        ev = rec.get("evolution") or {}
        conn.execute(
            """INSERT OR REPLACE INTO law_change_bill(bill_id, period_number,
                   source_number, source_url, source_kind, scan, act_label, act_doc,
                   act_url, final, computed_at, stats_json, evolution_from,
                   evolution_from_url, evolution_to, evolution_to_url,
                   evolution_unchanged)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (bid, period, src.get("number"), src.get("url"), src.get("kind"),
             1 if rec.get("scan") else 0, act.get("label"), act.get("docId"),
             act.get("url"), 1 if rec.get("final") else 0, rec.get("computedAt"),
             _json_or_none(rec.get("stats")),
             (ev.get("from") or {}).get("number"), (ev.get("from") or {}).get("url"),
             (ev.get("to") or {}).get("number"), (ev.get("to") or {}).get("url"),
             ev.get("unchanged")))
        for i, law in enumerate(rec.get("laws") or []):
            base, target = law.get("base") or {}, law.get("target") or {}
            cur = conn.execute(
                """INSERT INTO law_change_law(bill_id, period_number, ord, doc_id,
                       title, abbr, url, method, base_version, base_from, base_to,
                       target_version, target_from, target_to, includes_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (bid, period, i, law.get("docId"), law.get("title"), law.get("abbr"),
                 law.get("url"), law.get("method"), base.get("version"),
                 base.get("from"), base.get("to"), target.get("version"),
                 target.get("from"), target.get("to"), _json_or_none(law.get("includes"))))
            law_id = cur.lastrowid
            conn.executemany(
                """INSERT INTO law_change(law_id, bill_id, period_number, ord, jh, ref,
                       ops, provisions, before_text, after_text, url, after_units,
                       anchor, before_units)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                [(law_id, bid, period, j, c.get("jh"), c.get("ref"),
                  ",".join(c.get("ops") or []),
                  json.dumps(c.get("provisions") or [], ensure_ascii=False),
                  c.get("before"), c.get("after"), c.get("url"),
                  # [] is an answer (the unit is gone), not a missing one
                  json.dumps(c["afterUnits"], ensure_ascii=False)
                  if c.get("afterUnits") is not None else None, c.get("anchor"),
                  json.dumps(c["beforeUnits"], ensure_ascii=False)
                  if c.get("beforeUnits") is not None else None)
                 for j, c in enumerate(law.get("changes") or [])])
        conn.executemany(
            """INSERT INTO law_change_unresolved(bill_id, period_number, ord, provision,
                   doc_id, reason, text) VALUES (?,?,?,?,?,?,?)""",
            [(bid, period, i, u.get("provision"), u.get("docId"), u.get("reason"),
              u.get("text")) for i, u in enumerate(rec.get("unresolved") or [])])
        conn.executemany(
            """INSERT INTO bill_evolution(bill_id, period_number, ord, provision,
                   provision_from, before_text, after_text) VALUES (?,?,?,?,?,?,?)""",
            [(bid, period, i, p.get("key"), p.get("from"), p.get("before"), p.get("after"))
             for i, p in enumerate(ev.get("provisions") or [])])
        for i, a in enumerate(rec.get("amendments") or []):
            cur = conn.execute(
                """INSERT INTO amendment_doc(bill_id, period_number, ord, motion_number,
                       type, url, scan, marked, error) VALUES (?,?,?,?,?,?,?,?,?)""",
                (bid, period, i, a.get("number"), a.get("type"), a.get("url"),
                 1 if a.get("scan") else 0, 1 if a.get("marked") else 0, a.get("error")))
            conn.executemany(
                """INSERT INTO amendment_point(amendment_id, ord, point, target, kind,
                       segments_json, page) VALUES (?,?,?,?,?,?,?)""",
                [(cur.lastrowid, j, p.get("n"), p.get("target"), p.get("kind"),
                  json.dumps(p.get("segments") or [], ensure_ascii=False), p.get("page"))
                 for j, p in enumerate(a.get("points") or [])])
    conn.commit()
    logger.info("Loaded law changes for %d bills (cycle %s)", n, period)
    return n


def load_law_texts(conn: sqlite3.Connection, path: Path) -> int:
    """Load one cycle's law texts (``processed/law-texts-<cycle>.jsonl.gz``):
    the njt states its law diffs were read against, whole, for the full-law
    view. Read a line — one law — at a time, since the file holds a hundred-odd
    megabytes of text; each state is stored zlib-compressed (a fifth of its
    size), as it is only ever served whole."""
    _ensure_law_change_tables(conn)
    n = 0
    period = None
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for i, line in enumerate(fh):
            row = json.loads(line)
            if i == 0:
                period = (row.get("meta") or {}).get("cycle")
                conn.execute("DELETE FROM law_text WHERE period_number IS ?", (period,))
                continue
            units = json.dumps(row.get("units") or [], ensure_ascii=False,
                               separators=(",", ":"))
            conn.execute(
                "INSERT OR REPLACE INTO law_text(period_number, doc_id, version, title, units) "
                "VALUES (?,?,?,?,?)",
                (period, row["docId"], row["version"], row.get("title"),
                 zlib.compress(units.encode("utf-8"), 6)))
            n += 1
    conn.commit()
    logger.info("Loaded %d law text(s) (cycle %s)", n, period)
    return n


# ---------------------------------------------------------------------------
# Votes (szavazások) registry
# ---------------------------------------------------------------------------

# Normalize the raw Hungarian vote type to a stable code for counting/colouring.
_VOTE_CODES = {
    "Igen": "yes",
    "Nem": "no",
    "Tartózkodás": "abstain",
    "Nem szavazott": "novote",
    "Jelen, nem szavazott": "novote",
    "Előre bejelentett hiányzó": "absent",
}


def _vote_code(value: str | None) -> str | None:
    if not value:
        return None
    return _VOTE_CODES.get(value.strip(), "other")


def load_votes(conn: sqlite3.Connection, registry: dict) -> int:
    """Load a cycle's roll-call votes (Votes module). Re-ingesting a cycle
    replaces its votes (idempotent, ING-4). The per-MP roll call joins to the
    shared person entity, each vote subject to a held bill, and each faction
    breakdown to the shared faction entity (EXT-2). A vote's id is the upstream
    szavazasId, matching ``bill_vote.vote_id`` — the link is by that shared key.

    Must run after representatives and bills so the person/bill/faction links
    resolve against already-loaded core entities."""
    meta = registry.get("meta", {})
    period = meta.get("cycle")
    data = registry.get("data", [])

    if period is not None:
        conn.execute("INSERT INTO electoral_period(number) VALUES (?) "
                     "ON CONFLICT(number) DO NOTHING", (period,))

    # Replace this cycle's votes (children first for the FK).
    for tbl in ("vote_record", "vote_faction_stat", "vote_subject"):
        conn.execute(
            f"DELETE FROM {tbl} WHERE vote_id IN "
            "(SELECT id FROM vote WHERE period_number IS ?)", (period,))
    conn.execute("DELETE FROM vote WHERE period_number IS ?", (period,))

    def _person(pid):
        if pid and conn.execute(
                "SELECT 1 FROM person WHERE person_id=?", (pid,)).fetchone():
            return pid
        return None

    def _faction(name):
        if not name:
            return None
        frow = conn.execute("SELECT id FROM faction WHERE label=?",
                            (name.strip(),)).fetchone()
        return frow["id"] if frow else None

    for rec in data:
        vid = rec.get("voteId")
        if not vid:
            continue
        detail = rec.get("detail") or {}
        h = detail.get("header") or {}
        # The upstream `hasKepviselo` flag is unreliable (false even when a roll
        # call exists), so derive has_per_mp from whether records were actually
        # returned — that is what the UI keys the roll-call section on.
        has_per_mp = 1 if (detail.get("records")) else 0
        conn.execute(
            """INSERT INTO vote(id, period_number, vote_datetime, voting_mode,
                   subject, result, yes, no, abstain, total_votes, has_per_mp, remark)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (vid, period, rec.get("datetime"), rec.get("votingMode"),
             rec.get("subject"), rec.get("result"), rec.get("yes"),
             rec.get("no"), rec.get("abstain"), h.get("totalVotes"),
             has_per_mp, h.get("remark")))

        for i, s in enumerate(rec.get("subjects") or []):
            # Store the raw iromanyId; the bill link is resolved at query time so
            # re-ingesting bills can't break votes (EXT-1).
            conn.execute(
                "INSERT INTO vote_subject(vote_id, ord, iromany_id, "
                "bill_number, title) VALUES (?,?,?,?,?)",
                (vid, i, s.get("billId"), s.get("billNumber"), s.get("title")))

        for r in detail.get("records") or []:
            conn.execute(
                "INSERT INTO vote_record(vote_id, person_id, name, faction_name, "
                "value, value_code) VALUES (?,?,?,?,?,?)",
                (vid, _person(r.get("personID")), r.get("name"),
                 r.get("factionName"), r.get("voteValue"),
                 _vote_code(r.get("voteValue"))))

        for i, fs in enumerate(detail.get("factionStats") or []):
            conn.execute(
                """INSERT INTO vote_faction_stat(vote_id, ord, faction_id,
                       faction_name, total, yes, no, abstain, absent, not_voting,
                       against_faction)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (vid, i, _faction(fs.get("factionName")), fs.get("factionName"),
                 fs.get("total"), fs.get("yes"), fs.get("no"), fs.get("abstain"),
                 fs.get("absent"), fs.get("notVoting"), fs.get("againstFaction")))

    conn.commit()
    logger.info("Loaded %d votes (cycle %s)", len(data), period)
    return len(data)


# ---------------------------------------------------------------------------
# Committees (bizottságok) registry
# ---------------------------------------------------------------------------

def _ensure_committee_tables(conn: sqlite3.Connection) -> None:
    """Create the §6F tables on a pre-existing DB, so the committees land on an
    already-built deployment through the incremental update alone (which
    snapshots the live DB rather than re-running schema.sql). Mirrors the
    definitions in schema.sql — a no-op on a freshly built DB."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS committee (
            id TEXT PRIMARY KEY,
            period_number INTEGER REFERENCES electoral_period(number),
            name TEXT NOT NULL,
            parent_id TEXT REFERENCES committee(id),
            kind TEXT, standing_code TEXT, code TEXT, email TEXT, site_url TEXT,
            date_start TEXT, date_end TEXT, ord INTEGER,
            meetings INTEGER, total_minutes INTEGER, quorate INTEGER,
            inquorate INTEGER);
        CREATE INDEX IF NOT EXISTS idx_committee_period ON committee(period_number);
        CREATE INDEX IF NOT EXISTS idx_committee_parent ON committee(parent_id);
        CREATE TABLE IF NOT EXISTS committee_member (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            committee_id TEXT NOT NULL REFERENCES committee(id),
            person_id TEXT REFERENCES person(person_id),
            name TEXT, role TEXT, role_label TEXT,
            faction_id INTEGER REFERENCES faction(id), faction_name TEXT,
            governing INTEGER, ord INTEGER);
        CREATE INDEX IF NOT EXISTS idx_committee_member_committee
            ON committee_member(committee_id);
        CREATE INDEX IF NOT EXISTS idx_committee_member_person
            ON committee_member(person_id);
        CREATE TABLE IF NOT EXISTS committee_term (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            committee_id TEXT NOT NULL REFERENCES committee(id),
            person_id TEXT REFERENCES person(person_id),
            name TEXT, kind TEXT, role TEXT, role_label TEXT, faction_name TEXT,
            date_start TEXT, date_end TEXT, reason TEXT, replacing TEXT);
        CREATE INDEX IF NOT EXISTS idx_committee_term_committee
            ON committee_term(committee_id);
        CREATE INDEX IF NOT EXISTS idx_committee_term_person
            ON committee_term(person_id);
        CREATE TABLE IF NOT EXISTS committee_meeting (
            id TEXT PRIMARY KEY,
            committee_id TEXT NOT NULL REFERENCES committee(id),
            period_number INTEGER REFERENCES electoral_period(number),
            number INTEGER, number_in_year TEXT, held_at TEXT, kind TEXT,
            quorum TEXT, duration_s INTEGER, minutes_url TEXT);
        CREATE INDEX IF NOT EXISTS idx_committee_meeting_committee
            ON committee_meeting(committee_id);
        CREATE INDEX IF NOT EXISTS idx_committee_meeting_period
            ON committee_meeting(period_number);
        CREATE INDEX IF NOT EXISTS idx_committee_meeting_date
            ON committee_meeting(held_at);
        CREATE TABLE IF NOT EXISTS committee_document (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            committee_id TEXT NOT NULL REFERENCES committee(id),
            period_number INTEGER REFERENCES electoral_period(number),
            role TEXT, bill_id TEXT, bill_number TEXT, title TEXT,
            doc_type TEXT, status TEXT, referred_at TEXT, text_url TEXT,
            sponsors TEXT);
        CREATE INDEX IF NOT EXISTS idx_committee_document_committee
            ON committee_document(committee_id);
        CREATE INDEX IF NOT EXISTS idx_committee_document_bill
            ON committee_document(bill_id);
        CREATE INDEX IF NOT EXISTS idx_committee_document_period
            ON committee_document(period_number);
        CREATE TABLE IF NOT EXISTS committee_upcoming (
            id TEXT PRIMARY KEY,
            committee_id TEXT REFERENCES committee(id),
            period_number INTEGER REFERENCES electoral_period(number),
            committee_name TEXT, starts_on TEXT, starts_at TEXT, venue TEXT,
            cancelled INTEGER DEFAULT 0);
        CREATE INDEX IF NOT EXISTS idx_committee_upcoming_date
            ON committee_upcoming(starts_on);
        CREATE INDEX IF NOT EXISTS idx_committee_upcoming_period
            ON committee_upcoming(period_number);
    """)


# Registries scraped before `felicitas._committee_file_url` put a slash between
# the host and the path carry 1 422 minutes links (all of cycle 40's, 223 of
# cycle 41's) of the form `https://www.parlament.hubiz40/…` — a host that does
# not resolve. Repaired here against the known base, exactly as
# `parlamonitor.committees.minutes_scrape.normalise_url` does for the fetcher,
# so the meeting list stops linking a dead host without re-scraping four cycles.
_COMMITTEE_FILE_BASE = "https://www.parlament.hu"


def _committee_file_url(url: str | None) -> str | None:
    if url and url.startswith(_COMMITTEE_FILE_BASE):
        rest = url[len(_COMMITTEE_FILE_BASE):]
        if rest and not rest.startswith("/"):
            return f"{_COMMITTEE_FILE_BASE}/{rest}"
    return url


def load_committees(conn: sqlite3.Connection, registry: dict) -> int:
    """Load a cycle's committees (Committees module, §6F). Re-ingesting a cycle
    replaces its committees and everything hanging off them (idempotent, ING-4).

    Seats and terms join to the shared person and faction entities, and each
    iromány keeps its upstream id so it resolves to a held `bill` at query time
    (EXT-2) — the same late-binding `vote_subject` uses, so re-ingesting bills
    cannot break committees (EXT-1).

    Must run after representatives (so a seat's holder is a loaded `person`) and
    after bills (so the documents resolve). A committee member who is not in the
    roster — a minister sitting ex officio, an MP whose mandate the cycle's
    registry predates — keeps their name label and no link, like every other
    unresolved person reference (SCR-5); no stub person is created, because a
    committee seat alone is not a parliamentary career the site can show.
    """
    _ensure_committee_tables(conn)
    meta = registry.get("meta", {})
    period = meta.get("cycle")
    bodies = registry.get("data", [])

    if period is not None:
        conn.execute("INSERT INTO electoral_period(number) VALUES (?) "
                     "ON CONFLICT(number) DO NOTHING", (period,))

    # The minutes and the recordings reference this cycle's *meetings* and
    # *bodies*, so they have to go before either can be deleted — otherwise a
    # routine committee refresh dies on a foreign key on any deployment that has
    # read a jegyzőkönyv. Both are rebuilt by the stages that run straight after
    # this one, which is why clearing them here is safe as well as necessary.
    _clear_committee_dependents(conn, period)

    # Replace this cycle's committees, children first for the FKs. The children
    # are keyed by their committee, so they are deleted through it.
    held = ("SELECT id FROM committee WHERE period_number IS ?")
    for tbl in ("committee_member", "committee_term", "committee_meeting",
                "committee_document"):
        conn.execute(f"DELETE FROM {tbl} WHERE committee_id IN ({held})", (period,))
    # The schedule is keyed by cycle rather than by committee: it can name a
    # body the registry does not hold (an eseti bizottság announced before it
    # is constituted), so deleting it through `committee` would leave those rows
    # behind for ever.
    conn.execute("DELETE FROM committee_upcoming WHERE period_number IS ?",
                 (period,))
    # Subcommittees reference their parent, so they go before the parents do.
    conn.execute("DELETE FROM committee WHERE period_number IS ? "
                 "AND parent_id IS NOT NULL", (period,))
    conn.execute("DELETE FROM committee WHERE period_number IS ?", (period,))

    known_people = {r[0] for r in conn.execute("SELECT person_id FROM person")}

    def _person(pid):
        return pid if pid in known_people else None

    faction_ids: dict[str, int | None] = {}

    def _faction(name):
        if not name:
            return None
        if name not in faction_ids:
            row = conn.execute("SELECT id FROM faction WHERE label=?",
                               (name.strip(),)).fetchone()
            faction_ids[name] = row["id"] if row else None
        return faction_ids[name]

    # Main committees before subcommittees: the child's parent_id is a real FK,
    # so the parent row has to exist first.
    for body in sorted(bodies, key=lambda b: bool(b.get("parentId"))):
        stats = body.get("meetingStats") or {}
        conn.execute(
            """INSERT INTO committee(id, period_number, name, parent_id, kind,
                   standing_code, code, email, site_url, date_start, date_end,
                   ord, meetings, total_minutes, quorate, inquorate)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (body.get("committeeId"), period, body.get("name"),
             body.get("parentId"), body.get("type"), body.get("standingCode"),
             body.get("code"), body.get("email"), body.get("siteUrl"),
             body.get("dateStart"), body.get("dateEnd"), body.get("ord"),
             stats.get("meetings"), stats.get("totalMinutes"),
             stats.get("quorate"), stats.get("inquorate")))

    ids = {b.get("committeeId") for b in bodies}

    dropped: dict[str, int] = {}

    def _rows(key):
        """The registry's rows for `key`, minus any naming a body this cycle's
        listing does not hold — an FK the DELETE above would later orphan.

        A drop here is not routine: it means the registry's own body listing
        disagrees with its detail, which is exactly what the `albizottsagId` /
        `bizottsagId` trap produces (see the scraper README). So they are
        counted and warned about rather than passed over — otherwise a half-read
        registry loads silently and only the row counts, logged from the file's
        own `meta`, would ever have said so."""
        kept = [r for r in (registry.get(key) or []) if r.get("committeeId") in ids]
        missing = len(registry.get(key) or []) - len(kept)
        if missing:
            dropped[key] = missing
        return kept

    for m in _rows("members"):
        conn.execute(
            """INSERT INTO committee_member(committee_id, person_id, name, role,
                   role_label, faction_id, faction_name, governing, ord)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (m["committeeId"], _person(m.get("personID")), m.get("name"),
             m.get("role"), m.get("roleLabel"), _faction(m.get("factionName")),
             m.get("factionName"), 1 if m.get("governing") else 0, m.get("ord")))

    for t in _rows("terms"):
        conn.execute(
            """INSERT INTO committee_term(committee_id, person_id, name, kind,
                   role, role_label, faction_name, date_start, date_end, reason,
                   replacing)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (t["committeeId"], _person(t.get("personID")), t.get("name"),
             t.get("kind"), t.get("role"), t.get("roleLabel"),
             t.get("factionName"), t.get("dateStart"), t.get("dateEnd"),
             t.get("reason"), t.get("replacing")))

    for mt in _rows("meetings"):
        conn.execute(
            """INSERT INTO committee_meeting(id, committee_id, period_number,
                   number, number_in_year, held_at, kind, quorum, duration_s,
                   minutes_url)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (mt.get("meetingId"), mt["committeeId"], period, mt.get("number"),
             mt.get("numberInYear"), mt.get("datetime"), mt.get("kind"),
             mt.get("quorum"), mt.get("durationS"),
             _committee_file_url(mt.get("minutesUrl"))))

    for d in _rows("documents"):
        conn.execute(
            """INSERT INTO committee_document(committee_id, period_number, role,
                   bill_id, bill_number, title, doc_type, status, referred_at,
                   text_url, sponsors)
               VALUES (?,?,'discussed',?,?,?,NULL,?,?,NULL,?)""",
            (d["committeeId"], period, d.get("billId"), d.get("billNumber"),
             d.get("title"), d.get("status"), d.get("referredAt"),
             json.dumps(d.get("sponsors") or [], ensure_ascii=False)))

    for d in _rows("submissions"):
        conn.execute(
            """INSERT INTO committee_document(committee_id, period_number, role,
                   bill_id, bill_number, title, doc_type, status, referred_at,
                   text_url, sponsors)
               VALUES (?,?,?,?,?,?,?,NULL,NULL,?,NULL)""",
            (d["committeeId"], period, d.get("kind"), d.get("billId"),
             d.get("billNumber"), d.get("title"), d.get("docType"),
             d.get("textUrl")))

    # …and inserted with the committee link resolved only where we hold the
    # body, so the FK holds and the row still shows with its name (SCR-5).
    for u in registry.get("upcoming") or []:
        uid = u.get("meetingId")
        if not uid:
            continue
        cid = u.get("committeeId")
        conn.execute(
            """INSERT INTO committee_upcoming(id, committee_id, period_number,
                   committee_name, starts_on, starts_at, venue, cancelled)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                   committee_id=excluded.committee_id,
                   period_number=excluded.period_number,
                   committee_name=excluded.committee_name,
                   starts_on=excluded.starts_on, starts_at=excluded.starts_at,
                   venue=excluded.venue, cancelled=excluded.cancelled""",
            (uid, cid if cid in ids else None, period, u.get("committeeName"),
             u.get("date"), u.get("time"), u.get("venue"),
             1 if u.get("cancelled") else 0))

    conn.commit()
    # Counted from the DB, not from the registry's own `meta`: those are what
    # the scrape found, and the whole point of the filter above is that the two
    # can differ. A load that dropped rows must not report a clean one.
    def _n(table):
        return conn.execute(
            f"SELECT COUNT(*) FROM {table} t JOIN committee c ON c.id = t.committee_id "
            "WHERE c.period_number IS ?", (period,)).fetchone()[0]

    logger.info("Loaded %d committees (cycle %s): %d seats, %d terms, "
                "%d meetings, %d documents", len(bodies), period,
                _n("committee_member"), _n("committee_term"),
                _n("committee_meeting"), _n("committee_document"))
    if dropped:
        logger.warning(
            "Cycle %s committees: %s row(s) named a body the registry's own "
            "listing does not hold and were NOT loaded — the scrape is "
            "inconsistent with itself; re-run the committees stage",
            period, ", ".join(f"{n} {k}" for k, n in sorted(dropped.items())))
    return len(bodies)


# magyarkozlony.hu carries no issue before 1998: its listing page for one says
# "Nincs megjeleníthető tartalom" (nothing to show). The scraper used to keep that
# listing as the fallback link whenever it found no PDF in it, so the 1990-93
# promulgations (215 bills) linked an empty page. From 1998 every link resolves.
_KOZLONY_ONLINE_FROM = 1998


def _kozlony_url(h: dict) -> str | None:
    """The gazette listing link, unless it is one of those empty pre-1998 pages.
    (A later year with no PDF link is a fetch that failed, so it is kept.)"""
    url = h.get("kozlonyUrl")
    if url and not h.get("kozlonyDocUrl"):
        year = str(h.get("promulgationDate") or "")[:4]
        if year.isdigit() and int(year) < _KOZLONY_ONLINE_FROM:
            return None
    return url


# A bill's original is its adatlap (`bill_page_url`, which the API also rebuilds
# per request). Where upstream has none, the text PDF is the most specific
# resolvable original (LEGAL-1), and this generic search page is the fallback
# when a bill has no text either.
#
# A source that carries its own document page instead says so in `sourceUrl` —
# the 1994-98 archive (parlamonitor.bills.legacy) does, because the modern portal
# has no adatlap for that cycle at all, so `bill_page_url` would send a reader to
# a page that cannot show the document.
_BILL_PORTAL_FALLBACK = "https://www.parlament.hu/web/guest/iromanyok-lekerdezese"


# ---------------------------------------------------------------------------
# Session record
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Committee minutes (BIZ-15) and recordings (BIZ-16)
# ---------------------------------------------------------------------------

def _ensure_committee_minutes_tables(conn: sqlite3.Connection) -> None:
    """Create the BIZ-15/BIZ-16 tables on a pre-existing DB, so the minutes and
    the recordings land on an already-built deployment through the incremental
    update alone. Mirrors schema.sql — a no-op on a freshly built DB."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS committee_minutes (
            meeting_id TEXT PRIMARY KEY REFERENCES committee_meeting(id),
            committee_id TEXT REFERENCES committee(id),
            period_number INTEGER REFERENCES electoral_period(number),
            url TEXT, registry_number TEXT, meeting_label TEXT, term_label TEXT,
            committee_label TEXT, venue TEXT, held_on TEXT, weekday TEXT,
            opened_at TEXT, closed_at TEXT, closed_session INTEGER,
            speeches INTEGER, speakers INTEGER, chars INTEGER, error TEXT);
        CREATE INDEX IF NOT EXISTS idx_committee_minutes_committee
            ON committee_minutes(committee_id);
        CREATE INDEX IF NOT EXISTS idx_committee_minutes_period
            ON committee_minutes(period_number);
        CREATE TABLE IF NOT EXISTS committee_minutes_item (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            meeting_id TEXT NOT NULL REFERENCES committee_minutes(meeting_id),
            ord INTEGER, ordinal INTEGER, title TEXT, bill_number TEXT,
            bill_id TEXT, notes TEXT);
        CREATE INDEX IF NOT EXISTS idx_committee_minutes_item_meeting
            ON committee_minutes_item(meeting_id);
        CREATE TABLE IF NOT EXISTS committee_minutes_person (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            meeting_id TEXT NOT NULL REFERENCES committee_minutes(meeting_id),
            role TEXT, person_id TEXT REFERENCES person(person_id), name TEXT,
            faction_name TEXT, title TEXT, org TEXT,
            proxy_person_id TEXT REFERENCES person(person_id), proxy_name TEXT,
            ord INTEGER);
        CREATE INDEX IF NOT EXISTS idx_committee_minutes_person_meeting
            ON committee_minutes_person(meeting_id);
        CREATE INDEX IF NOT EXISTS idx_committee_minutes_person_person
            ON committee_minutes_person(person_id);
        CREATE TABLE IF NOT EXISTS committee_minutes_section (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            meeting_id TEXT NOT NULL REFERENCES committee_minutes(meeting_id),
            ord INTEGER, title TEXT, level INTEGER, page INTEGER,
            preamble TEXT, speeches INTEGER);
        CREATE INDEX IF NOT EXISTS idx_committee_minutes_section_meeting
            ON committee_minutes_section(meeting_id);
        CREATE TABLE IF NOT EXISTS committee_speech (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            meeting_id TEXT NOT NULL REFERENCES committee_minutes(meeting_id),
            committee_id TEXT REFERENCES committee(id),
            period_number INTEGER REFERENCES electoral_period(number),
            ord INTEGER, section_ord INTEGER,
            person_id TEXT REFERENCES person(person_id), name TEXT,
            faction_name TEXT, role TEXT, org TEXT, chair INTEGER,
            continued INTEGER, text TEXT);
        CREATE INDEX IF NOT EXISTS idx_committee_speech_meeting
            ON committee_speech(meeting_id);
        CREATE INDEX IF NOT EXISTS idx_committee_speech_person
            ON committee_speech(person_id);
        CREATE INDEX IF NOT EXISTS idx_committee_speech_committee
            ON committee_speech(committee_id);
        CREATE TABLE IF NOT EXISTS committee_video (
            video_id TEXT PRIMARY KEY,
            committee_id TEXT REFERENCES committee(id),
            meeting_id TEXT REFERENCES committee_meeting(id),
            period_number INTEGER REFERENCES electoral_period(number),
            kind TEXT, title TEXT, committee_label TEXT, url TEXT,
            thumbnail TEXT, held_on TEXT, published_at TEXT, duration_s INTEGER,
            views INTEGER, continued INTEGER, description TEXT);
        CREATE INDEX IF NOT EXISTS idx_committee_video_committee
            ON committee_video(committee_id);
        CREATE INDEX IF NOT EXISTS idx_committee_video_meeting
            ON committee_video(meeting_id);
        CREATE INDEX IF NOT EXISTS idx_committee_video_date
            ON committee_video(held_on);
    """)
    _ensure_committee_speech_fts(conn)


def _ensure_committee_speech_fts(conn: sqlite3.Connection) -> None:
    """The committee full-text index (SEA-14) and the triggers that keep it in
    step with ``committee_speech``. Mirrors schema.sql.

    A DB whose minutes were loaded before the index existed gets it the next
    time any minutes file is loaded, and that first pass **backfills** it from
    the rows already there: the triggers only see writes made after they exist,
    and an update reloads one cycle's minutes, not all of them, so without the
    rebuild every other cycle would stay unsearchable until it happened to be
    re-scraped. One pass over the content table, once."""
    fresh = not _table_exists(conn, "committee_speech_fts")
    conn.executescript("""
        CREATE VIRTUAL TABLE IF NOT EXISTS committee_speech_fts USING fts5(
            text, content = 'committee_speech', content_rowid = 'id',
            tokenize = "unicode61 remove_diacritics 2");
        CREATE TRIGGER IF NOT EXISTS committee_speech_ai
            AFTER INSERT ON committee_speech BEGIN
            INSERT INTO committee_speech_fts(rowid, text)
                VALUES (new.id, new.text);
        END;
        CREATE TRIGGER IF NOT EXISTS committee_speech_ad
            AFTER DELETE ON committee_speech BEGIN
            INSERT INTO committee_speech_fts(committee_speech_fts, rowid, text)
                VALUES('delete', old.id, old.text);
        END;
        CREATE TRIGGER IF NOT EXISTS committee_speech_au
            AFTER UPDATE ON committee_speech BEGIN
            INSERT INTO committee_speech_fts(committee_speech_fts, rowid, text)
                VALUES('delete', old.id, old.text);
            INSERT INTO committee_speech_fts(rowid, text)
                VALUES (new.id, new.text);
        END;
    """)
    if fresh and conn.execute(
            "SELECT 1 FROM committee_speech LIMIT 1").fetchone():
        logger.info("Building the committee full-text index over the "
                    "minutes already loaded")
        conn.execute("INSERT INTO committee_speech_fts(committee_speech_fts) "
                     "VALUES('rebuild')")


def _minutes_person_index(conn: sqlite3.Connection):
    """The person index committee names are resolved through, plus the set of
    people who sat in each cycle.

    The same index the interjections pass uses (INT-3): folded on accents and
    case, honorific dropped, and refusing to guess when a name matches more than
    one member of the same House. Committee minutes need exactly that — they
    print "DR. SASI-NAGY EDIT" where the register has "Sasi-Nagy Edit" — and
    reusing it means a name linked in a transcript and the same name linked in a
    jegyzőkönyv reach the same profile.
    """
    index = interjections.build_name_index(
        (r["person_id"], (r["label"], r["label_full"]))
        for r in conn.execute(
            "SELECT person_id, label, label_full FROM person").fetchall())
    return index, _seated_by_period(conn)


def load_committee_minutes(conn: sqlite3.Connection, registry: dict) -> int:
    """Load one cycle's parsed committee jegyzőkönyvek (§6F / BIZ-15).

    Re-ingesting a cycle replaces its minutes and everything hanging off them
    (idempotent, ING-4). Runs after `load_committees` — every row is keyed by a
    meeting that stage loaded — and after representatives and bills, so a
    speaker resolves to a `person` and an agenda point to a held `bill` (EXT-2).

    A meeting the committee registry does not hold is **skipped, not stubbed**:
    the minutes file is built from that registry, so the only way to see one is
    to reload the cycle's committees with a narrower date range than the minutes
    were fetched for, and inventing a meeting row to hang it off would put a
    sitting on the site that its own committee does not list.
    """
    _ensure_committee_tables(conn)
    _ensure_committee_minutes_tables(conn)
    meta = registry.get("meta", {})
    period = meta.get("cycle")
    records = registry.get("data") or []

    held_meetings = {
        r[0]: r[1] for r in conn.execute(
            "SELECT id, committee_id FROM committee_meeting "
            "WHERE period_number IS ?", (period,))}
    # Replace this cycle's minutes, children before the parent for the FKs.
    scope = ("SELECT meeting_id FROM committee_minutes WHERE period_number IS ?")
    for tbl in ("committee_minutes_item", "committee_minutes_person",
                "committee_minutes_section", "committee_speech"):
        conn.execute(f"DELETE FROM {tbl} WHERE meeting_id IN ({scope})", (period,))
    conn.execute("DELETE FROM committee_minutes WHERE period_number IS ?", (period,))

    index, seated = _minutes_person_index(conn)
    in_house = seated.get(period)
    bills = {r[0]: r[1] for r in conn.execute(
        "SELECT bill_number, id FROM bill WHERE period_number IS ?", (period,))
        if r[0]}

    def _person(name: str | None) -> str | None:
        if not name:
            return None
        return interjections.resolve_name(name, index, in_house)

    loaded = skipped = speeches = attributed = 0
    for rec in records:
        mid = str(rec.get("meetingId") or "")
        if mid not in held_meetings:
            skipped += 1
            continue
        cover = rec.get("cover") or {}
        stats = rec.get("stats") or {}
        conn.execute("""
            INSERT INTO committee_minutes(meeting_id, committee_id, period_number,
                url, registry_number, meeting_label, term_label, committee_label,
                venue, held_on, weekday, opened_at, closed_at, closed_session,
                speeches, speakers, chars, error)
            VALUES (:mid, :cid, :period, :url, :reg, :label, :term, :clabel,
                    :venue, :held, :weekday, :opened, :closed, :closed_session,
                    :speeches, :speakers, :chars, :error)
        """, {
            "mid": mid, "cid": held_meetings[mid], "period": period,
            "url": rec.get("minutesUrl"),
            "reg": cover.get("registryNumber"),
            "label": cover.get("meetingLabel"), "term": cover.get("termLabel"),
            "clabel": cover.get("committeeLabel"), "venue": cover.get("venue"),
            "held": cover.get("date"), "weekday": cover.get("weekday"),
            "opened": cover.get("openedAt") or cover.get("startsAt"),
            "closed": cover.get("closedAt"),
            "closed_session": 1 if cover.get("closed") else 0,
            "speeches": stats.get("speeches"), "speakers": stats.get("speakers"),
            "chars": stats.get("chars"), "error": rec.get("error"),
        })
        loaded += 1

        for i, item in enumerate(rec.get("agenda") or []):
            number = item.get("billNumber")
            conn.execute("""
                INSERT INTO committee_minutes_item(meeting_id, ord, ordinal,
                    title, bill_number, bill_id, notes)
                VALUES (?,?,?,?,?,?,?)
            """, (mid, i, item.get("ordinal"), item.get("title"), number,
                  bills.get(number), _json_or_none(item.get("notes") or None)))

        for i, sec in enumerate(rec.get("sections") or []):
            conn.execute("""
                INSERT INTO committee_minutes_section(meeting_id, ord, title,
                    level, page, preamble, speeches)
                VALUES (?,?,?,?,?,?,?)
            """, (mid, i, sec.get("title"), sec.get("level"), sec.get("page"),
                  sec.get("preamble"), sec.get("speechCount")))

        _load_minutes_people(conn, mid, rec.get("participants") or {}, _person)

        rows = []
        for sp in rec.get("speeches") or []:
            pid = _person(sp.get("name"))
            speeches += 1
            attributed += 1 if pid else 0
            rows.append((mid, held_meetings[mid], period, sp.get("ord"),
                         sp.get("section"), pid, sp.get("name"),
                         sp.get("faction"), sp.get("role"), sp.get("org"),
                         1 if sp.get("chair") else 0,
                         1 if sp.get("continued") else 0, sp.get("text")))
        if rows:
            conn.executemany("""
                INSERT INTO committee_speech(meeting_id, committee_id,
                    period_number, ord, section_ord, person_id, name,
                    faction_name, role, org, chair, continued, text)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)

    conn.commit()
    logger.info("Loaded %d committee minutes (cycle %s): %d speeches, %d "
                "attributed to a person (%.1f%%)%s", loaded, period, speeches,
                attributed, 100.0 * attributed / speeches if speeches else 0.0,
                f", {skipped} skipped (meeting not in the registry)"
                if skipped else "")
    return loaded


def _clear_committee_dependents(conn: sqlite3.Connection, period) -> None:
    """Drop the minutes and recordings that hang off one cycle's committees.

    Called by ``load_committees`` before it replaces the cycle, because
    ``committee_minutes`` and ``committee_video`` hold real foreign keys into
    ``committee_meeting`` and ``committee``. A no-op on a DB built before those
    tables existed, which is why each is tested for rather than assumed (EXT-6).

    Scoped to the cycle, not the whole table: the recordings registry is
    cycle-less and reloading one cycle's committees must not throw away another
    cycle's matched videos. A video that matched nothing has no committee and no
    meeting, so it is untouched here and only ever replaced by its own loader.
    """
    if not _table_exists(conn, "committee_minutes"):
        return
    mine = ("SELECT meeting_id FROM committee_minutes WHERE period_number IS ?")
    for tbl in ("committee_minutes_item", "committee_minutes_person",
                "committee_minutes_section", "committee_speech"):
        conn.execute(f"DELETE FROM {tbl} WHERE meeting_id IN ({mine})", (period,))
    conn.execute("DELETE FROM committee_minutes WHERE period_number IS ?",
                 (period,))
    if _table_exists(conn, "committee_video"):
        conn.execute(
            "DELETE FROM committee_video WHERE period_number IS ? "
            "OR meeting_id IN (SELECT id FROM committee_meeting "
            "                   WHERE period_number IS ?) "
            "OR committee_id IN (SELECT id FROM committee "
            "                     WHERE period_number IS ?)",
            (period, period, period))


def _load_minutes_people(conn: sqlite3.Connection, meeting_id: str,
                         participants: dict, resolve) -> None:
    """One sitting's attendance rows, in the categories the document uses.

    A proxy is stored as **one row for the absent member** carrying who held
    their vote, rather than two rows or a row on the holder: the fact is that a
    named member was away and a named member voted for them, and splitting it
    across two rows loses which way round it went.
    """
    rows = []
    for i, p in enumerate(participants.get("chairs") or []):
        rows.append(("chair", resolve(p.get("name")), p.get("name"),
                     p.get("faction"), p.get("role"), None, None, None, i))
    chairs = {(p.get("name") or "").casefold()
              for p in participants.get("chairs") or []}
    for i, p in enumerate(participants.get("present") or []):
        # The chair is already in as `chair`; the parser puts them in `present`
        # too so the roster is complete, and both rows would double-count them.
        if (p.get("name") or "").casefold() in chairs:
            continue
        rows.append(("present", resolve(p.get("name")), p.get("name"),
                     p.get("faction"), p.get("role"), None, None, None, i))
    for i, p in enumerate(participants.get("proxies") or []):
        away = p.get("absent") or {}
        held_by = p.get("heldBy") or {}
        rows.append(("proxy", resolve(away.get("name")), away.get("name"),
                     away.get("faction"), None, None,
                     resolve(held_by.get("name")), held_by.get("name"), i))
    for i, p in enumerate(participants.get("staff") or []):
        rows.append(("staff", None, p.get("name"), p.get("faction"),
                     p.get("title"), p.get("org"), None, None, i))
    for i, p in enumerate(participants.get("guests") or []):
        # A guest is resolved too, and carries a faction where the document gave
        # one: an MP invited to a committee they do not sit on is listed here,
        # not in the roster, and where we hold them the page links them exactly
        # as it links a member.
        rows.append(("guest", resolve(p.get("name")), p.get("name"),
                     p.get("faction"), p.get("title"), p.get("org"), None,
                     None, i))
    if rows:
        conn.executemany("""
            INSERT INTO committee_minutes_person(meeting_id, role, person_id,
                name, faction_name, title, org, proxy_person_id, proxy_name, ord)
            VALUES (?,?,?,?,?,?,?,?,?,?)
        """, [(meeting_id, *r) for r in rows])


# The video title is the whole of the join to a committee (BIZ-16), so the
# normalisation it is matched by has to be forgiving of everything that differs
# between how the House titles a stream and how the registry names a body — and
# of nothing else. Three things differ, and all three are cosmetic:
#
#   the leading article   "A Művelődési Bizottság" vs "Művelődési Bizottság"
#                         (and the registry itself keeps one on an eseti
#                         bizottság: "a Médiatanács elnökét … eseti bizottság")
#   case                  "Vállalkozásfejlesztési bizottság" in cycle 40,
#                         "…Bizottság" in cycle 42 — upstream changed its own
#   accents               folded for the same reason transcript names are: it
#                         costs nothing here, because no two committees differ
#                         only by an accent
#
# What is NOT dropped is any part of the name itself: "Ellenőrző Albizottság"
# appears under five different parents in one cycle, and a rule that trimmed to
# a head word would match a video to whichever of them sorted first.
_VIDEO_ARTICLE_RE = re.compile(r"^(?:a|az)\s+")


def _fold_committee(name: str | None) -> str:
    """The key a committee name and a video's title are matched on."""
    flat = re.sub(r"\s+", " ", name or "").strip()
    decomposed = unicodedata.normalize("NFKD", flat)
    folded = "".join(c for c in decomposed
                     if not unicodedata.combining(c)).casefold()
    return _VIDEO_ARTICLE_RE.sub("", folded).strip()


def _ensure_committee_report_tables(conn: sqlite3.Connection) -> None:
    """Create the report tables (BIZ-36) on a DB built before them, from
    schema.sql's own block, so the two cannot drift."""
    if _table_exists(conn, "committee_report_point_sponsor"):
        if "page" not in {r[1] for r in conn.execute(
                "PRAGMA table_info(committee_report_point)")}:
            conn.execute("ALTER TABLE committee_report_point ADD COLUMN page INTEGER")
        return
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    block = schema[schema.index("CREATE TABLE committee_report ("):
                   schema.index("-- --- End of reports on bills")]
    conn.executescript(block.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ")
                       .replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS "))


def load_committee_reports(conn: sqlite3.Connection, registry: dict) -> int:
    """Load one cycle's committee reports on bills
    (``processed/committee-reports-<cycle>.json``, BIZ-36), replacing that
    cycle's rows. Bills, committees and sittings are referenced by id or by date
    only, so neither their reload nor this one disturbs the other."""
    _ensure_committee_report_tables(conn)
    period = (registry.get("meta") or {}).get("cycle")
    for tbl in ("committee_report_point_sponsor", "committee_report_point_ref",
                "committee_report_point", "committee_report_day", "committee_report"):
        conn.execute(f"DELETE FROM {tbl} WHERE period_number IS ?", (period,))
    known_people = {r[0] for r in conn.execute("SELECT person_id FROM person")}

    def _flag(value):
        return None if value is None else int(bool(value))

    n = points = 0
    for rec in registry.get("data") or []:
        rid = rec.get("reportId")
        if not rid or not rec.get("billId"):
            continue
        n += 1
        filed = rec.get("filedBy") or {}
        conn.execute(
            """INSERT OR REPLACE INTO committee_report(id, bill_id, period_number,
                   bill_number, number, number_sort, kind, committee_id,
                   committee_name, submitted_date, url, role, role_ref, filed_by,
                   filed_by_role, closed_on, own_proposal, proposal_note, own_motion,
                   overreaching, no_amendments, no_position, opinion, minority,
                   minority_page, scan, unread, error)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (rid, rec["billId"], period, rec.get("billNumber"), rec.get("number"),
             rec.get("numberSort"), rec.get("kind"), rec.get("committeeId"),
             rec.get("committeeName"), rec.get("submittedDate"), rec.get("url"),
             rec.get("role"), rec.get("roleRef"), filed.get("name"), filed.get("role"),
             rec.get("closedOn"), _flag(rec.get("ownProposal")), rec.get("proposalNote"),
             _flag(rec.get("ownMotion")), _flag(rec.get("overreaching")),
             _flag(rec.get("noAmendments")), _flag(rec.get("noPosition")),
             rec.get("opinion"), _flag(rec.get("minority")), rec.get("minorityPage"),
             1 if rec.get("scan") else 0, rec.get("unread") or 0, rec.get("error")))
        conn.executemany(
            "INSERT OR IGNORE INTO committee_report_day(report_id, period_number, "
            "committee_id, day) VALUES (?,?,?,?)",
            [(rid, period, rec.get("committeeId"), d) for d in rec.get("sittingDates") or []])
        for i, p in enumerate(rec.get("points") or []):
            points += 1
            pos = p.get("positions") or {}
            said = {who: v["text"] for who, v in pos.items() if v.get("text")}
            cur = conn.execute(
                """INSERT INTO committee_report_point(report_id, period_number, ord,
                       point, target, kind, committee_position, presenter_position,
                       government_position, other_json, segments_json, notes_json,
                       related_json, page) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (rid, period, i, p.get("n"), p.get("target"), p.get("kind"),
                 (pos.get("committee") or {}).get("code"),
                 (pos.get("presenter") or {}).get("code"),
                 (pos.get("government") or {}).get("code"),
                 _json_or_none(said), _json_or_none(p.get("segments")),
                 _json_or_none(p.get("notes")), _json_or_none(p.get("related")),
                 p.get("page")))
            pid = cur.lastrowid
            conn.executemany(
                "INSERT INTO committee_report_point_ref(point_id, period_number, ord, "
                "motion_number, motion_point) VALUES (?,?,?,?,?)",
                [(pid, period, j, num, pt) for j, (num, pt) in enumerate(p.get("refs") or [])])
            conn.executemany(
                "INSERT INTO committee_report_point_sponsor(point_id, period_number, ord, "
                "name, person_id, committee_id, is_committee, faction) "
                "VALUES (?,?,?,?,?,?,?,?)",
                [(pid, period, j, s.get("name"),
                  s.get("personID") if s.get("personID") in known_people else None,
                  s.get("committeeId"), 1 if s.get("committee") else 0, s.get("faction"))
                 for j, s in enumerate(p.get("submitters") or [])])
    conn.commit()
    logger.info("Loaded %d committee reports on bills, %d amendment points (cycle %s)",
                n, points, period)
    return n


def load_committee_videos(conn: sqlite3.Connection, registry: dict) -> int:
    """Load the committee recordings registry (§6F / BIZ-16).

    Cycle-less and replaced whole: the channel is one stream of videos and the
    scraper already merges each pass into the last, so the file is the answer
    rather than an increment on it.

    **Matching is by name and date, because there is nothing else.** No id is
    shared with the committee registry and nothing in a video's metadata names
    the meeting, so a video is matched to the body whose name its title carries
    *and whose cycle covers the date in that title*, then to that body's meeting
    on the day. Both steps can fail independently and neither failure drops the
    row:

    * a video naming a body we do not hold keeps its row unlinked — the House
      streams an eseti bizottság before the registry publishes it;
    * a video matching a body but no meeting keeps `meeting_id` NULL — the
      recording is up the same day and the meeting listing follows weeks later,
      so on the day of a sitting this is the *normal* state, not an error.

    The meeting is matched over a **± one day** window rather than on the date
    alone. `committee_meeting.held_at` is UTC and the title's date is the
    Budapest date the sitting was held on, so a late-evening sitting is stored
    under the next UTC day; an exact match is always preferred where there is
    one.
    """
    _ensure_committee_tables(conn)
    _ensure_committee_minutes_tables(conn)
    videos = registry.get("data") or []
    conn.execute("DELETE FROM committee_video")

    # Every body, folded, with the window its cycle ran over. A committee's name
    # repeats across cycles ("Mentelmi Bizottság" exists in all four), so the
    # name alone is ambiguous and the date is what picks the right one.
    bodies: dict[str, list[tuple]] = {}
    for r in conn.execute("""
            SELECT c.id, c.name, c.period_number, c.date_start, c.date_end,
                   p.date_start AS p_start, p.date_end AS p_end
            FROM committee c
            LEFT JOIN electoral_period p ON p.number = c.period_number"""):
        bodies.setdefault(_fold_committee(r["name"]), []).append(
            (r["id"], r["period_number"],
             r["date_start"] or r["p_start"], r["date_end"] or r["p_end"]))

    matched = linked = 0
    rows = []
    for v in videos:
        committee_id = period = meeting_id = None
        if v.get("kind") == "committee" and v.get("date"):
            committee_id, period = _match_committee(
                bodies, v.get("committeeLabel"), v["date"])
            if committee_id:
                matched += 1
                meeting_id = _match_meeting(conn, committee_id, v["date"],
                                            v.get("time"))
                if meeting_id:
                    linked += 1
        rows.append((v.get("videoId"), committee_id, meeting_id, period,
                     v.get("kind"), v.get("title"), v.get("committeeLabel"),
                     v.get("url"), v.get("thumbnail"), v.get("date"),
                     v.get("publishedAt"), v.get("durationS"), v.get("views"),
                     1 if v.get("continued") else 0, v.get("description")))
    if rows:
        conn.executemany("""
            INSERT INTO committee_video(video_id, committee_id, meeting_id,
                period_number, kind, title, committee_label, url, thumbnail,
                held_on, published_at, duration_s, views, continued, description)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
    conn.commit()
    committee_videos = sum(1 for v in videos if v.get("kind") == "committee")
    logger.info("Loaded %d videos: %d committee recordings, %d matched to a "
                "body, %d to a meeting", len(rows), committee_videos, matched,
                linked)
    return len(rows)


def _match_committee(bodies: dict, label: str | None,
                     date: str) -> tuple[str | None, int | None]:
    """The body a video's title names, in the cycle the date falls in."""
    candidates = bodies.get(_fold_committee(label))
    if not candidates:
        return None, None
    if len(candidates) == 1:
        return candidates[0][0], candidates[0][1]
    for cid, period, start, end in candidates:
        if (start or "") <= date and (not end or date <= end):
            return cid, period
    # A name held by several bodies and a date outside all of their windows:
    # never guess which one (the same rule `resolve_name` follows for people).
    return None, None


def _match_meeting(conn: sqlite3.Connection, committee_id: str,
                   date: str, time: str | None = None) -> str | None:
    """That committee's meeting on the day the video's title gives, if it has
    one. Exact date first, then the day either side — see the UTC note on
    :func:`load_committee_videos`.

    A title that also gives the start time ("2026. december 17. 14:00 - …")
    goes to the sitting nearest that time, because a body that sits twice in a
    day streams twice, and by date alone both videos land on the morning
    sitting and the afternoon one shows none."""
    rows = conn.execute("""
        SELECT id, held_at, date(held_at) AS d FROM committee_meeting
        WHERE committee_id = ? AND date(held_at)
              BETWEEN date(?, '-1 day') AND date(?, '+1 day')
        ORDER BY held_at""", (committee_id, date, date)).fetchall()
    if not rows:
        return None
    if time:
        start = _budapest_instant(date, time)
        timed = [(abs((_utc(r["held_at"]) - start).total_seconds()), r["id"])
                 for r in rows if _utc(r["held_at"])]
        if timed:
            return min(timed)[1]
    return next((r["id"] for r in rows if r["d"] == date), rows[0]["id"])


def _budapest_instant(date: str, time: str) -> datetime:
    """A Budapest wall-clock date and time as an aware UTC instant."""
    try:
        tz = ZoneInfo("Europe/Budapest")
    except Exception:                     # no tzdata on this platform
        tz = timezone(timedelta(hours=1))
    local = datetime.fromisoformat("%sT%s" % (date, time)).replace(tzinfo=tz)
    return local.astimezone(timezone.utc)


def _utc(stamp: str | None) -> datetime | None:
    """A stored ``…Z`` timestamp as an aware datetime (None if unreadable)."""
    try:
        t = datetime.fromisoformat((stamp or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _ensure_committee_timing_tables(conn: sqlite3.Connection) -> None:
    """Create the BIZ-30 sentence-timing tables on a pre-existing DB, so the
    karaoke lands on an already-built deployment through the incremental update
    alone.

    Deliberately **no foreign key** into the minutes: a cycle's minutes are
    replaced wholesale on every reload (``load_committee_minutes``), and timing
    that cascaded away with them would vanish until the timing file happened to
    be rewritten. The rows are instead checked against the speech text when they
    are *served* (each carries the text it was cut at), which is also what makes
    a re-parsed jegyzőkönyv safe: a speech whose text moved simply stops being
    timed, instead of being highlighted at stale offsets."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS committee_timing (
            meeting_id TEXT PRIMARY KEY,
            method TEXT, model TEXT, coverage REAL,
            sentences INTEGER, timed INTEGER, aligned_at TEXT,
            videos TEXT);
        CREATE TABLE IF NOT EXISTS committee_sentence (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            meeting_id TEXT NOT NULL,
            speech_ord INTEGER, ord INTEGER, para INTEGER,
            char_start INTEGER, char_end INTEGER, text TEXT,
            video_id TEXT, time_start REAL, time_end REAL);
        CREATE INDEX IF NOT EXISTS idx_committee_sentence_meeting
            ON committee_sentence(meeting_id, speech_ord, ord);
    """)


def load_committee_timing(conn: sqlite3.Connection, registry: dict) -> int:
    """Load the committee sentence timings (§6F / BIZ-30).

    Cycle-less and replaced whole, like the recordings it is made from: the
    scraper rewrites the file from every sitting it can time, so the file is the
    answer. Runs after the minutes and the videos only by convention — nothing
    here resolves against them (see :func:`_ensure_committee_timing_tables`).
    """
    _ensure_committee_timing_tables(conn)
    conn.execute("DELETE FROM committee_sentence")
    conn.execute("DELETE FROM committee_timing")
    sittings = sentences = timed = 0
    for rec in registry.get("data") or []:
        mid = rec.get("meetingId")
        if not mid:
            continue
        conn.execute("""
            INSERT OR REPLACE INTO committee_timing(meeting_id, method, model,
                coverage, sentences, timed, aligned_at, videos)
            VALUES (?,?,?,?,?,?,?,?)
        """, (mid, rec.get("method"), rec.get("model"), rec.get("coverage"),
              rec.get("sentences"), rec.get("timed"), rec.get("alignedAt"),
              _json_or_none(rec.get("videos") or None)))
        rows = []
        for sp in rec.get("speeches") or []:
            for i, s in enumerate(sp.get("sentences") or []):
                chars = s.get("chars") or [None, None]
                rows.append((mid, sp.get("ord"), i, s.get("para"), chars[0],
                             chars[1], s.get("text"), s.get("videoId"),
                             s.get("timeStart"), s.get("timeEnd")))
                timed += 1 if s.get("timeStart") is not None else 0
        if rows:
            conn.executemany("""
                INSERT INTO committee_sentence(meeting_id, speech_ord, ord, para,
                    char_start, char_end, text, video_id, time_start, time_end)
                VALUES (?,?,?,?,?,?,?,?,?,?)""", rows)
        sittings += 1
        sentences += len(rows)
    conn.commit()
    logger.info("Loaded committee timing: %d sittings, %d of %d sentences timed",
                sittings, timed, sentences)
    return sittings


def _ensure_session_day_id(conn: sqlite3.Connection) -> None:
    """Add ``session.day_id`` to a pre-existing DB (see `_ensure_session_status`)."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(session)")]
    if cols and "day_id" not in cols:
        conn.execute("ALTER TABLE session ADD COLUMN day_id TEXT")


# Where the scraper keeps each day's raw bundle (`parlamonitor.paths`). Its
# `day_uuid` is parlament.hu's id for the day; processed records written before
# the transform carried it as `meta.dayId` have it only here.
_RAW_DAY_FILE = "original/plenary/raw-{session}-day.json"
_RAW_DAY_ID_RE = re.compile(r'"day_uuid"\s*:\s*"?([0-9A-Za-z-]+)"?')


def _raw_day_id(data_dir: Path, session_id) -> str | None:
    path = Path(data_dir) / _RAW_DAY_FILE.format(session=session_id)
    try:
        with path.open(encoding="utf-8") as f:
            head = f.read(4096)     # the key sits at the top; a bundle is ~1 MB
    except OSError:
        return None
    m = _RAW_DAY_ID_RE.search(head)
    if m:
        return m.group(1)
    try:
        return (json.loads(path.read_text(encoding="utf-8")) or {}).get("day_uuid")
    except (OSError, ValueError):
        return None


def backfill_session_day_ids(conn: sqlite3.Connection, data_dir) -> int:
    """Fill ``session.day_id`` from the raw bundles wherever the processed record
    did not carry it. Only touches NULL rows, so after the first pass it costs one
    file read per newly loaded day. Returns how many it filled."""
    _ensure_session_day_id(conn)
    filled = 0
    for (sid,) in conn.execute(
            "SELECT id FROM session WHERE day_id IS NULL").fetchall():
        day_id = _raw_day_id(data_dir, sid)
        if day_id:
            conn.execute("UPDATE session SET day_id = ? WHERE id = ?", (day_id, sid))
            filled += 1
    if filled:
        logger.info("Linked %d sitting day(s) to their parlament.hu day id", filled)
    return filled


def _ensure_session_status(conn: sqlite3.Connection) -> None:
    """Add ``session.status`` to a pre-existing DB, so the upcoming/scheduled-day
    feature also lands via the incremental ``--update`` path (which snapshots the
    live DB rather than re-running the schema), not only a full rebuild. A no-op on
    a freshly-built DB whose schema already has the column."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(session)")]
    if cols and "status" not in cols:
        conn.execute("ALTER TABLE session ADD COLUMN status TEXT DEFAULT 'published'")


def _ensure_speaker_office(conn: sqlite3.Connection) -> None:
    """Add ``speech.speaker_office`` to a pre-existing DB, so the speaker-office
    feature lands via the incremental ``--update`` path too (which snapshots the
    live DB rather than re-running the schema). Without this, the first
    ``_load_speech`` INSERT after a code deploy would fail on the missing column
    on a DB built by the old schema. A no-op on a freshly-built DB. NB this only
    adds the column; existing speeches are back-filled by ``migrate_speaker_office``
    (a re-scrape/re-transform repopulates it from the raw ``role`` on its own)."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(speech)")]
    if cols and "speaker_office" not in cols:
        conn.execute("ALTER TABLE speech ADD COLUMN speaker_office TEXT")


def load_session(conn: sqlite3.Connection, record: dict) -> str:
    """Load one sitting-day session record atomically (ING-3). Re-ingesting a
    session replaces all of its derived rows (ING-4)."""
    meta = record.get("meta", {})
    sid = meta.get("session")
    period = meta.get("electoralPeriod")
    try:
        _ensure_session_status(conn)
        _ensure_session_day_id(conn)
        _ensure_speaker_office(conn)
        # delete-then-insert keyed on session id => idempotent replace (ING-4).
        _delete_session(conn, sid)

        if period is not None:
            conn.execute(
                "INSERT INTO electoral_period(number) VALUES (?) "
                "ON CONFLICT(number) DO NOTHING", (period,))

        conn.execute(
            """INSERT INTO session(id, period_number, sitting, date, date_start,
                   date_end, status, source, source_page, day_id, scraped_at,
                   timing_method, video_uri, video_playseq, video_duration,
                   video_license, video_creator)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (sid, period, meta.get("sitting"), meta.get("date"),
             meta.get("dateStart"), meta.get("dateEnd"),
             meta.get("status") or "published", meta.get("source"),
             meta.get("sourcePage") or _first_source_page(record),
             meta.get("dayId"), meta.get("sourceScrapedAt"),
             meta.get("timingMethod"), meta.get("dayVideoURI"),
             meta.get("dayVideoPlayseq"),
             _day_duration(record), _day_license(record), _day_creator(record)))

        agenda_cache: dict[tuple, int] = {}
        for sp in record.get("data", []):
            _load_speech(conn, sid, period, sp, agenda_cache)

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    logger.info("Loaded session %s (%d speeches)", sid, len(record.get("data", [])))
    return sid


def _delete_session(conn: sqlite3.Connection, sid: str) -> None:
    # Derived §6C links point at the speeches about to go; drop them first so the
    # delete isn't blocked by a foreign key. rebuild_portfolios re-derives them
    # wholesale after the load, so nothing is lost.
    _drop_portfolio_links(
        conn, "portfolio_speech",
        "speech_uid IN (SELECT uid FROM speech WHERE session_id = ?)", (sid,))
    conn.execute(
        "DELETE FROM entity WHERE sentence_id IN (SELECT se.id FROM sentence se "
        "JOIN speech sp ON sp.uid = se.speech_id WHERE sp.session_id = ?)", (sid,))
    # §6E rows point at this sitting's speeches and sentences; they are re-derived
    # from the reloaded text by rebuild_interjections. Guarded because a DB built
    # before the module existed has no such table (EXT-6).
    if _table_exists(conn, "interjection"):
        conn.execute("DELETE FROM interjection WHERE session_id = ?", (sid,))
    # The other per-sitting derived tables (metrics, CAP topics, §6D mentions)
    # hold foreign keys into these speeches/sentences too. Their passes clear and
    # re-derive the reloaded sittings only AFTER the load, so a sitting that
    # already carries rows would otherwise block its own reload — and a removed
    # sitting gets no pass at all. Same EXT-6 guard as above.
    for table in ("speech_metrics", "speech_topic", "settlement_mention"):
        if _table_exists(conn, table):
            conn.execute(f"DELETE FROM {table} WHERE session_id = ?", (sid,))
    conn.execute(
        "DELETE FROM sentence WHERE speech_id IN "
        "(SELECT uid FROM speech WHERE session_id = ?)", (sid,))
    conn.execute("DELETE FROM speech WHERE session_id = ?", (sid,))
    conn.execute("DELETE FROM agenda_item WHERE session_id = ?", (sid,))
    # Session-scoped derived rows reference session(id) — clear them too so the
    # session row can be removed (the global person/faction aggregates are
    # rebuilt wholesale by rebuild_aggregates after loading).
    conn.execute("DELETE FROM person_session_stats WHERE session_id = ?", (sid,))
    conn.execute("DELETE FROM session_word_count WHERE session_id = ?", (sid,))
    if _table_exists(conn, "session_word_model"):
        conn.execute("DELETE FROM session_word_model WHERE session_id = ?", (sid,))
    conn.execute("DELETE FROM session WHERE id = ?", (sid,))


def _load_speech(conn, sid, period, sp, agenda_cache) -> None:
    ag = sp.get("agendaItem") or {}
    # Group by ACT IDENTITY (title + official title), NOT by type: one act's
    # speeches can carry different per-speech types, and including type here
    # split a single act into several sections (e.g. each interpelláció, and
    # "Személyes érintettség"). The first speech of the act fixes its type.
    ag_key = (ag.get("title"), ag.get("officialTitle"))
    if ag_key not in agenda_cache:
        cur = conn.execute(
            "INSERT INTO agenda_item(session_id, ord, title, official_title, "
            "type, native_type) VALUES (?,?,?,?,?,?)",
            (sid, len(agenda_cache), ag.get("title"), ag.get("officialTitle"),
             ag.get("type"), ag.get("nativeType")))
        agenda_cache[ag_key] = cur.lastrowid
    agenda_id = agenda_cache[ag_key]

    people = sp.get("people") or []
    speaker = people[0] if people else {}
    pid = speaker.get("personID")
    if pid:
        _ensure_person(conn, pid, speaker.get("label"),
                       speaker.get("firstname"), speaker.get("lastname"))
    fac = speaker.get("faction") or {}
    faction_id = _get_or_create_faction(conn, fac.get("label"), fac.get("id"))

    media = sp.get("media") or {}
    debug = sp.get("debug") or {}
    tcs = sp.get("textContents") or []
    source_uri = tcs[0].get("sourceURI") if tcs else media.get("sourcePage")

    # Gather sentences (the unit of search + seeking) and derive the speech's
    # day-absolute span from them.
    sentences: list[dict] = []
    for tc in tcs:
        for tb in tc.get("textBody", []):
            for s in tb.get("sentences", []):
                if s.get("text"):
                    sentences.append(s)
    has_text = 1 if sentences else 0
    if sentences:
        time_start = min((s.get("timeStart") for s in sentences
                          if s.get("timeStart") is not None), default=None)
        time_end = max((s.get("timeEnd") for s in sentences
                        if s.get("timeEnd") is not None), default=None)
    else:
        time_start = media.get("videoStart")
        time_end = media.get("videoEnd")
    duration = (time_end - time_start) if (time_start is not None
                                           and time_end is not None) else None

    origin_id = sp.get("originID")
    speech_index = sp.get("speechIndex")
    uid = f"{sid}-{speech_index}"
    # Per-speech type (felszólalás típusa); a chairing type marks the speech
    # procedural so it is excluded from statistics but still stored/shown (STAT-1).
    # Where upstream supplies no type — all of cycle 34 — the first sentence's
    # speaker tag stands in for it; see `Settings.is_procedural`.
    speech_type = debug.get("felszolalasTipusa")
    procedural = 1 if settings.is_procedural(
        speech_type, sentences[0]["text"] if sentences else None) else 0
    conn.execute(
        """INSERT INTO speech(uid, origin_id, speech_uuid, session_id, agenda_item_id,
               period_number, speech_index, person_id, speaker_label,
               speaker_status, speaker_office, felszolalas_tipus, procedural, faction_id,
               time_start, time_end, video_start,
               video_end, duration, confidence, align_method, has_text,
               source_uri, source_page)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (uid, origin_id, debug.get("speechUUID"), sid, agenda_id, period,
         speech_index, pid,
         speaker.get("label"), speaker.get("context"), speaker.get("office"),
         speech_type, procedural,
         faction_id,
         time_start, time_end, media.get("videoStart"), media.get("videoEnd"),
         duration, debug.get("confidence"), debug.get("align-method"),
         has_text, source_uri, media.get("sourcePage")))

    for i, s in enumerate(sentences):
        conn.execute(
            "INSERT INTO sentence(speech_id, ord, text, time_start, time_end, paragraph) "
            "VALUES (?,?,?,?,?,?)",
            (uid, i, s["text"], s.get("timeStart"), s.get("timeEnd"),
             s.get("paragraph")))


def wire_nonmp_photos(conn: sqlite3.Connection, photos_dir) -> int:
    """Point non-MP speakers' profiles at their downloaded portrait (REP-2).

    Ministers and nationality advocates (nemzetiségi szószólók) who aren't in the
    MP roster are created as bare stubs (``_ensure_person``) with no photo. The
    scraper's ``speaker-photos`` step drops ``<pid>.jpg`` into the photos dir for
    those that have a portrait upstream (an advocate like Gallai Gergely does; a
    portrait-less minister does not). Here we set ``photo_uri``/``photo_file`` to
    that file wherever it exists on disk. Idempotent and global (not per-session),
    so it wires every downloaded portrait whenever any load runs — only touches
    non-MP rows that don't already have a photo, and never overrides an MP's
    roster portrait."""
    photos = Path(photos_dir)
    if not photos.is_dir():
        return 0
    rows = conn.execute(
        "SELECT person_id FROM person WHERE COALESCE(is_mp, 0) = 0 "
        "AND (photo_uri IS NULL OR photo_uri = '')").fetchall()
    wired = 0
    for r in rows:
        pid = r[0]
        if (photos / f"{pid}.jpg").exists():
            conn.execute(
                "UPDATE person SET photo_uri = ?, photo_file = ? WHERE person_id = ?",
                (f"/media/photos/{pid}.jpg", f"{pid}.jpg", pid))
            wired += 1
    return wired


# ---------------------------------------------------------------------------
# Portfolios (tárcák) — §6C
# ---------------------------------------------------------------------------

# The bill events that name a **responding tárca**. Enumerated rather than
# pattern-matched, for the same reason as STAT-1's procedural types: the list is
# auditable and can never silently swallow an event kind whose `related_label`
# means something else. `azonnali kérdésre adott képviselői viszonválasz` is
# deliberately absent — that one is the *asking MP's* counter-reply, and upstream
# leaves its related label empty on all 4 066 of them.
_PORTFOLIO_ANSWER_EVENTS = (
    "kérdés megválaszolva",                        # answered orally (K and A)
    "kérdés írásban megválaszolva",                # answered in writing (K)
    "interpelláció szóban megválaszolva",          # answered in plenary (I)
    "azonnali kérdésre adott miniszteri viszonválasz",   # the minister's reply (A)
    # 1994-98 only (parlamonitor.bills.legacy): the era answered interpellations in
    # writing too, and named the responding tárca when it did. The API's own
    # vocabulary has no such event, so the name exists for that cycle alone.
    "interpelláció írásban megválaszolva",
)


def _drop_portfolio_links(conn: sqlite3.Connection, table: str, where: str,
                          params: tuple) -> None:
    """Delete the §6C link rows pointing at records a loader is about to replace.

    The portfolio tables are derived, so they are always rebuilt after a load —
    but they hold foreign keys into `bill` and `speech`, and SQLite refuses to
    delete a parent while a stale link still points at it. A DB loaded before this
    module existed has no such table, which is not an error: there is nothing to
    clear."""
    try:
        conn.execute(f"DELETE FROM {table} WHERE {where}", params)
    except sqlite3.OperationalError:
        pass


def _ensure_portfolio_tables(conn: sqlite3.Connection) -> None:
    """Create the §6C tables on a pre-existing DB, so the portfolios land on an
    already-built deployment through the incremental update alone — they are
    derived from rows the other modules already wrote, so there is nothing to
    re-scrape and no reason to force a full rebuild."""
    conn.executescript("""
        -- Where the mapping fingerprint is stamped (_PORTFOLIO_MAP_KEY). Part of
        -- schema.sql since long before this module, so this only ever matters on
        -- a DB old enough to predate it — without which the stamp would raise and
        -- take an otherwise fine update down with it.
        CREATE TABLE IF NOT EXISTS build_meta (
            key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS portfolio (
            slug TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
            ord INTEGER);
        CREATE TABLE IF NOT EXISTS portfolio_alias (
            label TEXT PRIMARY KEY,
            portfolio_slug TEXT NOT NULL REFERENCES portfolio(slug));
        CREATE TABLE IF NOT EXISTS portfolio_bill (
            portfolio_slug TEXT NOT NULL REFERENCES portfolio(slug),
            bill_id TEXT NOT NULL REFERENCES bill(id),
            role TEXT NOT NULL, label TEXT, event_date TEXT, period_number INTEGER,
            PRIMARY KEY (portfolio_slug, bill_id, role)) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS idx_portfolio_bill_bill ON portfolio_bill(bill_id);
        CREATE TABLE IF NOT EXISTS portfolio_speech (
            portfolio_slug TEXT NOT NULL REFERENCES portfolio(slug),
            speech_uid TEXT NOT NULL REFERENCES speech(uid),
            PRIMARY KEY (portfolio_slug, speech_uid)) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS idx_portfolio_speech_speech ON portfolio_speech(speech_uid);
        CREATE TABLE IF NOT EXISTS portfolio_office (
            portfolio_slug TEXT NOT NULL REFERENCES portfolio(slug),
            person_id TEXT NOT NULL REFERENCES person(person_id),
            title TEXT NOT NULL, category TEXT, date_start TEXT, date_end TEXT);
        CREATE INDEX IF NOT EXISTS idx_portfolio_office_slug ON portfolio_office(portfolio_slug);
        CREATE INDEX IF NOT EXISTS idx_portfolio_office_person ON portfolio_office(person_id);
    """)
    # `portfolio_bill.period_number` post-dates the table, so a DB built between
    # the two gets the column added here rather than needing a full rebuild.
    cols = {r[1] for r in conn.execute("PRAGMA table_info(portfolio_bill)")}
    if cols and "period_number" not in cols:
        conn.execute("ALTER TABLE portfolio_bill ADD COLUMN period_number INTEGER")
    # Declared after the ALTER above, which is what puts the column there on a DB
    # that predates it — an index over a missing column is a hard error.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_portfolio_bill_period "
                 "ON portfolio_bill(portfolio_slug, role, period_number)")


# `build_meta` key holding the fingerprint of the portfolio mapping the §6C tables
# were last derived from (see `portfolios.table_fingerprint`).
_PORTFOLIO_MAP_KEY = "portfolio_map"


def _portfolios_stale(conn: sqlite3.Connection) -> bool:
    """Whether the DB's §6C tables were derived from a DIFFERENT portfolio mapping
    than the code now has — or predate the stamp entirely.

    The tárca mapping lives in `app/portfolios.py` (and optionally an operator's
    `PARLAMONITOR_PORTFOLIO_MAP` file), not in the scraper's output, so correcting
    a label changes no processed file and an incremental update would otherwise
    see nothing to do. A deployment would then keep serving the old mapping until
    an unrelated sitting happened to rebuild the tables as a side effect. This is
    what makes the rebuild follow the deploy instead.
    """
    try:
        row = conn.execute("SELECT value FROM build_meta WHERE key = ?",
                           (_PORTFOLIO_MAP_KEY,)).fetchone()
    except sqlite3.OperationalError:        # a DB built before build_meta
        return True
    return (row[0] if row else None) != portfolios.table_fingerprint()


def rebuild_portfolios(conn: sqlite3.Connection) -> int:
    """Rebuild the tárca tables (§6C) from the rows the other modules wrote.

    Three link kinds, all from data already in the database (MIN-10a): who
    **answered** a question (`bill_event`), which tárca the government
    **submitted** an iromány through (`bill_sponsor`), and which speeches were
    given in the tárca's offices (`speech.speaker_office`). Plus the office terms
    (`person_office`) filed under the tárca they belong to, so a profile can say
    who held it and when.

    Every label goes through `app.portfolios`: it resolves, or it is an excluded
    personal commission, or it stands alone as its own portfolio (MIN-3) — the
    last is logged, because an unmapped label is a gap in the table, not a
    finding about the House.
    """
    _ensure_portfolio_tables(conn)
    for tbl in ("portfolio_office", "portfolio_speech", "portfolio_bill",
                "portfolio_alias", "portfolio"):
        conn.execute(f"DELETE FROM {tbl}")

    used: dict[str, portfolios.Portfolio] = {}
    alias_of: dict[str, str] = {}          # normalized label -> slug
    weight: Counter = Counter()            # slug -> corpus rows behind it
    unmapped: Counter = Counter()

    def slug_for(label: str | None) -> str | None:
        p = portfolios.resolve(label)
        if p is None:
            if portfolios.is_excluded(label):
                return None
            p = portfolios.standalone(label)
            if p is None:                   # empty label
                return None
            unmapped[portfolios.normalize_label(label)] += 1
        used.setdefault(p.slug, p)
        alias_of.setdefault(portfolios.normalize_label(label), p.slug)
        weight[p.slug] += 1
        return p.slug

    # A link belongs to the cycle it **happened in**, taken from its own date —
    # not to the cycle its parent iromány is filed under. parlament.hu re-lists an
    # iromány that is still in progress under the new cycle, so a bill the
    # government submitted in 2024 comes back as a cycle-43 row; counted by the
    # parent, a ministry abolished in 2026 reappears in the 2026 listing on the
    # strength of a document it filed two years earlier.
    periods = [(r["number"], r["date_start"], r["date_end"]) for r in conn.execute(
        "SELECT number, date_start, date_end FROM electoral_period "
        "WHERE date_start IS NOT NULL ORDER BY date_start")]

    def cycle_of(date: str | None, fallback: int | None) -> int | None:
        """The electoral period whose span contains ``date``. Falls back to the
        parent iromány's cycle when the link carries no date (or predates the
        first recorded period), so a link is never dropped from every scope."""
        if not date:
            return fallback
        day = date[:10]
        for number, start, end in periods:
            if start <= day and (end is None or day <= end):
                return number
        return fallback

    # 1. answered — the responding tárca named on a question's answer event.
    ph = ",".join("?" * len(_PORTFOLIO_ANSWER_EVENTS))
    links: dict[tuple[str, str, str], tuple[str, str | None, int | None]] = {}
    for r in conn.execute(
            f"""SELECT e.bill_id, e.related_label, MIN(e.event_date) AS d,
                       b.period_number
                FROM bill_event e JOIN bill b ON b.id = e.bill_id
                WHERE e.name IN ({ph}) AND e.related_label IS NOT NULL
                GROUP BY e.bill_id, e.related_label""",
            _PORTFOLIO_ANSWER_EVENTS):
        slug = slug_for(r["related_label"])
        if slug:
            key = (slug, r["bill_id"], "answered")
            if key not in links:
                links[key] = (r["related_label"], r["d"],
                              cycle_of(r["d"], r["period_number"]))

    # 2. submitted — "kormány (belügyminiszter)" names the tárca it came through.
    for r in conn.execute(
            """SELECT bs.bill_id, bs.label, b.submitted_date, b.period_number
               FROM bill_sponsor bs JOIN bill b ON b.id = bs.bill_id
               WHERE bs.person_id IS NULL AND bs.label LIKE 'kormány (%'"""):
        slug = slug_for(r["label"])
        if slug:
            links.setdefault(
                (slug, r["bill_id"], "submitted"),
                (r["label"], r["submitted_date"],
                 cycle_of(r["submitted_date"], r["period_number"])))

    # 3. spoken for — the office a speaker actually spoke in. Only the cycles
    # scraped since `speaker_office` was added carry it (MIN-10), so this half is
    # partial by construction; the API discloses which cycles it covers rather
    # than letting an empty list read as silence.
    speeches = []
    for r in conn.execute(
            "SELECT uid, speaker_office FROM speech "
            "WHERE speaker_office IS NOT NULL AND speaker_office <> ''"):
        slug = slug_for(r["speaker_office"])
        if slug:
            speeches.append((slug, r["uid"]))

    # 4. who held it — the registry's dated terms (REP-2a) under their tárca.
    try:
        office_rows = list(conn.execute(
            "SELECT person_id, title, category, date_start, date_end FROM person_office "
            # `person_office` carries the same term from two sources (REP-2a): the
            # all-time registry and the per-MP roster's own list. Only the registry
            # copy is categorised, so an undeduped read lists a minister twice — once
            # under "miniszter" and again under "egyéb tisztség". The registry copy
            # wins, exactly as it does on the profile.
            "ORDER BY source = 'registry' DESC"))
    except sqlite3.OperationalError:        # a DB built before person_office
        office_rows = []
    offices = []
    seen_terms: set = set()
    for r in office_rows:
        term = (r["person_id"], r["title"], r["date_start"])
        if term in seen_terms:
            continue
        seen_terms.add(term)
        # An office term is not itself corpus activity, so it must not decide a
        # tárca's rank on the listing page — resolve without adding weight.
        p = portfolios.resolve(r["title"])
        if p is None:
            continue
        used.setdefault(p.slug, p)
        alias_of.setdefault(portfolios.normalize_label(r["title"]), p.slug)
        offices.append((p.slug, r["person_id"], r["title"], r["category"],
                        r["date_start"], r["date_end"]))

    # The portfolios themselves, ranked within their kind by how much of the
    # corpus stands behind them — the listing's default order (MIN-5). Written
    # first: every link table points at this one.
    order = sorted(used.values(), key=lambda p: (portfolios.KINDS.index(p.kind)
                                                 if p.kind in portfolios.KINDS else 99,
                                                 -weight[p.slug], p.name))
    conn.executemany(
        "INSERT INTO portfolio(slug, name, kind, ord) VALUES (?,?,?,?)",
        [(p.slug, p.name, p.kind, i) for i, p in enumerate(order)])
    conn.executemany(
        "INSERT OR IGNORE INTO portfolio_alias(label, portfolio_slug) VALUES (?,?)",
        list(alias_of.items()))
    conn.executemany(
        "INSERT INTO portfolio_bill(portfolio_slug, bill_id, role, label, event_date, "
        "period_number) VALUES (?,?,?,?,?,?)",
        [(s, b, role, lab, d, per)
         for (s, b, role), (lab, d, per) in links.items()])
    conn.executemany("INSERT OR IGNORE INTO portfolio_speech(portfolio_slug, speech_uid) "
                     "VALUES (?,?)", speeches)
    conn.executemany(
        "INSERT INTO portfolio_office(portfolio_slug, person_id, title, category, "
        "date_start, date_end) VALUES (?,?,?,?,?,?)", offices)
    # Record WHICH mapping these rows were derived from, so an incremental update
    # can tell that a table edit (a code change, invisible to its file signatures)
    # has left them stale — see `_portfolios_stale`.
    conn.execute("INSERT OR REPLACE INTO build_meta(key, value) VALUES (?,?)",
                 (_PORTFOLIO_MAP_KEY, portfolios.table_fingerprint()))
    conn.commit()

    if unmapped:
        logger.warning(
            "Portfolio table does not cover %d label(s); each stands alone as its "
            "own tárca — add them to app/portfolios.py: %s", len(unmapped),
            ", ".join(f"{lab!r} ({n})" for lab, n in unmapped.most_common(10)))
    logger.info("Rebuilt %d portfolios (%d iromány links, %d speeches, %d office terms)",
                len(order), len(links), len(speeches), len(offices))
    return len(order)


# ---------------------------------------------------------------------------
# Aggregates (rebuilt every run — REP-7)
# ---------------------------------------------------------------------------

def rebuild_aggregates(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM person_stats")
    conn.execute("DELETE FROM faction_stats")
    conn.execute("DELETE FROM person_session_stats")

    # All aggregates count only statistics-eligible speeches: procedural/chairing
    # speeches (s.procedural = 1) are stored and shown in the viewer but never
    # counted toward a representative's or faction's totals (STAT-1).

    # Per person, per period + an all-periods row (period_number IS NULL).
    conn.execute(
        """INSERT INTO person_stats(person_id, period_number, speech_count,
               speaking_seconds, sentence_count)
           SELECT s.person_id, s.period_number, COUNT(*),
                  COALESCE(SUM(s.duration), 0),
                  COALESCE(SUM((SELECT COUNT(*) FROM sentence se
                               WHERE se.speech_id = s.uid)), 0)
           FROM speech s WHERE s.person_id IS NOT NULL AND s.procedural = 0
           GROUP BY s.person_id, s.period_number""")
    conn.execute(
        """INSERT INTO person_stats(person_id, period_number, speech_count,
               speaking_seconds, sentence_count)
           SELECT s.person_id, NULL, COUNT(*), COALESCE(SUM(s.duration), 0),
                  COALESCE(SUM((SELECT COUNT(*) FROM sentence se
                               WHERE se.speech_id = s.uid)), 0)
           FROM speech s WHERE s.person_id IS NOT NULL AND s.procedural = 0
           GROUP BY s.person_id""")

    conn.execute(
        """INSERT INTO faction_stats(faction_id, period_number, speech_count,
               speaking_seconds, mp_count)
           SELECT s.faction_id, s.period_number, COUNT(*),
                  COALESCE(SUM(s.duration), 0), COUNT(DISTINCT s.person_id)
           FROM speech s WHERE s.faction_id IS NOT NULL AND s.procedural = 0
           GROUP BY s.faction_id, s.period_number""")
    # All-periods row (period_number IS NULL) consumed by the factions endpoint.
    conn.execute(
        """INSERT INTO faction_stats(faction_id, period_number, speech_count,
               speaking_seconds, mp_count)
           SELECT s.faction_id, NULL, COUNT(*), COALESCE(SUM(s.duration), 0),
                  COUNT(DISTINCT s.person_id)
           FROM speech s WHERE s.faction_id IS NOT NULL AND s.procedural = 0
           GROUP BY s.faction_id""")

    conn.execute(
        """INSERT INTO person_session_stats(person_id, session_id, date,
               speech_count, speaking_seconds)
           SELECT s.person_id, s.session_id, ss.date, COUNT(*),
                  COALESCE(SUM(s.duration), 0)
           FROM speech s JOIN session ss ON ss.id = s.session_id
           WHERE s.person_id IS NOT NULL AND s.procedural = 0
           GROUP BY s.person_id, s.session_id""")
    conn.commit()
    rebuild_word_doc_freq(conn)
    rebuild_word_first_seen(conn)
    rebuild_period_sentence_ranges(conn)
    # Derived from the bill/speech/office rows just loaded (§6C), so it belongs
    # to the same rebuild pass — never to a request.
    rebuild_portfolios(conn)
    logger.info("Rebuilt aggregate tables")


def rebuild_period_sentence_ranges(conn: sqlite3.Connection) -> None:
    """Record the `sentence.id` span each electoral cycle occupies (search accelerator).

    See `period_sentence_range` in schema.sql for what this buys and why it can
    never change a result. Rebuilt wholesale on every load, so the bound tracks
    whatever order the sentences actually ended up in — including the interleaved
    case, where it simply widens.

    One full scan of `sentence` (~4 s on the 10-cycle corpus). A DB whose schema
    predates the table is left alone: the reader treats an absent table exactly
    like an unbounded cycle and runs the query the way it always did."""
    try:
        conn.execute("DELETE FROM period_sentence_range")
    except sqlite3.OperationalError:      # schema predates the table
        logger.debug("No period_sentence_range table; skipping range rebuild")
        return
    conn.execute(
        """INSERT INTO period_sentence_range(period_number, first_id, last_id)
           SELECT sp.period_number, MIN(se.id), MAX(se.id)
           FROM sentence se JOIN speech sp ON sp.uid = se.speech_id
           WHERE sp.period_number IS NOT NULL
           GROUP BY sp.period_number""")
    conn.commit()
    # Contiguity is what makes the bound *tight* rather than merely correct, and
    # it is worth knowing when a rebuild has lost it: overlapping cycles still
    # produce right answers, just progressively less of the speed-up.
    rows = conn.execute(
        "SELECT period_number, first_id, last_id FROM period_sentence_range "
        "ORDER BY first_id").fetchall()
    overlaps = sum(1 for a, b in zip(rows, rows[1:]) if b[1] <= a[2])
    if overlaps:
        logger.warning(
            "period_sentence_range: %d cycle pair(s) overlap — the cycle filter "
            "still answers correctly but is bounded less tightly", overlaps)
    logger.info("Rebuilt sentence-id ranges for %d cycle(s)", len(rows))


def _nlp_backend(model: str, *, modal_ok: bool = True) -> str:
    """Resolve the configured word-cloud backend for ``model`` to a concrete one
    ("modal", "huspacy" or "regex").

    "modal" (opt-in) offloads the HuSpaCy pipeline to Modal; if the client isn't
    installed / not authenticated it degrades to local HuSpaCy, then regex.
    "auto" prefers local HuSpaCy when the model loads, else regex (it never
    auto-selects Modal). An explicit backend that can't be used is logged and
    degrades so a build on a bare host still succeeds (OPS-4). Resolution is
    per model because the current and archive cycles may use different models
    with different local availability (the trf only ever loads on Modal).

    ``modal_ok=False`` means this sitting's electoral cycle is outside the Modal
    budget scope (``settings.modal_cycles``, default: the newest cycle only), so
    Modal is skipped even when configured and available — the same local
    HuSpaCy → regex degradation applies."""
    want = settings.wordcloud_backend or "auto"
    if want == "regex":
        return "regex"
    if want == "modal":
        if not modal_ok:
            logger.info("model %s is outside the Modal cycle scope (%s); using a "
                        "local backend for its sittings", model, settings.modal_cycles)
        elif nlp_modal.available():
            return "modal"
        else:
            logger.warning("wordcloud_backend=modal unavailable; trying local "
                           "HuSpaCy, then the regex tokenizer")
    if nlp.available(model):
        return "huspacy"
    if want == "huspacy":
        logger.warning("wordcloud_backend=huspacy but model %s is unavailable; "
                       "using the regex tokenizer instead", model)
    return "regex"


def _session_plan(conn: sqlite3.Connection) -> dict[str, tuple[str, bool]]:
    """Each session id → ``(model, modal_ok)``: which HuSpaCy model should process
    it, and whether it may be dispatched to Modal at all.

    The newest electoral period gets ``settings.huspacy_model`` (the expensive
    transformer), every earlier — frozen — period the cheaper
    ``settings.huspacy_model_archive``. The method/model name is hashed into each
    sitting's cache fingerprint, so archive sittings keep reusing whatever the
    archive model produced and never hit the expensive path. A session with no
    period recorded is treated as current (quality-safe; at most a handful of
    sittings).

    ``modal_ok`` is the metered-spend guard (``settings.modal_cycles``, default
    ``latest``): only the newest cycle is dispatched to Modal, so backfilling the
    archive — which is exactly when thousands of sittings miss the cache at once —
    cannot exhaust the Modal budget the live cycle depends on."""
    rows = conn.execute("SELECT id, period_number FROM session").fetchall()
    latest = max((p for _sid, p in rows if p is not None), default=None)
    return {sid: (settings.huspacy_model if (p is None or p == latest)
                  else settings.huspacy_model_archive,
                  settings.modal_cycle_allowed(p, latest))
            for sid, p in rows}


def _modal_app_for(model: str) -> str:
    """The deployed Modal app serving ``model`` — the primary app bakes
    ``huspacy_model``, the archive app ``huspacy_model_archive``."""
    return (settings.modal_app_name if model == settings.huspacy_model
            else settings.modal_app_name_archive)


def _words_map(counts, entity_words) -> dict:
    """Term→[count, kind] map stored in ``session_word_count`` (kind flags named
    entities so the cloud can style them)."""
    return {w: [c, "entity" if w in entity_words else "term"]
            for w, c in counts.items()}


def _wordcloud_cache_path(cache_dir: Path) -> Path:
    return Path(cache_dir) / "wordcloud-cache.json"


def _session_fingerprint(method: str, texts: list[str]) -> str:
    """A stable hash of a sitting's text + the extraction method, so the cache is
    reused only when neither the transcript nor the method has changed."""
    h = hashlib.sha1(method.encode("utf-8"))
    for t in texts:
        h.update(b"\x1f")
        h.update((t or "").encode("utf-8"))
    return h.hexdigest()


def _richer_cache_hit(entry: dict | None, model: str, texts: list[str]) -> bool:
    """Whether ``entry`` already holds a HuSpaCy-quality cloud for this exact
    (unchanged) text, which the backend we are about to use could only make worse.

    The word-cloud method tag names the *backend* as well as the model, so a
    sitting that loses its model — an archive cycle once processed on Modal, now
    outside the Modal budget scope on a host with no local model — misses its cache
    entry under the regex method and would have its lemmatized cloud silently
    overwritten by a regex one on the next full rebuild. Re-checking the
    fingerprint under the method that *produced* the entry tells us the transcript
    is unchanged, so those cached words are still exactly right and are kept.
    Entries written before the cache became self-describing carry no ``method``;
    for those the sitting's assigned HuSpaCy model is the only candidate."""
    if not entry or entry.get("model") == "regex":
        return False
    method = entry.get("method") or nlp.method_tag(model)
    if method.startswith("regex"):
        return False
    return entry.get("fp") == _session_fingerprint(method, texts)


def _is_huspacy_entry(entry: dict | None) -> bool:
    """Whether a word-cloud cache entry came from a HuSpaCy model rather than the
    regex tokenizer. Entries written before the cache recorded its producer have
    neither ``model`` nor ``method``; a lemmatized one is told apart by its named
    entities, which the tokenizer never emits."""
    if not entry:
        return False
    method = entry.get("method") or ""
    if entry.get("model") == "regex" or method.startswith("regex"):
        return False
    if method.startswith("huspacy") or entry.get("model"):
        return True
    return any(isinstance(v, list) and len(v) > 1 and v[1] == "entity"
               for v in (entry.get("words") or {}).values())


def _entry_model(entry: dict) -> str:
    """The extractor behind a cache entry: its recorded model, else what its
    method or contents give away (see :func:`_is_huspacy_entry`)."""
    if entry.get("model"):
        return entry["model"]
    method = entry.get("method") or ""
    if method.startswith("huspacy:"):
        return method.split(":")[1]
    return "huspacy" if _is_huspacy_entry(entry) else "regex"


def _text_stats(texts: list[str]) -> tuple[int, int]:
    return len(texts), sum(len(t or "") for t in texts)


# How far a sitting's text may have drifted from the text a cached HuSpaCy cloud
# was made from, and still have that cloud preferred over a fresh regex one.
_STALE_CLOUD_TOLERANCE = 0.03


def _close_enough(entry: dict | None, texts: list[str]) -> bool:
    """Whether a HuSpaCy cloud made for *slightly different* text is still the
    better answer than the regex tokenizer — the only alternative on a sitting
    outside the Modal scope.

    A cloud cached by fingerprint dies with the first byte that changes in its
    sitting, and archive sittings change for reasons that have nothing to do with
    their content: a better paren segmenter, a dedup fix, a procedural flag. That
    is how the whole archive lost its lemmatized clouds in 2026. A cloud whose
    sentence count and text length are both within a few percent of today's is
    still a faithful summary, so it is kept. Entries written before the stats
    were recorded (``n``/``chars``) cannot be judged and are not kept."""
    if not _is_huspacy_entry(entry) or "n" not in entry or "chars" not in entry:
        return False
    n, chars = _text_stats(texts)
    for old, new in ((entry["n"], n), (entry["chars"], chars)):
        if max(old, new) and abs(old - new) / max(old, new) > _STALE_CLOUD_TOLERANCE:
            return False
    return True


def _ensure_word_model_table(conn: sqlite3.Connection) -> None:
    """``session_word_model`` in place, for a DB built before WCLOUD-7 (the
    incremental update snapshots the live DB rather than running schema.sql)."""
    conn.execute("""CREATE TABLE IF NOT EXISTS session_word_model (
                        session_id TEXT PRIMARY KEY,
                        model      TEXT NOT NULL,
                        norm       TEXT NOT NULL
                    ) WITHOUT ROWID""")


_WORD_NORM_KEY = "word_norm"


def _word_norm_stale(conn: sqlite3.Connection) -> bool:
    """Whether the stored words were normalized differently from how this code
    would (a rule change, a dictionary that appeared, the layer switched off) —
    a change no processed file reflects, so `--update` checks it explicitly."""
    try:
        row = conn.execute("SELECT value FROM build_meta WHERE key = ?",
                           (_WORD_NORM_KEY,)).fetchone()
    except sqlite3.OperationalError:
        return True
    return (row[0] if row else None) != morph.norm_tag()


def _stamp_word_models(conn: sqlite3.Connection, *, normalized: bool) -> None:
    """Publish the per-extractor tally (``build.wordcloud_models`` in /meta) and,
    after a pass that normalized *every* stored sitting, the normalization stamp."""
    if _table_exists(conn, "session_word_model"):
        tally = {m: n for m, n in conn.execute(
            "SELECT model, COUNT(*) FROM session_word_model GROUP BY model ORDER BY model")}
        conn.execute("INSERT OR REPLACE INTO build_meta(key, value) VALUES (?,?)",
                     ("wordcloud_models", json.dumps(tally, sort_keys=True)))
    if normalized:
        conn.execute("INSERT OR REPLACE INTO build_meta(key, value) VALUES (?,?)",
                     (_WORD_NORM_KEY, morph.norm_tag()))


def rebuild_session_word_counts(conn: sqlite3.Connection,
                                cache_dir: str | Path | None = None,
                                only_sessions: set[str] | None = None) -> None:
    """Precompute per-sitting topical term frequencies for the word cloud (WCLOUD-2).

    For each session, lemmatize its non-procedural sentence text and extract named
    entities with HuSpaCy (or fall back to the regex tokenizer), storing the
    term→count map in ``session_word_count``. This is the expensive step, so its
    output is cached on disk (``wordcloud-cache.json`` in ``cache_dir``) keyed by a
    fingerprint of the text + method: a full rebuild reprocesses only the sittings
    whose transcript actually changed (cf. the scraper's detail cache). The cache
    is optional — without ``cache_dir`` (or if it can't be read/written) everything
    is simply recomputed, so it must point at a writable location (the source data
    dir is mounted read-only in the container; use the DB's dir instead).

    ``only_sessions`` scopes the pass to just those session ids (the incremental
    ``--update`` path): only their ``session_word_count`` rows are cleared and
    recomputed, leaving every other sitting's rows intact — so an update never
    re-reads the whole corpus's sentences just to refresh one changed day.

    With ``wordcloud_backend="modal"`` the HuSpaCy analysis runs on Modal workers
    (WCLOUD-6); only cache-miss sittings are sent, packed into batches, so credit
    tracks actual new work. Output is identical to the local ``huspacy`` backend,
    so the disk cache is shared between them.

    The model is chosen **per sitting**: the newest electoral period uses
    ``settings.huspacy_model``, frozen earlier periods the cheaper
    ``settings.huspacy_model_archive`` (see ``_session_plan``). Each model
    resolves its own backend/method; since the method is hashed into the cache
    fingerprint, entries from different models coexist in one cache file and a
    model switch only ever recomputes the sittings whose assigned model changed.
    Each cache entry also records the ``model`` name (``"regex"`` for the
    fallback tokenizer) and its exact ``method`` tag, so which model produced a
    sitting's cloud is directly inspectable without recomputing fingerprints.

    Whether a sitting may use Modal *at all* is also decided per sitting
    (``settings.modal_cycles``, default: the newest cycle only) so that
    backfilling the archive never spends the live cycle's Modal budget. A sitting
    that is out of scope uses a local model when one is installed and the regex
    tokenizer otherwise — except that a cached HuSpaCy result is kept rather than
    overwritten with a poorer one: for unchanged text (``_richer_cache_hit``) and
    for text that changed only marginally (``_close_enough``). A regex result
    computed for such a sitting is cached apart (``fallback``), so it can never
    displace the HuSpaCy entry — which is how the archive once lost its lemmas.

    Every sitting's words are **normalized as they are written** (WCLOUD-7,
    :class:`app.morph.Normalizer`): stemmed and part-of-speech filtered through a
    Hunspell dictionary, so that lemmas and regex tokens share one vocabulary.
    The cache keeps the extractor's raw output; normalization is cheap and
    re-derived on every write, never a reason to re-run a model. Which extractor
    produced each sitting is recorded in ``session_word_model``.
    """
    plan = _session_plan(conn)
    _ensure_word_model_table(conn)
    # (model, modal_ok) → (backend, method)
    resolved: dict[tuple[str, bool], tuple[str, str]] = {}

    def _resolve(model: str, modal_ok: bool) -> tuple[str, str]:
        if (model, modal_ok) not in resolved:
            backend = _nlp_backend(model, modal_ok=modal_ok)
            method = "regex:v1" if backend == "regex" else nlp.method_tag(model)
            logger.info("Word-cloud extraction: model=%s backend=%s%s", model, backend,
                        "" if modal_ok else " (outside the Modal cycle scope)")
            resolved[(model, modal_ok)] = (backend, method)
        return resolved[(model, modal_ok)]

    cache_path = _wordcloud_cache_path(cache_dir) if cache_dir else None
    # "fallback" holds regex results for sittings whose "sessions" entry is a
    # HuSpaCy one (see _emit): the better entry is never overwritten by a worse.
    cache: dict = {"sessions": {}, "fallback": {}}
    if cache_path and cache_path.exists():
        try:
            loaded = json.loads(cache_path.read_text())
            # The method is part of each entry's fingerprint, so entries made
            # with another model/method simply miss — no whole-file staleness
            # gate needed (legacy files with a top-level "method" load fine).
            for part in ("sessions", "fallback"):
                if isinstance(loaded.get(part), dict):
                    cache[part] = loaded[part]
        except (OSError, ValueError):
            logger.warning("Could not read word-cloud cache %s; recomputing", cache_path)

    def _flush_cache():
        if not cache_path:
            return
        try:
            cache_path.write_text(json.dumps(cache, ensure_ascii=False))
        except OSError as exc:
            logger.warning("Could not write word-cloud cache %s (%s)", cache_path, exc)

    if only_sessions is None:
        conn.execute("DELETE FROM session_word_count")
        conn.execute("DELETE FROM session_word_model")
        # Latest sittings first (id desc) so the current cycle's clouds are ready
        # first when a from-scratch lemmatization pass is long.
        sids = [r[0] for r in conn.execute("SELECT id FROM session ORDER BY id DESC")]
    else:
        sids = [r[0] for r in conn.execute("SELECT id FROM session ORDER BY id DESC")
                if r[0] in only_sessions]
        conn.executemany("DELETE FROM session_word_count WHERE session_id = ?",
                         [(s,) for s in sids])
        conn.executemany("DELETE FROM session_word_model WHERE session_id = ?",
                         [(s,) for s in sids])

    normalizer = morph.Normalizer(cache_dir)
    # Analyse the cached sittings' vocabulary in one parallel batch up front, so
    # the per-sitting writes below are dictionary lookups (a from-scratch pass
    # over the full corpus meets ~1.1 M distinct words; an update, a few hundred).
    normalizer.prefill({w for sid in sids
                        for part in ("sessions", "fallback")
                        for w, v in ((cache[part].get(sid) or {}).get("words") or {}).items()
                        if v[1] != "entity"})

    def _fetch(sid):
        """The sitting's non-procedural sentences as ``[(sentence_id, text), …]``.

        The ids are what lets this pass fill the shared lemma cache, which is
        keyed by sentence rather than by position (``app.lemma_cache``). The
        ``ORDER BY`` is explicit rather than incidental now that a second consumer
        depends on these rows; it matches the order SQLite already returned (all
        997 cached sittings verified), so no existing cache entry is invalidated
        by making it explicit."""
        return conn.execute(
            "SELECT se.id, se.text FROM sentence se "
            "JOIN speech sp ON sp.uid = se.speech_id "
            "WHERE sp.session_id = ? AND sp.procedural = 0 AND se.text IS NOT NULL "
            "ORDER BY se.id", (sid,)).fetchall()

    done: set[str] = set()      # sittings whose rows are in (cached or computed)

    def _write(sid, words, model, rows):
        done.add(sid)
        words = normalizer.normalize(words, lemmatized=model != "regex",
                                     texts=lambda: [t for (_i, t) in rows])
        if words:
            conn.executemany(
                "INSERT INTO session_word_count(session_id, word, count, kind) "
                "VALUES (?, ?, ?, ?)",
                [(sid, w, c, k) for w, (c, k) in words.items()])
        conn.execute("INSERT OR REPLACE INTO session_word_model(session_id, model, norm) "
                     "VALUES (?, ?, ?)", (sid, model, morph.norm_tag()))

    def _keep_lemmas(sid, rows, streams, model):
        """Hand this sitting's diversity lemma streams to the shared store.

        Guarded on alignment: the streams are positional over ``rows``, and a
        backend that returned a different number of them (a truncated Modal reply,
        say) must not be zipped onto the wrong sentences — better no cache entry
        than one that maps a speech's lemmas to its neighbour's."""
        if cache_dir is None or not lemma_cache.enabled():
            return
        if streams is None or len(streams) != len(rows):
            if streams is not None:
                logger.warning("lemma cache: %s returned %d streams for %d "
                               "sentences; not caching", sid, len(streams), len(rows))
            return
        method = lemma_cache.method_tag(model)
        lemma_cache.put(cache_dir, sid,
                        lemma_cache.fingerprint(method, rows),
                        {sentence_id: stream
                         for (sentence_id, _t), stream in zip(rows, streams)},
                        model=model, method=method)

    reused = recomputed = kept = 0

    def _emit(sid, fp, words, model, method, rows):
        # Store a freshly-computed sitting: cache it, write its rows, and commit +
        # flush the cache periodically so a long pass is resumable (a re-run skips
        # what's already done rather than losing everything). ``model``/``method``
        # record which HuSpaCy model (or ``"regex"``) produced the entry, so the
        # cache is self-describing — no need to recompute fingerprints to tell.
        # ``n``/``chars`` describe the text it was made from (_close_enough).
        nonlocal recomputed
        n, chars = _text_stats([t for (_i, t) in rows])
        entry = {"fp": fp, "words": words, "model": model, "method": method,
                 "n": n, "chars": chars}
        if model == "regex" and _is_huspacy_entry(cache["sessions"].get(sid)):
            cache["fallback"][sid] = entry
        else:
            cache["sessions"][sid] = entry
            cache["fallback"].pop(sid, None)
        _write(sid, words, model, rows)
        recomputed += 1
        if recomputed % 10 == 0:
            conn.commit()
            _flush_cache()
            logger.info("session_word_count progress: %d recomputed", recomputed)

    # Cache hits are written immediately; local misses (HuSpaCy or regex) are
    # processed one sitting at a time (low memory); Modal misses are collected
    # per model and shipped in batches to that model's deployed app.
    modal_misses: dict[str, list] = {}   # model → [(sid, fp, texts)]
    try:
        for sid in sids:
            model, modal_ok = plan.get(sid, (settings.huspacy_model, True))
            backend, method = _resolve(model, modal_ok)
            rows = _fetch(sid)
            texts = [t for (_sentence_id, t) in rows]
            fp = _session_fingerprint(method, texts)
            entry = cache["sessions"].get(sid)
            fallback = cache["fallback"].get(sid)
            if entry and entry.get("fp") == fp:
                _write(sid, entry["words"], _entry_model(entry), rows)
                reused += 1
            elif backend == "regex" and (_richer_cache_hit(entry, model, texts)
                                         or _close_enough(entry, texts)):
                # Nothing better is reachable for this sitting right now; keep the
                # HuSpaCy cloud it already has instead of downgrading it to regex.
                _write(sid, entry["words"], _entry_model(entry), rows)
                reused += 1
                kept += 1
            elif fallback and fallback.get("fp") == fp:
                _write(sid, fallback["words"], "regex", rows)
                reused += 1
            elif backend == "modal":
                modal_misses.setdefault(model, []).append((sid, fp, rows))
            elif backend == "huspacy":
                # One pipeline pass, two products: the cloud's tallies and the
                # diversity lemma streams the metrics pass would otherwise pay a
                # second full lemmatization for (app/lemma_cache.py).
                counts, entity_words, streams = nlp.analyze_all(texts, model=model)
                _keep_lemmas(sid, rows, streams, model)
                _emit(sid, fp, _words_map(counts, entity_words), model, method, rows)
            else:
                # Regex fallback: no HuSpaCy model was used, so record it as such.
                counts, entity_words = count_words(texts), set()
                _emit(sid, fp, _words_map(counts, entity_words), "regex", method, rows)
        conn.commit()
        for model, misses in modal_misses.items():
            _backend, method = _resolve(model, True)
            by_sid = {sid: rows for (sid, _fp, rows) in misses}
            packed = [(sid, fp, [t for (_i, t) in rows]) for (sid, fp, rows) in misses]
            for sid, fp, words, streams in nlp_modal.extract(
                    packed, app_name=_modal_app_for(model), with_lemmas=True):
                # `streams` is None against a deployment that predates the
                # lemma-sharing method; the cloud is unaffected and the metrics
                # pass simply lemmatizes for itself, as it always did.
                if streams is not None:
                    _keep_lemmas(sid, by_sid[sid], streams, model)
                _emit(sid, fp, words, model, method, by_sid[sid])
    except Exception as exc:  # enrichment must never break the build (SCR-5)
        # The cloud is enrichment; the transcript it was derived from is the
        # product. An NLP backend that dies mid-pass (Modal workspace disabled,
        # network down, OOM) used to propagate out of the incremental update,
        # which discards its whole temp DB — so a dead backend silently froze the
        # site on stale sittings while the scrape kept succeeding. Keep what was
        # computed and name what is left without a cloud. Those sittings do NOT
        # refill by themselves once the backend is back: an update only revisits
        # sittings whose source file changed, so refilling means touching their
        # processed JSON (load_state is (mtime, size)) or a full rebuild — the
        # same gap `--reextract-entities` covers on the entity side.
        missing = [s for s in sids if s not in done]
        logger.warning("word-count extraction aborted (%s); keeping what was done "
                       "— %d sitting(s) left without a word cloud (%s)",
                       exc, len(missing), ", ".join(missing[:10]) or "none")

    conn.commit()
    _flush_cache()
    normalizer.close()
    # A full pass rewrote every sitting through the current normalization; a
    # scoped one only its own, so it leaves the stamp to renormalize_word_counts.
    _stamp_word_models(conn, normalized=only_sessions is None)
    conn.commit()
    logger.info("session_word_count: %d sittings (%d processed, %d cached%s)",
                len(sids), recomputed, reused,
                f", {kept} of them kept from a now-unreachable model" if kept else "")


# Bump when the entity-span extraction logic changes in a way that should
# invalidate the on-disk entity cache even if the model/text are unchanged.
# ent-v2: extract ORG (institutions) alongside PER, and carry the span `kind`.
# ent-v3: extract EVERY label the model emits — LOC and MISC too — so the corpus
# keeps a complete entity layer. Only PER/ORG are linked, so this is invisible on
# the site; it does force a full re-run of NER (no cached entry has LOC/MISC).
_ENTITY_LOGIC = "ent-v3"


def _entity_cache_path(cache_dir: Path) -> Path:
    return Path(cache_dir) / "entity-cache.json"


def _ensure_entity_tables(conn: sqlite3.Connection) -> None:
    """Make the NEL tables match the current schema, in place — so the feature
    (and its later extensions) also land on an existing DB via the incremental
    ``--update`` path, not only a full rebuild. The old reserved ``entity`` shape is
    replaced; a ``kind`` column is added to ``entity``; ``entity_link`` is (re)created
    in its current multi-destination shape; and ``person.kmonitor_url`` is added."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(entity)")]
    if cols and "entity_key" not in cols:
        conn.execute("DROP TABLE entity")
        cols = []
    if not cols:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS entity (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                sentence_id INTEGER NOT NULL REFERENCES sentence(id),
                entity_key  TEXT NOT NULL,
                surface     TEXT NOT NULL,
                char_start  INTEGER,
                char_end    INTEGER,
                kind        TEXT NOT NULL DEFAULT 'PER'
            );
            CREATE INDEX IF NOT EXISTS idx_entity_sentence ON entity(sentence_id);
            CREATE INDEX IF NOT EXISTS idx_entity_key ON entity(entity_key);
        """)
    elif "kind" not in cols:
        conn.execute("ALTER TABLE entity ADD COLUMN kind TEXT NOT NULL DEFAULT 'PER'")

    # entity_link is rebuilt wholesale on every resolve, so if its columns don't
    # match the current (multi-destination) shape just drop and recreate it — no
    # data is lost that the next resolve wouldn't repopulate.
    el_cols = [r[1] for r in conn.execute("PRAGMA table_info(entity_link)")]
    if el_cols and "links_json" not in el_cols:
        conn.execute("DROP TABLE entity_link")
        el_cols = []
    if not el_cols:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS entity_link (
                entity_key      TEXT PRIMARY KEY,
                kind            TEXT,
                ambiguous       INTEGER DEFAULT 0,
                links_json      TEXT,
                resolved_at     TEXT
            );
        """)

    person_cols = [r[1] for r in conn.execute("PRAGMA table_info(person)")]
    if person_cols and "kmonitor_url" not in person_cols:
        conn.execute("ALTER TABLE person ADD COLUMN kmonitor_url TEXT")


def _delete_session_entities(conn: sqlite3.Connection, sid: str) -> None:
    conn.execute(
        "DELETE FROM entity WHERE sentence_id IN (SELECT se.id FROM sentence se "
        "JOIN speech sp ON sp.uid = se.speech_id WHERE sp.session_id = ?)", (sid,))


def rebuild_entity_mentions(conn: sqlite3.Connection,
                            cache_dir: str | Path | None = None,
                            only_sessions: set[str] | None = None) -> None:
    """Extract named-entity mentions from transcript sentences into the ``entity``
    table (NEL, §10) so the transcript can link names inline.

    Every label the model emits is stored — PER, ORG, LOC and MISC — so the corpus
    carries a complete entity layer for analysis. Only PER/ORG are resolved to a
    destination (``resolve_entity_links``) and therefore only those ever render:
    the LOC/MISC rows are inert as far as the site is concerned.

    Uses the same HuSpaCy backend and per-cycle model routing as the word cloud
    (Modal when configured *and* the cycle is within the Modal budget scope, else
    the local model; current cycle vs archive — see ``_session_plan``); when a
    model is available neither way its
    sittings are skipped, so a bare-host build still succeeds (OPS-4). A skip is
    **non-destructive** — the sitting keeps whatever mentions it already had rather
    than being cleared and left empty — and is logged as a warning when it hits the
    current cycle, since that silently strips every inline link from the newest
    sitting days. Cached on disk like the word cloud
    (``entity-cache.json``), keyed by a fingerprint of the text + method, so a
    rebuild re-runs NER only for the sittings whose transcript actually changed.
    Each cache entry also records the ``model`` name and its exact ``method``
    tag, so which model produced a sitting's mentions is directly inspectable
    without recomputing fingerprints.
    ``only_sessions`` scopes the pass to just those ids (the ``--update`` path).

    This only fills ``entity`` (the mention spans); resolving each distinct name
    to a Wikidata item/Wikipedia article is a separate, network-side step
    (``app.wikidata.resolve_entities`` → ``entity_link``)."""
    if not settings.entity_links:
        return
    _ensure_entity_tables(conn)
    # Person spans need the neural NER; the regex tokenizer can't produce them.
    # The model is chosen per sitting (current cycle vs archive — see
    # ``_session_plan``); per model, an explicit Modal backend wins over a
    # locally-installed model (same precedence as ``_nlp_backend``) — the host
    # offloads, never grinds through the transformer itself. A model available
    # neither locally nor via Modal skips its sittings (cached spans are still
    # reused), so a bare-host build still succeeds. A sitting whose cycle is
    # outside the Modal budget scope (``settings.modal_cycles``) never counts
    # Modal as available: unlike the word cloud there is no regex fallback here,
    # so an archive backfill simply leaves those days without inline links until a
    # local model is installed (or the scope is widened for a one-off re-extract).
    plan = _session_plan(conn)
    # (model, modal_ok) → (mode|None, method)
    resolved: dict[tuple[str, bool], tuple[str | None, str]] = {}

    def _resolve(model: str, modal_ok: bool = True) -> tuple[str | None, str]:
        if (model, modal_ok) not in resolved:
            if _nlp_backend(model, modal_ok=modal_ok) == "modal":
                mode = "modal"
            elif nlp.available(model):
                mode = "local"
            else:
                # A warning, not info: the current cycle's model is Modal-only
                # (hu_core_news_trf), so a host without the Modal backend silently
                # produces NO mentions for the live cycle — see the per-sitting
                # summary below.
                logger.warning("entity extraction unavailable for model %s "
                               "(not installed locally, no Modal backend%s)", model,
                               "" if modal_ok else ", cycle outside the Modal scope")
                mode = None
            method = nlp.method_tag(model) + ":" + _ENTITY_LOGIC
            resolved[(model, modal_ok)] = (mode, method)
        return resolved[(model, modal_ok)]

    cache_path = _entity_cache_path(cache_dir) if cache_dir else None
    cache: dict = {"sessions": {}}
    if cache_path and cache_path.exists():
        try:
            loaded = json.loads(cache_path.read_text())
            # Per-entry fingerprints embed the method, so mixed-model entries
            # coexist and stale ones simply miss (legacy single-method files
            # with a top-level "method" load fine).
            if isinstance(loaded.get("sessions"), dict):
                cache["sessions"] = loaded["sessions"]
        except (OSError, ValueError):
            logger.warning("Could not read entity cache %s; recomputing", cache_path)

    def _flush():
        if cache_path:
            try:
                cache_path.write_text(json.dumps(cache, ensure_ascii=False))
            except OSError as exc:
                logger.warning("Could not write entity cache %s (%s)", cache_path, exc)

    sids = [r[0] for r in conn.execute("SELECT id FROM session ORDER BY id DESC")]
    if only_sessions is not None:
        sids = [sid for sid in sids if sid in only_sessions]

    def _fetch(sid):
        # Deterministic order (by sentence PK = insertion order) so cached spans
        # re-associate to the right sentence rows on reuse. Non-procedural only,
        # matching the word-cloud entity source.
        return conn.execute(
            "SELECT se.id, se.text FROM sentence se "
            "JOIN speech sp ON sp.uid = se.speech_id "
            "WHERE sp.session_id = ? AND sp.procedural = 0 AND se.text IS NOT NULL "
            "ORDER BY se.id", (sid,)).fetchall()

    def _write(sent_rows, per_sentence_spans) -> int:
        rows = []
        for (sentence_id, _text), spans in zip(sent_rows, per_sentence_spans):
            for span in spans:
                # ent-v2 spans are (surface, start, end, key, kind); tolerate a
                # legacy 4-tuple from an older cache by defaulting kind to PER.
                surface, start, end, key = span[0], span[1], span[2], span[3]
                kind = span[4] if len(span) > 4 else "PER"
                rows.append((sentence_id, key, surface, start, end, kind))
        if rows:
            conn.executemany(
                "INSERT INTO entity(sentence_id, entity_key, surface, char_start, char_end, kind) "
                "VALUES (?,?,?,?,?,?)", rows)
        return len(rows)

    # Classify every sitting BEFORE touching the `entity` table. Clearing it up
    # front — as this used to — made a skip DESTRUCTIVE: a sitting whose model had
    # become unavailable was wiped and then left empty, so its transcript silently
    # lost every inline link. Only the sittings we are about to (re)write are cleared.
    reuse: list[str] = []                     # cache hits — sids only, see below
    # (model, modal_ok) → [(sid, fp, sent_rows)]
    misses_by: dict[tuple[str, bool], list] = {}
    skipped_sids: list[str] = []
    for sid in sids:
        model, modal_ok = plan.get(sid, (settings.huspacy_model, True))
        mode, method = _resolve(model, modal_ok)
        sent_rows = _fetch(sid)
        fp = _session_fingerprint(method, [t for (_i, t) in sent_rows])
        entry = cache["sessions"].get(sid)
        if entry and entry.get("fp") == fp:
            reuse.append(sid)
        elif mode is None:
            skipped_sids.append(sid)
        else:
            misses_by.setdefault((model, modal_ok), []).append((sid, fp, sent_rows))

    if skipped_sids:
        # Skipping the CURRENT cycle is the loud case: those are the days the site
        # front page links to, and they end up with no inline links at all. Archive
        # sittings normally never reach here (their cached spans match), so a skip
        # there is worth a line too, just not an alarm.
        current = [s for s in skipped_sids
                   if plan.get(s, (settings.huspacy_model, True))[0]
                   == settings.huspacy_model]
        (logger.warning if current else logger.info)(
            "entity extraction skipped for %d sitting(s) with no usable model — "
            "%d of them in the CURRENT cycle (%s): their transcripts render with NO "
            "inline entity links. Set PARLAMONITOR_WORDCLOUD_BACKEND=modal with "
            "MODAL_TOKEN_ID/MODAL_TOKEN_SECRET, or install %s locally.",
            len(skipped_sids), len(current),
            ", ".join(sorted(current)[:10]) or "none", settings.huspacy_model)

    if only_sessions is None and not skipped_sids:
        conn.execute("DELETE FROM entity")   # whole corpus rewritten; nothing to keep
    else:
        for sid in reuse:
            _delete_session_entities(conn, sid)
        for misses in misses_by.values():
            for (sid, _fp, _rows) in misses:
                _delete_session_entities(conn, sid)

    processed = mentions = 0
    reused = len(reuse)
    skipped = len(skipped_sids)
    # A cache hit re-fetches its sentence rows here instead of carrying them across
    # the classification pass (which would hold the whole corpus' text at once); the
    # query is the same deterministic one, so the cached spans still line up.
    for sid in reuse:
        mentions += _write(_fetch(sid), cache["sessions"][sid]["spans"])

    def _emit(sid, fp, sent_rows, per_sentence_spans, model, method):
        # ``model``/``method`` record which HuSpaCy model produced the entry, so
        # the cache is self-describing (no fingerprint recomputation needed to tell).
        nonlocal processed, mentions
        cache["sessions"][sid] = {"fp": fp, "spans": per_sentence_spans,
                                  "model": model, "method": method}
        mentions += _write(sent_rows, per_sentence_spans)
        processed += 1
        if processed % 10 == 0:
            conn.commit()
            _flush()
            logger.info("entity mentions progress: %d sittings processed", processed)

    try:
        for (model, modal_ok), misses in misses_by.items():
            mode, method = _resolve(model, modal_ok)
            if mode == "modal":
                packed = [(sid, fp, [t for (_i, t) in rows]) for (sid, fp, rows) in misses]
                by_sid = {sid: rows for (sid, _fp, rows) in misses}
                for sid, fp, spans in nlp_modal.extract_spans(
                        packed, app_name=_modal_app_for(model)):
                    _emit(sid, fp, by_sid[sid], spans, model, method)
            else:
                for (sid, fp, sent_rows) in misses:
                    spans = [[list(s) for s in per_sent] for per_sent in
                             nlp.entity_spans([t for (_i, t) in sent_rows], model=model)]
                    _emit(sid, fp, sent_rows, spans, model, method)
    except Exception as exc:  # enrichment must never break the build (SCR-5)
        logger.warning("entity extraction aborted (%s); keeping what was done", exc)

    conn.commit()
    _flush()
    # Per-kind totals come from the table, not the run: on a scoped --update the
    # run touches a sitting or two, and what matters is what the corpus now holds.
    by_kind = ", ".join(
        f"{k} {n}" for k, n in conn.execute(
            "SELECT kind, COUNT(*) FROM entity GROUP BY kind ORDER BY 2 DESC"))
    logger.info("entity mentions: %d sittings (%d processed, %d cached, %d skipped), "
                "%d mentions written; table holds %s", len(sids), processed, reused,
                skipped, mentions, by_kind or "nothing")


def _entity_kinds(conn: sqlite3.Connection) -> dict[str, str]:
    """Each distinct ``entity_key`` → its majority ``kind`` (PER/ORG). One key is
    almost always one kind; the rare mixed key takes whichever mention kind is more
    frequent. Shared by both resolvers so they agree on how to query/match a name.

    Only the linkable kinds are considered: LOC/MISC mentions are stored but never
    resolved, and counting them here would both pull unlinkable names into the
    Wikidata queries and let a place flip the kind of a name that is also an org."""
    placeholders = ",".join("?" * len(nlp.LINKABLE_LABELS))
    try:
        rows = conn.execute(
            "SELECT entity_key, kind, COUNT(*) c FROM entity "
            f"WHERE kind IS NULL OR kind IN ({placeholders}) "
            "GROUP BY entity_key, kind",
            tuple(sorted(nlp.LINKABLE_LABELS))).fetchall()
    except sqlite3.OperationalError:  # pre-NEL DB
        return {}
    best: dict[str, tuple[int, str]] = {}
    for r in rows:
        key, kind, c = r[0], (r[1] or "PER"), r[2]
        if key not in best or c > best[key][0]:
            best[key] = (c, kind)
    return {k: v[1] for k, v in best.items()}


def resolve_entity_links(conn: sqlite3.Connection,
                         cache_dir: str | Path | None = None) -> None:
    """Resolve recognized names to their inline destinations and set MP K-Monitor
    links (NEL, §10). Fetches the K-Monitor tag index once, then: sets
    ``person.kmonitor_url`` for MP profiles, gathers each transcript name's Wikidata
    candidates, and writes ``entity_link`` (K-Monitor primary, Wikipedia fallback).

    Each step degrades independently (no network / disabled flag / no mentions), so
    a build never fails on enrichment (SCR-5)."""
    index = kmonitor.load_index(cache_dir)   # {} when disabled or a fetch fails

    # MP-profile K-Monitor links are independent of the transcript entities.
    if settings.kmonitor_links:
        try:
            kmonitor.resolve_representatives(conn, index)
        except Exception as exc:
            logger.warning("K-Monitor MP linking failed (%s); skipping", exc)

    if not settings.entity_links:
        return
    kinds = _entity_kinds(conn)
    if not kinds:
        return
    try:
        # Institutions already in K-Monitor need no Wikidata query (K-Monitor is the
        # primary target; Wikipedia is only a fallback, and the unfiltered ORG query
        # is the costly one). People are always queried, for the bounded Q5 MP match.
        skip = {k for k, kind in kinds.items()
                if kind == "ORG" and kmonitor._match(index, k, "ORG")}
        wd = wikidata.resolve_candidates(conn, cache_dir, kinds, skip=skip)
        kmonitor.resolve_links(conn, kinds, wd, index)
    except Exception as exc:  # enrichment must never break the build (SCR-5)
        logger.warning("entity link resolution failed (%s); leaving links as-is", exc)


def rebuild_word_doc_freq(conn: sqlite3.Connection) -> None:
    """Per-cycle word document-frequencies for the word cloud's TF·IDF (WCLOUD-2).

    The corpus side of TF·IDF, derived purely from the precomputed
    ``session_word_count``: for each period, on how many sitting days each term
    appears (once per day) and how many days contributed any term. The per-day
    term frequency is read from the same table at query time.
    """
    conn.execute("DELETE FROM word_doc_freq")
    conn.execute("DELETE FROM word_doc_total")
    conn.execute(
        """INSERT INTO word_doc_freq(period_number, word, doc_count)
           SELECT ss.period_number, swc.word, COUNT(DISTINCT swc.session_id)
           FROM session_word_count swc
           JOIN session ss ON ss.id = swc.session_id
           WHERE ss.period_number IS NOT NULL
           GROUP BY ss.period_number, swc.word""")
    conn.execute(
        """INSERT INTO word_doc_total(period_number, n_docs)
           SELECT ss.period_number, COUNT(DISTINCT swc.session_id)
           FROM session_word_count swc
           JOIN session ss ON ss.id = swc.session_id
           WHERE ss.period_number IS NOT NULL
           GROUP BY ss.period_number""")
    conn.commit()


def rebuild_word_first_seen(conn: sqlite3.Connection) -> None:
    """When each word was first ever spoken in the chamber (NEW-1).

    Derived purely from the precomputed ``session_word_count`` + session dates:
    for every distinct word, the earliest sitting day (across ALL electoral
    cycles, previous ones included) that contains it — ordered by date then id so
    a same-day tie is broken deterministically. The sitting-day page reads this
    to surface the words that *debuted* on that day (never said before).
    """
    conn.execute("DELETE FROM word_first_seen")
    conn.execute(
        """INSERT INTO word_first_seen(word, session_id, date, kind)
           SELECT word, session_id, date, kind FROM (
               SELECT swc.word, swc.session_id, ss.date, swc.kind,
                      ROW_NUMBER() OVER (
                          PARTITION BY swc.word
                          ORDER BY ss.date, ss.id) AS rn
               FROM session_word_count swc
               JOIN session ss ON ss.id = swc.session_id
           ) WHERE rn = 1""")
    conn.commit()


def renormalize_word_counts(conn: sqlite3.Connection,
                            cache_dir: str | Path | None = None) -> None:
    """Re-run the WCLOUD-7 normalization over every stored sitting, in place.

    What makes a new normalization reach a DB that already exists: an update only
    rewrites the sittings whose source file changed, and the archive's never do.
    ``--update`` runs this once whenever the ``word_norm`` stamp differs from
    :func:`app.morph.norm_tag` (see ``_word_norm_stale``) — so deploying the
    change, or installing the dictionary on a host that ran without one, needs
    nothing beyond the next sync. No model is involved: it reads the stored rows,
    not the transcript, and the normalization is idempotent, so rows written by
    an earlier version come out as if normalized from the raw words.

    Which extractor produced a sitting decides whether its words are lemmas (and
    may be repaired) or surface tokens; it comes from ``session_word_model`` where
    recorded, otherwise from the rows themselves — the regex tokenizer never
    emits a named entity."""
    _ensure_word_model_table(conn)
    models = {sid: m for sid, m in conn.execute(
        "SELECT session_id, model FROM session_word_model")}
    sids = [r[0] for r in conn.execute(
        "SELECT DISTINCT session_id FROM session_word_count ORDER BY session_id")]
    tag = morph.norm_tag()
    normalizer = morph.Normalizer(cache_dir)
    before = after = 0
    try:
        normalizer.prefill(r[0] for r in conn.execute(
            "SELECT DISTINCT word FROM session_word_count WHERE kind != 'entity'"))
        for i, sid in enumerate(sids, 1):
            rows = [tuple(r) for r in conn.execute(
                "SELECT word, count, kind FROM session_word_count WHERE session_id = ?",
                (sid,))]
            model = models.get(sid) or (
                "huspacy" if any(k == "entity" for _w, _c, k in rows) else "regex")

            def texts(sid=sid):
                return [r[0] for r in conn.execute(
                    "SELECT se.text FROM sentence se "
                    "JOIN speech sp ON sp.uid = se.speech_id "
                    "WHERE sp.session_id = ? AND sp.procedural = 0 "
                    "AND se.text IS NOT NULL", (sid,))]

            words = normalizer.normalize(rows, lemmatized=model != "regex", texts=texts)
            conn.execute("DELETE FROM session_word_count WHERE session_id = ?", (sid,))
            conn.executemany(
                "INSERT INTO session_word_count(session_id, word, count, kind) "
                "VALUES (?, ?, ?, ?)",
                [(sid, w, c, k) for w, (c, k) in words.items()])
            conn.execute("INSERT OR REPLACE INTO session_word_model(session_id, model, norm) "
                         "VALUES (?, ?, ?)", (sid, model, tag))
            before += len(rows)
            after += len(words)
            if i % 200 == 0:
                conn.commit()
                logger.info("word-count normalization: %d/%d sittings", i, len(sids))
                # Bound the WAL: rewriting the whole table in one go would grow it
                # by the table's size on a host where disk is the scarce thing.
                if i % 1000 == 0:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        normalizer.close()
    _stamp_word_models(conn, normalized=True)
    conn.commit()
    logger.info("word-count normalization %s: %d sittings, %d → %d rows",
                tag, len(sids), before, after)


# ---------------------------------------------------------------------------
# Settlement mentions — the Települések module (§6D)
#
# Three passes, all at load time and none of them needing a model (TEL-2):
#   1. `rebuild_settlements`        — the register snapshot + the ambiguity policy
#      (with it: `rebuild_settlement_case_usage`, the corpus evidence the policy is
#      derived from, and `rebuild_constituencies` + `rebuild_settlement_cells`, the
#      two geographies the map can be binned on — both functions of the register)
#   2. `rebuild_settlement_mentions` — scan transcript text for mentions
#   3. `rebuild_settlement_stats`   — the aggregates the request path reads
# None of them reads any other pass's output: gate 2's ambiguity evidence is measured
# from the transcript itself (see `rebuild_settlement_case_usage`), deliberately NOT
# from `word_doc_freq` — which holds lemmas on the sittings a model analysed and bare
# lower-cased tokens on the ones it did not, and reading the second kind as the first
# is what once made every settlement in the country look like an everyday word.
# ---------------------------------------------------------------------------


def _ensure_settlement_tables(conn: sqlite3.Connection) -> None:
    """Create the §6D tables in place if they are missing, so the module also lands
    on an existing DB through the incremental ``--update`` path (which snapshots the
    live DB rather than re-running ``schema.sql``) — the same reasoning as
    ``_ensure_portfolio_tables``."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS settlement (
            id          TEXT PRIMARY KEY,
            name        TEXT NOT NULL,
            name_en     TEXT,
            name_fold   TEXT NOT NULL,
            county      TEXT,
            lat         REAL,
            lon         REAL,
            electorate  INTEGER,
            ambiguity   TEXT,
            ambiguity_reason TEXT,
            -- Gate 2's evidence (TEL-3): sitting days writing this name in lower
            -- case, days capitalizing it, and lower-case days that put a place
            -- ending on it ("bajban"). NULL = never measured.
            lower_days   INTEGER,
            upper_days   INTEGER,
            located_days INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_settlement_fold ON settlement(name_fold);
        CREATE INDEX IF NOT EXISTS idx_settlement_county ON settlement(county);
        CREATE TABLE IF NOT EXISTS settlement_constituency (
            settlement_id TEXT NOT NULL REFERENCES settlement(id),
            label         TEXT NOT NULL,
            number        INTEGER,
            PRIMARY KEY (settlement_id, label)
        ) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS idx_settlement_constituency_label
            ON settlement_constituency(label);
        CREATE TABLE IF NOT EXISTS constituency (
            id            TEXT PRIMARY KEY,
            label         TEXT NOT NULL,
            number        INTEGER,
            county        TEXT,
            official_name TEXT,
            seat          TEXT,
            electorate    INTEGER,
            lat           REAL,
            lon           REAL,
            boundary      TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_constituency_label ON constituency(label);
        CREATE TABLE IF NOT EXISTS settlement_h3 (
            settlement_id TEXT NOT NULL REFERENCES settlement(id),
            resolution    INTEGER NOT NULL,
            cell          TEXT NOT NULL,
            PRIMARY KEY (settlement_id, resolution)
        ) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS idx_settlement_h3_cell
            ON settlement_h3(resolution, cell);
        CREATE TABLE IF NOT EXISTS settlement_mention (
            settlement_id TEXT NOT NULL REFERENCES settlement(id),
            sentence_id   INTEGER NOT NULL REFERENCES sentence(id),
            speech_uid    TEXT NOT NULL REFERENCES speech(uid),
            session_id    TEXT NOT NULL REFERENCES session(id),
            period_number INTEGER,
            person_id     TEXT REFERENCES person(person_id),
            surface       TEXT NOT NULL,
            char_start    INTEGER,
            char_end      INTEGER,
            form          TEXT NOT NULL DEFAULT 'name'
        );
        CREATE INDEX IF NOT EXISTS idx_settlement_mention_settlement
            ON settlement_mention(settlement_id, period_number);
        CREATE INDEX IF NOT EXISTS idx_settlement_mention_sentence
            ON settlement_mention(sentence_id);
        CREATE INDEX IF NOT EXISTS idx_settlement_mention_session
            ON settlement_mention(session_id);
        CREATE INDEX IF NOT EXISTS idx_settlement_mention_person
            ON settlement_mention(person_id, period_number);
        CREATE TABLE IF NOT EXISTS settlement_stats (
            settlement_id TEXT NOT NULL REFERENCES settlement(id),
            period_number INTEGER,
            mention_count INTEGER DEFAULT 0,
            speech_count  INTEGER DEFAULT 0,
            speaker_count INTEGER DEFAULT 0,
            session_count INTEGER DEFAULT 0,
            first_date    TEXT,
            last_date     TEXT,
            PRIMARY KEY (settlement_id, period_number)
        );
        CREATE TABLE IF NOT EXISTS settlement_speaker_stats (
            settlement_id TEXT NOT NULL REFERENCES settlement(id),
            person_id     TEXT NOT NULL REFERENCES person(person_id),
            period_number INTEGER,
            mention_count INTEGER DEFAULT 0,
            PRIMARY KEY (settlement_id, person_id, period_number)
        );
        CREATE INDEX IF NOT EXISTS idx_settlement_speaker_person
            ON settlement_speaker_stats(person_id, period_number);
        CREATE TABLE IF NOT EXISTS person_settlement_stats (
            person_id     TEXT NOT NULL REFERENCES person(person_id),
            period_number INTEGER NOT NULL,
            constituency  TEXT NOT NULL,
            mention_count INTEGER DEFAULT 0,
            own_mentions  INTEGER DEFAULT 0,
            own_named     INTEGER DEFAULT 0,
            own_total     INTEGER DEFAULT 0,
            PRIMARY KEY (person_id, period_number)
        );
        CREATE INDEX IF NOT EXISTS idx_person_settlement_period
            ON person_settlement_stats(period_number);
    """)
    # Gate 2's evidence columns on a DB whose `settlement` table predates them: the
    # `--update` path snapshots the live DB instead of re-running the CREATE above,
    # so the columns have to arrive by ALTER or the policy would keep deriving
    # itself from nothing on every deployment that is already up.
    cols = [r[1] for r in conn.execute("PRAGMA table_info(settlement)")]
    for column in ("lower_days", "upper_days", "located_days"):
        if column not in cols:
            conn.execute(f"ALTER TABLE settlement ADD COLUMN {column} INTEGER")
    conn.commit()


def rebuild_settlements(conn: sqlite3.Connection, *,
                        rescan_case: bool = True) -> int:
    """Refresh the settlement register snapshot from the National Election Office
    (TEL-5) and re-derive the ambiguity policy over it (TEL-3).

    Degrades a layer at a time rather than failing whole (cf. REP-10): an
    unreachable source leaves whatever rows the DB already has — the electoral map
    is static between elections, so a stale register is a fine register — and only a
    first build with no source at all leaves the module empty, which the API reports
    as "not built" rather than as an empty Hungary (EXT-6).

    ``rescan_case=False`` keeps the stored case evidence instead of re-measuring it
    over the corpus (the ``--update`` path — see the call below).
    """
    _ensure_settlement_tables(conn)
    try:
        data = valasztas.register()
    except valasztas.LookupUnavailable as exc:
        have = conn.execute("SELECT COUNT(*) FROM settlement").fetchone()[0]
        logger.warning("Settlement register unavailable (%s); keeping the %d "
                       "settlements already stored", exc, have)
        # The ambiguity policy is derived from the *transcript*, not from the
        # register, so an outage has no business leaving it stale too: re-derive it
        # over the settlements already stored. This is also what lets an install with
        # no reachable election office repair a policy at all (TEL-3).
        if have:
            _derive_settlement_ambiguity(conn, rescan_case=rescan_case)
        return have

    rows = data["settlements"]
    # The capital as its own entity beside its districts (TEL-5): the register knows
    # only "Budapest 05. kerület", speakers say "Budapest", and it is the most-named
    # place in the corpus by a factor of four.
    rows = rows + [{
        "id": settlements.BUDAPEST_ID, "name": settlements.BUDAPEST_NAME,
        "name_en": "Budapest", "county": "Budapest", "electorate": None,
        "lat": settlements.BUDAPEST_POINT[0], "lon": settlements.BUDAPEST_POINT[1],
        # Deliberately no constituency: the capital spans 16 of them, and naming
        # any one of them here would answer REP-10's question wrongly.
        "constituencies": [],
    }]

    # Where each settlement is *drawn* is not where the register says its territory
    # is centred (TEL-5): the office's point sits a mean 3 km from the name the
    # basemap prints, so the checked-in gazetteer's label point wins wherever it has
    # one. Applied here, before the insert, so everything derived from a settlement's
    # coordinates — the H3 binning below included — is derived from the drawn point.
    placed = 0
    for r in rows:
        point = settlements.label_point(r["id"], r["name"])
        if point:
            r["lat"], r["lon"] = point
            placed += 1
    logger.info("Settlement points: %d of %d from the label gazetteer, %d left on "
                "the register's territorial centre", placed, len(rows),
                len(rows) - placed)

    conn.execute("DELETE FROM settlement_constituency")
    conn.executemany(
        """INSERT INTO settlement(id, name, name_en, name_fold, county, lat, lon,
                                  electorate)
           VALUES (?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET
               name=excluded.name, name_en=excluded.name_en,
               name_fold=excluded.name_fold, county=excluded.county,
               lat=excluded.lat, lon=excluded.lon,
               electorate=excluded.electorate""",
        [(r["id"], r["name"], r.get("name_en"), settlements.fold(r["name"]),
          r.get("county"), r.get("lat"), r.get("lon"), r.get("electorate"))
         for r in rows])
    conn.executemany(
        "INSERT OR REPLACE INTO settlement_constituency(settlement_id, label, number) "
        "VALUES (?,?,?)",
        [(r["id"], c["label"], c["number"])
         for r in rows for c in (r.get("constituencies") or [])])

    rebuild_constituencies(conn)
    rebuild_settlement_cells(conn)
    gazetteer = _derive_settlement_ambiguity(conn, rescan_case=rescan_case)
    logger.info("Settlement register: %d settlements (%d need a place cue, %d a "
                "place suffix), NVI data version %s", len(rows),
                len(gazetteer.need_cue), len(gazetteer.need_suffix), data["version"])
    return len(rows)


def _derive_settlement_ambiguity(conn: sqlite3.Connection, *, rescan_case: bool):
    """Re-derive gate 2's ambiguity tiers over the stored register and record them on
    the rows (TEL-3). Returns the gazetteer, for the caller's log line.

    ``rescan_case`` re-measures the corpus evidence first. A full build always does;
    an incremental update does not — the counts are corpus-wide *orthography* and one
    more sitting day cannot move a share, while measuring them means reading every
    sentence in the corpus. A DB that has never been measured is the exception, so an
    already-deployed site repairs its policy on the next update rather than having to
    wait for a rebuild.
    """
    if rescan_case or _settlement_case_evidence_missing(conn):
        rebuild_settlement_case_usage(conn)
    gazetteer = _settlement_gazetteer(conn)
    conn.execute("UPDATE settlement SET ambiguity = NULL, ambiguity_reason = NULL")
    # Keyed on the register spelling, which is the name the reader sees: a district's
    # colloquial aliases carry their own (stricter) tier inside the matcher, but the
    # row's note is about "Budapest 09. kerület", not about "Csepel".
    conn.executemany(
        "UPDATE settlement SET ambiguity = ?, ambiguity_reason = ? WHERE name = ?",
        [("cue" if name in gazetteer.need_cue else "suffix",
          gazetteer.reasons.get(name), name)
         for name in sorted(gazetteer.need_cue | gazetteer.need_suffix)])
    conn.commit()
    return gazetteer


def rebuild_constituencies(conn: sqlite3.Connection) -> int:
    """Store the 106 constituencies as territory — labels, seats, electorates and a
    generalised boundary — for the map's constituency binning (TEL-16).

    The boundary is generalised **here**, at load time, and not per request: it is a
    function of the register version alone, the source rings are two megabytes, and
    Douglas–Peucker over 99 000 vertices has no business on a request path (TEL-11).

    Degrades like the register beside it: an unreachable source leaves whatever rows
    are already stored, and a reachable index with unreachable geometry stores the
    constituencies **without** boundaries — which is what makes the endpoint offer no
    constituency binning at all instead of an incomplete country (EXT-6, SCR-5).
    """
    try:
        data = valasztas.constituencies()
    except valasztas.LookupUnavailable as exc:
        have = conn.execute("SELECT COUNT(*) FROM constituency").fetchone()[0]
        logger.warning("Constituency register unavailable (%s); keeping the %d "
                       "already stored", exc, have)
        return have
    rows = data["constituencies"]
    conn.executemany(
        """INSERT INTO constituency(id, label, number, county, official_name, seat,
                                    electorate, lat, lon, boundary)
           VALUES (?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET
               label=excluded.label, number=excluded.number, county=excluded.county,
               official_name=excluded.official_name, seat=excluded.seat,
               electorate=excluded.electorate, lat=excluded.lat, lon=excluded.lon,
               boundary=excluded.boundary""",
        [(r["id"], r["label"], r["number"], r["county"], r["official_name"],
          r["seat"], r["electorate"], r["lat"], r["lon"],
          json.dumps(r["boundary"], separators=(",", ":")) if r["boundary"] else None)
         for r in rows])
    conn.commit()
    drawn = sum(1 for r in rows if r["boundary"])
    logger.info("Constituencies: %d stored, %d with a boundary", len(rows), drawn)
    return len(rows)


def rebuild_settlement_cells(conn: sqlite3.Connection) -> int:
    """Bin every settlement into its H3 cell, once per offered resolution (TEL-15).

    A cell is a function of the settlement's centre point alone, so this belongs with
    the register refresh and never with a request: the endpoint groups stored rows.
    Rebuilt wholesale, which also drops the rows of a resolution no longer offered.

    Without the h3 library the table is left **empty** rather than half-filled, which
    is what the endpoint reads as "the segmented view is unavailable" (EXT-6).
    """
    conn.execute("DELETE FROM settlement_h3")
    if not settlements.h3_available():
        logger.info("h3 not installed; the segmented settlement map is unavailable")
        return 0
    rows = conn.execute(
        "SELECT id, lat, lon FROM settlement WHERE lat IS NOT NULL AND lon IS NOT NULL"
    ).fetchall()
    cells = [(sid, res, cell)
             for sid, lat, lon in rows
             for res in settlements.H3_RESOLUTIONS
             if (cell := settlements.h3_cell(lat, lon, res))]
    conn.executemany(
        "INSERT OR REPLACE INTO settlement_h3(settlement_id, resolution, cell) "
        "VALUES (?,?,?)", cells)
    conn.commit()
    distinct = conn.execute(
        "SELECT resolution, COUNT(DISTINCT cell) FROM settlement_h3 "
        "GROUP BY resolution ORDER BY resolution").fetchall()
    logger.info("Settlement H3 cells: %d rows over %s (%s)", len(cells),
                ", ".join(f"r{r}" for r in settlements.H3_RESOLUTIONS),
                ", ".join(f"r{r}: {n} cells" for r, n in distinct) or "none")
    return len(cells)


def _settlement_case_evidence_missing(conn: sqlite3.Connection) -> bool:
    """Whether the corpus has never been measured for gate 2 on this DB."""
    return not conn.execute(
        "SELECT COUNT(*) FROM settlement WHERE lower_days IS NOT NULL "
        "OR upper_days IS NOT NULL OR located_days IS NOT NULL").fetchone()[0]


def rebuild_settlement_case_usage(conn: sqlite3.Connection) -> int:
    """Measure gate 2's evidence (TEL-3): per settlement name, the sitting days the
    transcript writes it in **lower case** against the days it capitalizes it.

    A settlement is a proper noun, so a lower-case occurrence is somebody saying the
    *word* — *alap* the fund, *korlát* the limit, *hatvan* the number — while a
    capitalized one is (nearly always) somebody naming the place. The ratio between
    the two is therefore a direct, model-free measurement of the only thing gate 2
    wants to know, and unlike the lemma frequencies it replaced it does not mistake a
    much-discussed town for a common word (see :class:`app.settlements.CaseCounter`).

    Procedural speeches are excluded, exactly as they are from the mention pass: the
    printer's colophon closing every sitting day would otherwise be evidence about
    the town of Vác.

    Stored on the ``settlement`` row rather than recomputed per caller, because both
    settlement passes need the policy and this is a full pass over the corpus's
    sentences. Returns the number of sitting days measured.
    """
    _ensure_settlement_tables(conn)
    names = [r[0] for r in conn.execute("SELECT name FROM settlement")]
    if not names:
        return 0
    counter = settlements.CaseCounter(names)
    days = 0
    for (sid,) in conn.execute("SELECT id FROM session ORDER BY id"):
        texts = [t for (t,) in conn.execute(
            """SELECT se.text FROM sentence se
               JOIN speech sp ON sp.uid = se.speech_id
               WHERE sp.session_id = ? AND sp.procedural = 0
                 AND se.text IS NOT NULL AND se.text <> ''""", (sid,))]
        if not texts:
            continue
        counter.add_day(texts)
        days += 1
    usage = counter.usage()
    # Zero, not NULL: "measured, and never written that way" is a different fact
    # from "never measured", and only the second may fall back to the weak policy.
    conn.execute("UPDATE settlement SET lower_days = 0, upper_days = 0, "
                 "located_days = 0")
    conn.executemany(
        "UPDATE settlement SET lower_days = ?, upper_days = ?, located_days = ? "
        "WHERE name = ?",
        [(u.lower_days, u.upper_days, u.located_days, name)
         for name, u in usage.items()])
    conn.commit()
    lowered = sum(1 for u in usage.values() if u.lower_days)
    logger.info("Settlement case evidence: %d sitting days measured, %d of %d names "
                "ever written lower-case", days, lowered, len(names))
    return days


def _settlement_gazetteer(conn: sqlite3.Connection):
    """The matcher, built from the stored register plus the corpus's own evidence.

    The ambiguity policy is *measured*, not written down (TEL-3 gate 2): the
    measurement is the per-name case evidence ``rebuild_settlement_case_usage``
    stores, and the person names are the register's own plus every resolved PER
    entity key. On a DB that has never been measured the derivation falls back to the
    stop-word list, the person names and the reviewed table alone, which is weaker
    but wrong only in the direction that over-counts mentions — never in the one that
    invents blind spots.

    It deliberately does **not** read ``word_doc_freq``: that table is a lemma table
    only for the sittings a model actually analysed, and holds the raw transcript
    lower-cased for the rest, so on any install whose NLP does not cover the whole
    corpus it reports every settlement in the country as an everyday word.
    """
    names: dict[str, str] = {}
    usage: dict[str, settlements.CaseUsage] = {}
    for sid, name, low, up, located in conn.execute(
            "SELECT id, name, lower_days, upper_days, located_days FROM settlement"):
        names[name] = sid
        if low is not None or up is not None:
            usage[name] = settlements.CaseUsage(low or 0, up or 0, located or 0)
    people: set[str] = set()
    for row in conn.execute("SELECT lastname, firstname, label FROM person"):
        for part in ((row[0] or "").split() + (row[1] or "").split()
                     + (row[2] or "").split()):
            people.add(part.strip(".,"))
    if _table_exists(conn, "entity_link"):
        for (key,) in conn.execute("SELECT entity_key FROM entity_link WHERE kind='PER'"):
            people.update((key or "").split())
    return settlements.build(names, case_usage=usage,
                             stopwords=STOPWORDS, person_names=people)


def rebuild_settlement_mentions(conn: sqlite3.Connection, *,
                                only_sessions: set[str] | None = None) -> int:
    """Extract settlement mentions from transcript sentences into
    ``settlement_mention`` (TEL-2/TEL-4).

    Procedural/chairing speeches are skipped, as they are by every other statistic
    (STAT-1) — and here it also removes the printed record's own boilerplate, whose
    printer colophon ("Nyomda: … Bt., Vác") closes nearly every sitting day and would
    otherwise have made Vác one of the most-discussed towns in the country.

    The NER layer's PER/ORG spans are passed in as vetoes (TEL-3 gate 1), which is
    what keeps *Varga Mihály* out of the village of Varga.

    ``only_sessions`` scopes the pass to those sittings (the ``--update`` path);
    everything else keeps its rows. There is no on-disk cache and none is needed:
    the scan is a dictionary lookup per capitalized token, ~90 s for the whole
    4.4-million-sentence corpus, and it is deterministic — nothing to memoize that
    the DB does not already hold.
    """
    _ensure_settlement_tables(conn)
    gazetteer = _settlement_gazetteer(conn)
    if not gazetteer.by_name:
        logger.info("No settlement register loaded; skipping the mention pass")
        return 0

    if only_sessions:
        sids = sorted(only_sessions)
        conn.executemany("DELETE FROM settlement_mention WHERE session_id = ?",
                         [(s,) for s in sids])
    else:
        sids = [r[0] for r in conn.execute("SELECT id FROM session ORDER BY id")]
        conn.execute("DELETE FROM settlement_mention")

    rejected: dict[str, int] = {}
    total = 0
    for sid in sids:
        rows = conn.execute(
            """SELECT se.id, se.text, sp.uid, sp.period_number, sp.person_id
               FROM sentence se
               JOIN speech sp ON sp.uid = se.speech_id
               WHERE sp.session_id = ? AND sp.procedural = 0
                 AND se.text IS NOT NULL AND se.text <> ''""", (sid,)).fetchall()
        if not rows:
            continue
        spans: dict[int, list[tuple[int, int]]] = {}
        for ent_sid, start, end in conn.execute(
                """SELECT e.sentence_id, e.char_start, e.char_end
                   FROM entity e JOIN sentence se ON se.id = e.sentence_id
                   JOIN speech sp ON sp.uid = se.speech_id
                   WHERE sp.session_id = ? AND e.char_start IS NOT NULL""", (sid,)):
            spans.setdefault(ent_sid, []).append((start, end))

        batch = []
        for sentence_id, text, speech_uid, period, person_id in rows:
            for m in gazetteer.scan(text, spans.get(sentence_id, ()), rejected):
                batch.append((m.settlement_id, sentence_id, speech_uid, sid, period,
                              person_id, m.surface, m.start, m.end, m.form))
        if batch:
            conn.executemany(
                """INSERT INTO settlement_mention(settlement_id, sentence_id,
                       speech_uid, session_id, period_number, person_id, surface,
                       char_start, char_end, form)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""", batch)
            total += len(batch)
    conn.commit()
    logger.info("Settlement mentions: %d in %d sitting%s (rejected: %s)", total,
                len(sids), "" if len(sids) == 1 else "s",
                ", ".join(f"{k} {v}" for k, v in sorted(rejected.items())) or "none")
    return total


def rebuild_settlement_stats(conn: sqlite3.Connection) -> None:
    """The aggregates the module's pages read (TEL-11): per settlement, per
    settlement+speaker, and the two per-representative measures of TEL-9.

    Rebuilt wholesale from ``settlement_mention``, which is cheap (tens of thousands
    of rows) and keeps the per-cycle and all-cycles rows consistent with each other
    after an incremental update touched one sitting.
    """
    _ensure_settlement_tables(conn)
    conn.execute("DELETE FROM settlement_stats")
    conn.execute("DELETE FROM settlement_speaker_stats")

    # Per cycle, then the all-cycles row (period_number IS NULL) — person_stats'
    # convention, so a multi-cycle scope sums rows and "all cycles" reads one (CYC-4).
    for group, period in (("sm.period_number", "sm.period_number"), ("NULL", "NULL")):
        conn.execute(
            f"""INSERT INTO settlement_stats(settlement_id, period_number,
                    mention_count, speech_count, speaker_count, session_count,
                    first_date, last_date)
                SELECT sm.settlement_id, {period}, COUNT(*),
                       COUNT(DISTINCT sm.speech_uid),
                       COUNT(DISTINCT sm.person_id),
                       COUNT(DISTINCT sm.session_id),
                       MIN(ss.date), MAX(ss.date)
                FROM settlement_mention sm
                JOIN session ss ON ss.id = sm.session_id
                GROUP BY sm.settlement_id, {group}""")
        conn.execute(
            f"""INSERT INTO settlement_speaker_stats(settlement_id, person_id,
                    period_number, mention_count)
                SELECT sm.settlement_id, sm.person_id, {period}, COUNT(*)
                FROM settlement_mention sm
                WHERE sm.person_id IS NOT NULL
                GROUP BY sm.settlement_id, sm.person_id, {group}""")
    conn.commit()
    _rebuild_person_settlement_stats(conn)


def _rebuild_person_settlement_stats(conn: sqlite3.Connection) -> None:
    """TEL-9: per representative per cycle, how much of their settlement talk is
    about their **own** constituency, and how much of it they have ever named.

    Two separate measures, never conflated: *focus* (``own_mentions`` of
    ``mention_count``) and *coverage* (``own_named`` of ``own_total``). A **list MP
    gets no row at all** — no constituency means no denominator, and a missing row is
    what the API turns into "not applicable" rather than into a score of nought.

    The seat comes from the per-cycle ``person_mandate`` (REP-14) when the DB has it,
    falling back to ``person.constituency`` — a point-in-time field that names only
    the person's latest seat, so on an older DB the measure is attributed to the
    cycles that seat was actually held in and no other.

    Clears its own table rather than relying on the caller to, so it is safe to run on
    its own — which it is whenever only the roster changed.
    """
    conn.execute("DELETE FROM person_settlement_stats")
    seats: dict[tuple[str, int], str] = {}
    if _table_exists(conn, "person_mandate"):
        for person_id, period, seat in conn.execute(
                """SELECT person_id, period_number, constituency FROM person_mandate
                   WHERE constituency IS NOT NULL AND constituency <> ''
                     AND period_number IS NOT NULL"""):
            seats[(person_id, period)] = seat
    # Fill the gaps rather than falling back wholesale: the mandate history is per
    # cycle but not always complete (a cycle scraped before REP-14 existed, an MP
    # whose election history upstream never published), and skipping those people
    # entirely would silently shrink the measure to whoever happens to be well
    # recorded. Where a mandate row exists it wins; where none does, the person's
    # single stored seat is attributed to the cycles they actually spoke in, which is
    # the most this data supports.
    for person_id, seat, period in conn.execute(
            """SELECT p.person_id, p.constituency, s.period_number
               FROM person p JOIN speech s ON s.person_id = p.person_id
               WHERE p.constituency IS NOT NULL AND p.constituency <> ''
                 AND s.period_number IS NOT NULL
               GROUP BY p.person_id, s.period_number"""):
        seats.setdefault((person_id, period), seat)

    # Which settlements each constituency holds, and how many. Only the seats that
    # are actual single-member constituencies join here at all: a list seat
    # ("Országos lista") matches no constituency, so it drops out and its holder
    # gets no row — which is exactly TEL-9's rule.
    own: dict[str, set[str]] = {}
    for label, settlement_id in conn.execute(
            "SELECT label, settlement_id FROM settlement_constituency"):
        own.setdefault(label, set()).add(settlement_id)
    # A seat can be spelled differently in the MP records than in the register — the
    # county rename behind `valasztas.COUNTY_ALIASES` — so every spelling is a key and
    # the register's current one is what gets stored. Without this the four seats around
    # Szeged matched no constituency and their members silently got no row.
    canonical = {variant: label
                 for label in own for variant in valasztas.label_variants(label)}

    mentions: dict[tuple[str, int], list[int]] = {}
    named: dict[tuple[str, int], set[str]] = {}
    # The capital-as-a-whole is excluded from BOTH sides of the focus ratio. It names
    # a city of 1.7 million spanning sixteen constituencies, so it is evidence neither
    # way about whether an MP talks about their own patch — and counted as "somewhere
    # else" it punished precisely the members it should not: every Budapest MP came out
    # at 0 % focus, having talked about Budapest. Its districts still count normally,
    # for the same reason: a district *is* somebody's constituency.
    for person_id, period, settlement_id, count in conn.execute(
            """SELECT person_id, period_number, settlement_id, COUNT(*)
               FROM settlement_mention
               WHERE person_id IS NOT NULL AND period_number IS NOT NULL
                 AND settlement_id <> ?
               GROUP BY person_id, period_number, settlement_id""",
            (settlements.BUDAPEST_ID,)):
        key = (person_id, period)
        seat = canonical.get(seats.get(key))
        if seat is None:
            continue
        total, inside = mentions.setdefault(key, [0, 0])
        is_own = settlement_id in own[seat]
        mentions[key] = [total + count, inside + (count if is_own else 0)]
        if is_own:
            named.setdefault(key, set()).add(settlement_id)

    conn.executemany(
        """INSERT INTO person_settlement_stats(person_id, period_number,
               constituency, mention_count, own_mentions, own_named, own_total)
           VALUES (?,?,?,?,?,?,?)""",
        # Stored under the register's current spelling of the seat, not the MP record's
        # older one, so everything downstream joins on one name.
        [(person_id, period, canonical[seats[(person_id, period)]], total, inside,
          len(named.get((person_id, period), ())),
          len(own[canonical[seats[(person_id, period)]]]))
         for (person_id, period), (total, inside) in mentions.items()])
    conn.commit()
    logger.info("Own-constituency settlement measures for %d MP-cycles", len(mentions))


# ---------------------------------------------------------------------------
# Interjections — Közbeszólások (§6E, INT-1..4)
#
# One pass, no cache and no model: `app.interjections` scans a speech's own text
# for the parentheses the shorthand writers put heckles in, and the register turns
# the names inside them into people. It is deterministic and takes ~3 minutes over
# the whole corpus, so there is nothing to memoize that the DB does not hold — the
# same reasoning as `rebuild_settlement_mentions`.
# ---------------------------------------------------------------------------

def _ensure_interjection_tables(conn: sqlite3.Connection) -> None:
    """Create the §6E table in place if missing, so an existing DB gains the
    module on the next load rather than needing a full rebuild (mirrors the other
    late-added modules)."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS interjection (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            speech_uid     TEXT NOT NULL REFERENCES speech(uid),
            session_id     TEXT NOT NULL REFERENCES session(id),
            period_number  INTEGER,
            sentence_id    INTEGER REFERENCES sentence(id),
            ord            INTEGER NOT NULL,
            speaker_name   TEXT NOT NULL,
            speaker_id     TEXT REFERENCES person(person_id),
            target_id      TEXT REFERENCES person(person_id),
            text           TEXT NOT NULL,
            procedural     INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_interjection_graph
            ON interjection(period_number, procedural, speaker_id, target_id);
        CREATE INDEX IF NOT EXISTS idx_interjection_pair
            ON interjection(speaker_id, target_id, period_number);
        CREATE INDEX IF NOT EXISTS idx_interjection_target
            ON interjection(target_id, period_number);
        CREATE INDEX IF NOT EXISTS idx_interjection_session
            ON interjection(session_id);
        CREATE INDEX IF NOT EXISTS idx_interjection_speech
            ON interjection(speech_uid);
    """)
    conn.commit()


def _seated_by_period(conn: sqlite3.Connection) -> dict[int, frozenset[str]]:
    """Who was in the House in each electoral cycle — the evidence that breaks a
    colliding heckler name (§6E/INT-3).

    Three sources, unioned, because none alone covers everyone who can shout from
    the benches: the mandate register (an MP who never spoke), the faction
    memberships, and having spoken here at all (a minister who holds no mandate).
    """
    seated: dict[int, set[str]] = {}
    for sql in (
            "SELECT DISTINCT period_number, person_id FROM person_mandate "
            "WHERE period_number IS NOT NULL",
            "SELECT DISTINCT period_number, person_id FROM membership "
            "WHERE period_number IS NOT NULL AND person_id IS NOT NULL",
            "SELECT DISTINCT period_number, person_id FROM speech "
            "WHERE period_number IS NOT NULL AND person_id IS NOT NULL"):
        for period, person_id in conn.execute(sql):
            seated.setdefault(period, set()).add(person_id)
    return {p: frozenset(ids) for p, ids in seated.items()}


def _speech_text(rows) -> tuple[str, list[tuple[int, int]]]:
    """Rejoin one speech's sentences into the text the reader sees, with a map
    from character offset back to sentence id.

    Sentences are joined with a space inside a paragraph and a blank line between
    paragraphs — the same reconstruction the export scripts use — because a
    parenthetical routinely straddles the segmentation ("(A képviselő feláll." +
    "Taps.)") and only the joined text has it whole. Map entries are
    ``(end_offset, sentence_id)`` in order, so a bisect over them answers "which
    sentence does this offset fall in".
    """
    chunks: list[str] = []
    offsets: list[tuple[int, int]] = []
    pos = 0
    last_para = None
    for i, (sentence_id, paragraph, text) in enumerate(rows):
        para = 0 if paragraph is None else paragraph
        if i:
            sep = "\n\n" if para != last_para else " "
            chunks.append(sep)
            pos += len(sep)
        chunks.append(text)
        pos += len(text)
        offsets.append((pos, sentence_id))
        last_para = para
    return "".join(chunks), offsets


def rebuild_interjections(conn: sqlite3.Connection, *,
                          only_sessions: set[str] | None = None) -> int:
    """Extract attributed interjections from the transcripts into ``interjection``
    (INT-2/INT-3).

    Chairing speeches are scanned like any other — an interruption of the chair is
    still a fact of the record — but marked ``procedural`` so every count can drop
    them, as STAT-1 requires. It matters more here than anywhere: a voting block's
    media segment is one hours-long "speech" by the presiding officer, and the
    heckling of a whole afternoon lands inside it. Left in, the deputy speakers
    would be the most-interrupted members of every House by a wide margin: of the
    10 170 interjections stored against Latorcai János in cycle 41, **10 168** were
    shouted while he was chairing and 2 during a speech of his own.

    ``only_sessions`` scopes the pass to those sittings (the ``--update`` path);
    every other sitting keeps its rows.
    """
    _ensure_interjection_tables(conn)

    index = interjections.build_name_index(
        (r["person_id"], (r["label"], r["label_full"]))
        for r in conn.execute(
            "SELECT person_id, label, label_full FROM person").fetchall())
    if not index:
        logger.info("No people loaded; skipping the interjection pass")
        return 0
    seated = _seated_by_period(conn)

    if only_sessions:
        sids = sorted(only_sessions)
        conn.executemany("DELETE FROM interjection WHERE session_id = ?",
                         [(s,) for s in sids])
    else:
        sids = [r[0] for r in conn.execute("SELECT id FROM session ORDER BY id")]
        conn.execute("DELETE FROM interjection")

    total = attributed = 0
    for sid in sids:
        speeches: dict[str, tuple[str | None, int | None, int]] = {}
        for uid, person_id, period, procedural in conn.execute(
                "SELECT uid, person_id, period_number, procedural FROM speech "
                "WHERE session_id = ?", (sid,)):
            speeches[uid] = (person_id, period, procedural)
        if not speeches:
            continue

        by_speech: dict[str, list[tuple[int, int | None, str]]] = {}
        for sentence_id, speech_uid, paragraph, text in conn.execute(
                """SELECT se.id, se.speech_id, se.paragraph, se.text
                   FROM sentence se JOIN speech sp ON sp.uid = se.speech_id
                   WHERE sp.session_id = ? AND se.text IS NOT NULL AND se.text <> ''
                   ORDER BY se.speech_id, se.ord, se.id""", (sid,)):
            by_speech.setdefault(speech_uid, []).append(
                (sentence_id, paragraph, text))

        batch = []
        for uid, rows in by_speech.items():
            target_id, period, procedural = speeches.get(uid, (None, None, 0))
            text, offsets = _speech_text(rows)
            if "(" not in text:
                continue
            for ordinal, found in enumerate(interjections.extract(text)):
                total += 1
                speaker_id = interjections.resolve_name(
                    found.speaker, index, seated.get(period))
                if speaker_id:
                    attributed += 1
                position = bisect.bisect_left(offsets, (found.start + 1,))
                sentence_id = offsets[min(position, len(offsets) - 1)][1]
                batch.append((uid, sid, period, sentence_id, ordinal,
                              found.speaker, speaker_id, target_id, found.text,
                              1 if procedural else 0))
        if batch:
            conn.executemany(
                """INSERT INTO interjection(speech_uid, session_id, period_number,
                       sentence_id, ord, speaker_name, speaker_id, target_id,
                       text, procedural)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""", batch)
    conn.commit()
    logger.info("Interjections: %d in %d sitting%s (%d attributed to a person, "
                "%.1f%%)", total, len(sids), "" if len(sids) == 1 else "s",
                attributed, 100.0 * attributed / total if total else 0.0)
    return total


# ---------------------------------------------------------------------------
# Per-speech readability + lexical diversity (READ-1..7)
# ---------------------------------------------------------------------------

# Column order of a cached metrics row. Stored positionally (a list per speech)
# rather than as a dict: the cache holds one entry per measurable speech in the
# corpus, and eleven repeated key names per row would dominate the file.
_METRIC_FIELDS = ("lix", "rix", "words", "sentences", "long_words",
                  "avg_sentence", "long_share", "ttr", "mattr", "types", "tokens")


def _speech_metrics_cache_path(cache_dir: Path) -> Path:
    return Path(cache_dir) / "speech-metrics-cache.json"


def _ensure_speech_metrics_tables(conn: sqlite3.Connection) -> None:
    """Create the metrics tables in place if they are missing, so the feature also
    lands on an existing DB through the incremental ``--update`` path rather than
    only on a full rebuild (cf. ``_ensure_entity_tables``)."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS speech_metrics (
            speech_id    TEXT PRIMARY KEY REFERENCES speech(uid),
            session_id   TEXT NOT NULL REFERENCES session(id),
            lix          REAL,
            rix          REAL,
            words        INTEGER,
            sentences    INTEGER,
            long_words   INTEGER,
            avg_sentence REAL,
            long_share   REAL,
            ttr          REAL,
            mattr        REAL,
            types        INTEGER,
            tokens       INTEGER,
            lemma_model  TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_speech_metrics_session
            ON speech_metrics(session_id);
        CREATE TABLE IF NOT EXISTS metric_distribution (
            metric TEXT NOT NULL,
            q      INTEGER NOT NULL,
            value  REAL NOT NULL,
            n      INTEGER,
            PRIMARY KEY (metric, q)
        ) WITHOUT ROWID;
    """)


def _lemma_backend(model: str, *, modal_ok: bool) -> str | None:
    """How this model's lemmas can be produced: ``"modal"``, ``"local"`` or
    ``None`` (no lemmatizer reachable → readability only, READ-4). Same precedence
    as the other NLP passes: an explicit Modal backend beats a locally installed
    model, and a cycle outside the Modal budget scope may not use Modal at all."""
    if _nlp_backend(model, modal_ok=modal_ok) == "modal":
        return "modal"
    return "local" if nlp.available(model) else None


def _metrics_row(read: dict, lemmas: list[str] | None) -> list:
    """One speech's cached metrics row, from its already-computed readability dict
    and (optionally) its lemma stream.

    The two halves come from deliberately different inputs — LIX from the
    transcript's surface text, diversity from the lemma stream — because saphes'
    contract is that feeding one stream to both silently corrupts one of them (see
    ``app/readability.py``)."""
    div = readability.diversity(lemmas) if lemmas else None
    merged = {**read, **(div or {})}
    return [merged.get(f) for f in _METRIC_FIELDS]


def rebuild_speech_metrics(conn: sqlite3.Connection,
                           cache_dir: str | Path | None = None,
                           only_sessions: set[str] | None = None,
                           lemmas: bool = True) -> None:
    """Precompute per-speech readability + lexical diversity into ``speech_metrics``
    (READ-1..7), then refresh the corpus-relative band cut points.

    Two metrics from **saphes**, over the *substantive* speeches only (procedural
    chairing speeches are excluded exactly as they are from the statistics and the
    word cloud — STAT-1):

    * **LIX/RIX** needs no model. It is computed from the transcript's own
      sentences, with the speaker attribution and the stenographer's stage
      directions stripped (``readability.spoken_sentences``), so it always lands —
      even on a bare host with no HuSpaCy at all.
    * **TTR/MATTR** needs *lemmas*, which needs the model. Sittings whose
      lemmatizer is unreachable get their readability row anyway, with the
      diversity columns left NULL and ``lemma_model`` NULL to say so; they are
      **never** approximated from surface forms, which in Hungarian would measure
      morphology instead of vocabulary.

    Cached on disk (``speech-metrics-cache.json`` in ``cache_dir``) exactly like
    the word cloud and the entity pass: per sitting, keyed by a fingerprint of its
    text *and* the method (saphes version, threshold, length policy, MATTR window,
    lemma model), so a rebuild only re-measures sittings whose transcript actually
    changed — and a readability-only entry is not mistaken for a complete one once
    a lemmatizer becomes available. A complete cached entry is likewise never
    downgraded to a readability-only one when the model goes away
    (``_richer_metrics_hit``).

    ``only_sessions`` scopes the pass to those ids (the ``--update`` path); the
    distribution is always recomputed over the whole table, since one new sitting
    still shifts the corpus it is banded against. ``lemmas=False`` forces the
    readability-only path (what ``--skip-wordcloud`` asks for: no neural pass, but
    the cheap half still lands), without downgrading sittings that already have
    complete measurements.
    """
    if not settings.speech_metrics:
        return
    _ensure_speech_metrics_tables(conn)
    plan = _session_plan(conn)
    # (model, modal_ok) → (lemma mode | None, method tag)
    resolved: dict[tuple[str, bool], tuple[str | None, str]] = {}

    def _resolve(model: str, modal_ok: bool) -> tuple[str | None, str]:
        if (model, modal_ok) not in resolved:
            mode = _lemma_backend(model, modal_ok=modal_ok) if lemmas else None
            if mode is None:
                logger.info("speech metrics: no lemmatizer for model %s%s — "
                            "readability only, no lexical diversity", model,
                            "" if modal_ok else " (cycle outside the Modal scope)")
            method = readability.method_tag(model if mode else None)
            resolved[(model, modal_ok)] = (mode, method)
        return resolved[(model, modal_ok)]

    cache_path = _speech_metrics_cache_path(cache_dir) if cache_dir else None
    cache: dict = {"sessions": {}}
    if cache_path and cache_path.exists():
        try:
            loaded = json.loads(cache_path.read_text())
            if isinstance(loaded.get("sessions"), dict):
                cache["sessions"] = loaded["sessions"]
        except (OSError, ValueError):
            logger.warning("Could not read speech-metrics cache %s; recomputing",
                           cache_path)

    def _flush():
        if cache_path:
            try:
                cache_path.write_text(json.dumps(cache, ensure_ascii=False))
            except OSError as exc:
                logger.warning("Could not write speech-metrics cache %s (%s)",
                               cache_path, exc)

    sids = [r[0] for r in conn.execute("SELECT id FROM session ORDER BY id DESC")]
    if only_sessions is not None:
        sids = [sid for sid in sids if sid in only_sessions]

    def _fetch(sid) -> list[tuple[str, list[tuple[int, str]]]]:
        """The sitting's substantive speeches as ``(uid, [(sentence_id, text), …])``,
        in a deterministic order so a cached fingerprint keeps matching.

        The sentence ids are carried so this pass can look its lemmas up in the
        shared store, which the word-cloud pass fills sentence-by-sentence
        (``app.lemma_cache``). They are not part of any fingerprint computed here,
        so the existing metrics cache is unaffected."""
        rows = conn.execute(
            "SELECT sp.uid, se.id, se.text FROM sentence se "
            "JOIN speech sp ON sp.uid = se.speech_id "
            "WHERE sp.session_id = ? AND sp.procedural = 0 AND se.text IS NOT NULL "
            "ORDER BY sp.speech_index, se.id", (sid,)).fetchall()
        speeches: list[tuple[str, list[tuple[int, str]]]] = []
        for uid, sentence_id, text in rows:
            if not speeches or speeches[-1][0] != uid:
                speeches.append((uid, []))
            speeches[-1][1].append((sentence_id, text))
        return speeches

    def _flat(speeches) -> list[str]:
        """Every sentence of the sitting, in order — what the fingerprint covers,
        so a change anywhere in the day's text invalidates its entry."""
        return [t for (_uid, pairs) in speeches for (_i, t) in pairs]

    def _rows(speeches) -> list[tuple[int, str]]:
        """The sitting's ``(sentence_id, text)`` rows — the key the shared lemma
        store is addressed by. Deliberately the *whole* non-procedural set, not the
        measurable subset, so this pass and the word-cloud pass derive the same
        fingerprint for the same sitting."""
        return [pair for (_uid, pairs) in speeches for pair in pairs]

    def _measurable(speeches) -> list[tuple[str, list[tuple[int, str]], dict]]:
        """The speeches that clear the length floor, with their readability already
        computed: ``(uid, [(sentence_id, sentence), …], readability)``.

        Filtering here — before the lemma pass rather than after it — is what keeps
        the neural half honest about its cost. Roughly half of a sitting's
        substantive speeches are one- or two-sentence contributions that will never
        be scored, and lemmatizing them would burn model time (and, on Modal,
        metered credit) to produce a row that is then discarded. (By *sentence*
        count the saving is small — long speeches hold almost all the sentences —
        which is why the shared store, not this filter, is what actually removes
        the duplicated work.)"""
        out = []
        for uid, pairs in speeches:
            read = readability.readability([t for (_i, t) in pairs])
            if read is not None:
                out.append((uid, pairs, read))
        return out

    def _lemma_texts(measurable) -> list[str]:
        """The sentences the lemma stream is built from — the **raw** transcript
        rows, not ``readability.spoken_sentences``' cleaned ones.

        This is a known asymmetry with the readability half, which strips the
        speaker attribution and the stenographer's stage directions first (READ-5):
        the diversity half therefore counts "(Taps a kormánypárti oldalon.)" as
        vocabulary. It predates the shared store — this pass always fed raw rows —
        but the store now makes it structural, because cleaning happens *inside*
        sentences and the shared streams are keyed by whole sentence, so cleaned
        lemmas could not be recovered from them and could not be shared with the
        word cloud (which counts raw text) at all. Fixing it means choosing: strip
        for both passes, or keep two streams and give up the sharing. Nothing has
        shipped wrong yet — no stored measurement carries MATTR."""
        return [t for (_uid, pairs, _read) in measurable for (_i, t) in pairs]

    def _lemma_ids(measurable) -> list[int]:
        """Sentence ids in the same order as :func:`_lemma_texts`, so a stream
        fetched from the shared store lines up with the sentences it describes."""
        return [i for (_uid, pairs, _read) in measurable for (i, _t) in pairs]

    def _richer_metrics_hit(entry, model: str, speeches) -> bool:
        """Whether ``entry`` already holds a *complete* (lemma-backed) measurement
        of this exact, unchanged text — which the lemma-less run we are about to do
        could only make worse. Mirrors ``_richer_cache_hit`` on the word-cloud side:
        a sitting that temporarily loses its model must keep the diversity numbers
        it has instead of having them nulled out on the next rebuild."""
        if not entry or not entry.get("model") or entry.get("model") == "none":
            return False
        method = entry.get("method") or readability.method_tag(model)
        return entry.get("fp") == _session_fingerprint(method, _flat(speeches))

    def _write(sid, metrics: dict, lemma_model: str | None):
        if not metrics:
            return
        conn.executemany(
            "INSERT OR REPLACE INTO speech_metrics(speech_id, session_id, "
            + ", ".join(_METRIC_FIELDS) + ", lemma_model) VALUES (?, ?, "
            + ", ".join("?" * len(_METRIC_FIELDS)) + ", ?)",
            [(uid, sid, *row, lemma_model) for uid, row in metrics.items()])

    # Classify first, write second — so a sitting we end up not recomputing keeps
    # the rows it already has rather than being cleared and left empty.
    reuse: list[str] = []
    # (model, modal_ok) → [(sid, fp, measurable speeches)]
    misses_by: dict[tuple[str, bool], list] = {}
    for sid in sids:
        model, modal_ok = plan.get(sid, (settings.huspacy_model, True))
        mode, method = _resolve(model, modal_ok)
        speeches = _fetch(sid)
        fp = _session_fingerprint(method, _flat(speeches))
        entry = cache["sessions"].get(sid)
        if entry and entry.get("fp") == fp:
            reuse.append(sid)
        elif mode is None and _richer_metrics_hit(entry, model, speeches):
            reuse.append(sid)
        else:
            misses_by.setdefault((model, modal_ok), []).append(
                (sid, fp, _rows(speeches), _measurable(speeches)))

    if only_sessions is None:
        conn.execute("DELETE FROM speech_metrics")
    else:
        conn.executemany("DELETE FROM speech_metrics WHERE session_id = ?",
                         [(s,) for s in sids])

    processed = 0
    measured = 0
    diverse = 0                              # sittings that also got TTR/MATTR
    from_cache = 0                           # served from the shared lemma store

    for sid in reuse:
        entry = cache["sessions"][sid]
        model = entry.get("model")
        model = None if model in (None, "none") else model
        _write(sid, entry.get("metrics") or {}, model)
        measured += len(entry.get("metrics") or {})
        if model:
            diverse += 1

    def _emit(sid, fp, metrics, lemma_model, method):
        nonlocal processed, measured, diverse
        cache["sessions"][sid] = {"fp": fp, "metrics": metrics,
                                  "model": lemma_model or "none", "method": method}
        _write(sid, metrics, lemma_model)
        processed += 1
        measured += len(metrics)
        if lemma_model:
            diverse += 1
        if processed % 25 == 0:
            conn.commit()
            _flush()
            logger.info("speech metrics progress: %d sittings measured", processed)

    def _measure(measurable, per_sentence_lemmas) -> dict:
        """``{uid: row}`` for one sitting. ``per_sentence_lemmas`` is one lemma list
        per sentence of ``_lemma_texts(measurable)`` (or ``None`` on the
        readability-only path); it is re-grouped here into the per-speech streams
        MATTR slides its window over."""
        out, at = {}, 0
        for uid, pairs, read in measurable:
            lemmas = None
            if per_sentence_lemmas is not None:
                lemmas = [lem for per_sent in per_sentence_lemmas[at:at + len(pairs)]
                          for lem in per_sent]
            at += len(pairs)
            out[uid] = _metrics_row(read, lemmas)
        return out

    def _shared_lemmas(sid, rows, meas, model):
        """This sitting's measurable lemma streams from the shared store, or None.

        The word-cloud pass lemmatized the very same sentences earlier in this
        build (98.7 % overlap) and kept the streams; reading them back is what
        spares this pass a second full lemmatization — on Modal, a second bill.
        A partial entry (any measurable sentence missing) is refused outright
        rather than half-used: a speech measured on some of its sentences would be
        a wrong MATTR wearing a right one's name."""
        if cache_dir is None or not lemma_cache.enabled():
            return None
        stored = lemma_cache.get(
            cache_dir, sid,
            lemma_cache.fingerprint(lemma_cache.method_tag(model), rows))
        if stored is None:
            return None
        streams = []
        for sentence_id in _lemma_ids(meas):
            stream = stored.get(sentence_id)
            if stream is None:
                return None
            streams.append(stream)
        return streams

    def _keep_lemmas(sid, rows, meas, streams, model):
        """Fill the shared store from this pass, for the features that come next.

        This pass only lemmatizes its *measurable* subset, so the entry it writes
        usually covers most of a sitting rather than all of it (98.7 % of sentences,
        but rarely every one). It is stored anyway: coverage is simply which
        sentence ids the map holds, and a reader that needs one it lacks falls back
        to computing — the same outcome as no entry at all, so a partial entry can
        only help. Concretely it makes a repeated ``--remeasure-speeches`` free,
        where before the second run paid the model again. A later word-cloud pass
        over the same sitting overwrites it with full coverage.

        Alignment is still enforced: streams are positional over the measurable
        sentences, and mapping them onto the wrong ids would be silently wrong."""
        if cache_dir is None or not lemma_cache.enabled() or streams is None:
            return
        ids = _lemma_ids(meas)
        if len(streams) != len(ids):
            logger.warning("lemma cache: %s produced %d streams for %d measurable "
                           "sentences; not caching", sid, len(streams), len(ids))
            return
        method = lemma_cache.method_tag(model)
        lemma_cache.put(cache_dir, sid,
                        lemma_cache.fingerprint(method, rows),
                        dict(zip(ids, streams)), model=model, method=method)

    try:
        for (model, modal_ok), misses in misses_by.items():
            mode, method = _resolve(model, modal_ok)
            # A sitting with nothing measurable (all procedural, or every speech
            # under the floor) still gets a cache entry — so it is not reclassified
            # as a miss on every future run — but never a model call: dispatching an
            # empty batch to Modal would pay the round trip for no rows.
            empty = [m for m in misses if not m[3]]
            misses = [m for m in misses if m[3]]
            for (sid, fp, _rows_, _meas) in empty:
                _emit(sid, fp, {}, None, method)
            # Sittings the word-cloud pass already lemmatized: measured here without
            # loading a model or dispatching anything. Only attempted when a
            # lemmatizer was resolvable anyway, so `method` stays exactly the tag
            # this sitting would have carried had it been computed here.
            if mode is not None:
                pending = []
                for (sid, fp, rows, meas) in misses:
                    shared = _shared_lemmas(sid, rows, meas, model)
                    if shared is None:
                        pending.append((sid, fp, rows, meas))
                    else:
                        _emit(sid, fp, _measure(meas, shared), model, method)
                        from_cache += 1
                misses = pending
            if mode == "modal":
                packed = [(sid, fp, _lemma_texts(meas))
                          for (sid, fp, _rows_, meas) in misses]
                by_sid = {sid: (rows, meas) for (sid, _fp, rows, meas) in misses}
                for sid, fp, lemmas in nlp_modal.extract_lemmas(
                        packed, app_name=_modal_app_for(model)):
                    rows, meas = by_sid[sid]
                    _keep_lemmas(sid, rows, meas, lemmas, model)
                    _emit(sid, fp, _measure(meas, lemmas), model, method)
            elif mode == "local":
                for (sid, fp, rows, meas) in misses:
                    lemmas = list(nlp.lemma_streams(_lemma_texts(meas), model=model))
                    _keep_lemmas(sid, rows, meas, lemmas, model)
                    _emit(sid, fp, _measure(meas, lemmas), model, method)
            else:
                for (sid, fp, _rows_, meas) in misses:
                    _emit(sid, fp, _measure(meas, None), None, method)
    except Exception as exc:  # enrichment must never break the build (SCR-5)
        # Same contract as the word cloud and the entity pass: the transcript is
        # the product, the metrics are enrichment. A backend dying mid-pass keeps
        # what was measured instead of failing the whole load.
        logger.warning("speech metrics aborted (%s); keeping what was measured", exc)

    conn.commit()
    _flush()
    rebuild_metric_distribution(conn)
    logger.info("speech metrics: %d sittings (%d measured, %d cached), %d speeches "
                "scored, %d sittings with lexical diversity (%d of them lemmatized "
                "by the word-cloud pass, no model call here)",
                len(sids), processed, len(reuse), measured, diverse, from_cache)


def rebuild_metric_distribution(conn: sqlite3.Connection) -> None:
    """Refresh the corpus-relative cut points the UI bands a speech against (READ-6).

    Björnsson's absolute difficulty labels do not survive the Hungarian long-word
    threshold (saphes returns ``band = None`` off threshold 6 rather than mislabel
    the number), so a speech is placed against the distribution of every measured
    speech instead. Computed over the WHOLE table — one new sitting still shifts
    the corpus its neighbours are compared to — but that is a single ordered scan
    of a column, so it stays cheap on an incremental update.
    """
    conn.execute("DELETE FROM metric_distribution")
    for metric in ("lix", "mattr"):
        values = [v for (v,) in conn.execute(
            f"SELECT {metric} FROM speech_metrics WHERE {metric} IS NOT NULL")]
        cuts = readability.quantiles(values)
        if not cuts:
            continue
        conn.executemany(
            "INSERT INTO metric_distribution(metric, q, value, n) VALUES (?,?,?,?)",
            [(metric, q, v, len(values)) for q, v in sorted(cuts.items())])
    conn.commit()


# ---------------------------------------------------------------------------
# CAP policy topics, per paragraph (TOPIC-1..7)
# ---------------------------------------------------------------------------

def _parlacap_cache_path(cache_dir: Path) -> Path:
    return Path(cache_dir) / "parlacap-cache.json"


def _ensure_speech_topic_tables(conn: sqlite3.Connection) -> None:
    """Create the topic table in place if missing, so the feature also lands
    through the incremental ``--update`` path (cf. ``_ensure_speech_metrics_tables``)."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS speech_topic (
            speech_id    TEXT NOT NULL,
            block        INTEGER NOT NULL,
            paragraph    INTEGER,
            session_id   TEXT NOT NULL,
            label        TEXT NOT NULL,
            score        REAL NOT NULL,
            runner_up    TEXT,
            runner_score REAL,
            words        INTEGER NOT NULL,
            PRIMARY KEY (speech_id, block)
        ) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS idx_speech_topic_session
            ON speech_topic(session_id);
        CREATE INDEX IF NOT EXISTS idx_speech_topic_label
            ON speech_topic(label);
    """)


def _speech_blocks(conn: sqlite3.Connection, sid: str) -> list[tuple[str, int, int, str]]:
    """A sitting's non-procedural speeches as classification blocks:
    ``(speech_uid, block_ordinal, first_paragraph, text)``.

    Two things happen here that the raw rows do not give us:

    * **Cleaning.** ``readability.spoken_sentences`` is applied per *speech*, not
      per block, because it strips the speaker attribution from the speech's first
      sentence and carries an open parenthesis across sentence boundaries — a stage
      direction routinely spans several. Splitting first would leave the
      attribution in block 0 and let a straddling "(Taps.)" leak into the next
      block as speech.
    * **Block assembly.** ``parlacap.build_blocks`` decides where the units are;
      ``sentence.paragraph`` is only a hint, because it means a different thing in
      each electoral cycle (see that function). NULL — every row of cycle 41 — is
      passed through as paragraph 0, which is the schema's "render as one block"
      contract, and the word budget then splits it.

    Order is deterministic (speech, then sentence id) so the fingerprint over this
    text keeps matching across runs.
    """
    rows = conn.execute(
        "SELECT sp.uid, se.paragraph, se.text FROM sentence se "
        "JOIN speech sp ON sp.uid = se.speech_id "
        "WHERE sp.session_id = ? AND sp.procedural = 0 AND se.text IS NOT NULL "
        "ORDER BY sp.speech_index, se.id", (sid,)).fetchall()

    by_speech: list[tuple[str, list[tuple[int, str]]]] = []
    for uid, para, text in rows:
        if not by_speech or by_speech[-1][0] != uid:
            by_speech.append((uid, []))
        by_speech[-1][1].append((para if para is not None else 0, text))

    out: list[tuple[str, int, int, str]] = []
    for uid, pairs in by_speech:
        cleaned = readability.spoken_sentences([t for (_p, t) in pairs])
        sentences = [(para, text) for (para, _raw), text in zip(pairs, cleaned) if text]
        for ordinal, first_para, text in parlacap.build_blocks(sentences):
            if text:
                out.append((uid, ordinal, first_para, text))
    return out


def rebuild_speech_topics(conn: sqlite3.Connection,
                          cache_dir: str | Path | None = None,
                          only_sessions: set[str] | None = None) -> None:
    """Classify speeches into CAP major topics, block by block, into
    ``speech_topic`` (TOPIC-1..7). See ``app/parlacap.py`` for what the model is,
    and ``parlacap.build_blocks`` for why the unit is a paragraph-sized block
    rather than the transcript's own paragraph.

    Nothing here applies the confidence threshold: predictions are stored raw and
    the cut is made on read, so retuning it needs neither this pass nor a rebuild.

    Cached on disk (``parlacap-cache.json``) per sitting, keyed by a fingerprint of
    its text and the method — the same contract as the word cloud and the speech
    metrics. The cache is the *deliverable* of this pass, not an optimization:
    classification wants a GPU and the web server has none, so the intended
    workflow is to run this where the card is and ship the JSON (DEPLOYMENT.md).
    A host that misses the cache with no usable model logs and leaves those
    sittings unlabelled rather than failing the build — degrading exactly like the
    HuSpaCy passes, since a missing topic hides a badge while a failed build takes
    the site down.
    """
    if not settings.parlacap:
        return
    _ensure_speech_topic_tables(conn)

    method = parlacap.method_tag()
    cache_path = _parlacap_cache_path(cache_dir) if cache_dir else None
    cache: dict = {"sessions": {}}
    if cache_path and cache_path.exists():
        try:
            loaded = json.loads(cache_path.read_text())
            if isinstance(loaded.get("sessions"), dict):
                cache["sessions"] = loaded["sessions"]
            # Carry every other key through untouched. The iromány pass
            # (`rebuild_bill_topics`) keeps its half of this same file under
            # "bills", and the two run independently — a speech-only run that
            # rewrote the file without them would silently delete the document
            # topics from the artefact that gets shipped to the server.
            for key, value in loaded.items():
                cache.setdefault(key, value)
        except (OSError, ValueError):
            logger.warning("Could not read ParlaCAP cache %s; recomputing", cache_path)

    def _flush():
        if cache_path:
            try:
                cache_path.write_text(json.dumps(cache, ensure_ascii=False))
            except OSError as exc:
                logger.warning("Could not write ParlaCAP cache %s (%s)",
                               cache_path, exc)

    sids = [r[0] for r in conn.execute("SELECT id FROM session ORDER BY id DESC")]
    if only_sessions is not None:
        sids = [sid for sid in sids if sid in only_sessions]

    def _write(sid: str, entries: list) -> None:
        """Expand a cache entry's positional rows into ``speech_topic``.

        Rows are stored as ``[uid, block, paragraph, label_idx, score, runner_idx,
        runner_score, words]`` — label *indices* against ``parlacap.LABELS``, which
        is what keeps a corpus-sized cache at tens of megabytes instead of hundreds,
        and is why that tuple is pinned and verified against the model."""
        if not entries:
            return
        conn.executemany(
            "INSERT OR REPLACE INTO speech_topic(speech_id, block, paragraph, "
            "session_id, label, score, runner_up, runner_score, words) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            [(uid, blk, para, sid, parlacap.LABELS[lab], score,
              parlacap.LABELS[ru] if ru is not None else None, rus, words)
             for (uid, blk, para, lab, score, ru, rus, words) in entries])

    # Which sittings may go to a metered GPU at all (PARLAMONITOR_MODAL_CYCLES,
    # default `latest`). Same guard the HuSpaCy passes use, and it matters more
    # here: the archive is 600k blocks, so without it a single backfill on a
    # server would try to buy the whole corpus.
    rows = conn.execute("SELECT id, period_number FROM session").fetchall()
    latest = max((p for _sid, p in rows if p is not None), default=None)
    modal_ok = {sid: settings.modal_cycle_allowed(p, latest) for sid, p in rows}

    # Decide reuse before writing anything, so a sitting we end up not
    # reclassifying keeps the rows it has rather than being cleared and left empty.
    reuse: list[str] = []
    misses: list[tuple[str, str, list]] = []
    for sid in sids:
        blocks = _speech_blocks(conn, sid)
        fp = _session_fingerprint(method, [t for (_u, _b, _p, t) in blocks])
        entry = cache["sessions"].get(sid)
        if entry and entry.get("fp") == fp:
            reuse.append(sid)
        else:
            misses.append((sid, fp, blocks))

    if only_sessions is None:
        conn.execute("DELETE FROM speech_topic")
    else:
        conn.executemany("DELETE FROM speech_topic WHERE session_id = ?",
                         [(s,) for s in sids])

    labelled = 0
    for sid in reuse:
        entries = cache["sessions"][sid].get("rows") or []
        _write(sid, entries)
        labelled += len(entries)

    def _entries_for(blocks, preds) -> list:
        return [[uid, blk, para, pred[0], pred[1], pred[2], pred[3],
                 parlacap.word_count(text)]
                for (uid, blk, para, text), pred in zip(blocks, preds)
                if pred is not None]

    processed = 0

    def _store(sid, fp, blocks, preds):
        """Cache and write one sitting's predictions.

        A sitting with nothing classifiable still gets an entry, so it is not
        rediscovered as a miss (and re-dispatched) on every future run."""
        nonlocal labelled, processed
        entries = _entries_for(blocks, preds)
        cache["sessions"][sid] = {"fp": fp, "method": method, "rows": entries}
        _write(sid, entries)
        labelled += len(entries)
        processed += 1
        if processed % 25 == 0:
            conn.commit()
            _flush()
            logger.info("ParlaCAP progress: %d/%d sittings classified",
                        processed, len(misses))

    # Split the misses by which backend may serve them, so one run can send this
    # week's sittings to Modal while leaving an out-of-scope archive sitting
    # unlabelled — rather than the whole run taking the lowest common backend.
    by_backend: dict[str | None, list] = {}
    for miss in misses:
        by_backend.setdefault(
            parlacap.backend(modal_ok=modal_ok.get(miss[0], True)), []).append(miss)

    unreachable = by_backend.pop(None, [])
    if unreachable:
        logger.warning(
            "ParlaCAP: %d sitting(s) miss the cache and cannot be classified here "
            "(no Modal deployment reachable for their cycle and no local "
            "torch/transformers) — leaving them unlabelled. Classify on a GPU host "
            "and copy %s across.",
            len(unreachable), _parlacap_cache_path(Path(cache_dir or ".")).name)

    for name, group in by_backend.items():
        if name == "modal":
            from . import parlacap_modal
            blocks_by = {sid: blocks for (sid, _fp, blocks) in group}
            try:
                for sid, fp, preds in parlacap_modal.classify(
                        [(sid, fp, [t for (_u, _b, _p, t) in blocks])
                         for (sid, fp, blocks) in group]):
                    _store(sid, fp, blocks_by[sid], preds)
            except Exception as exc:
                # Never fatal: a Modal outage, an expired token or a service on the
                # wrong method must cost this build its *new* topics, not the build.
                logger.warning("ParlaCAP: Modal classification failed (%s) — "
                               "%d sitting(s) left unlabelled", exc, len(group))
            continue
        for sid, fp, blocks in group:
            _store(sid, fp, blocks, parlacap.classify(
                [t for (_u, _b, _p, t) in blocks]))

    conn.commit()
    _flush()
    logger.info("ParlaCAP topics: %d sittings (%d classified, %d cached), "
                "%d blocks labelled", len(sids), processed, len(reuse), labelled)


# ---------------------------------------------------------------------------
# CAP topics for irományok (TOPIC-8)
# ---------------------------------------------------------------------------

def _ensure_bill_topic_tables(conn: sqlite3.Connection) -> None:
    """Create the iromány topic table in place if missing, so the feature also
    lands through the incremental ``--update`` path (cf. the speech counterpart)."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS bill_topic (
            bill_id      TEXT NOT NULL,
            block        INTEGER NOT NULL,
            paragraph    INTEGER,
            period_number INTEGER,
            label        TEXT NOT NULL,
            score        REAL NOT NULL,
            runner_up    TEXT,
            runner_score REAL,
            words        INTEGER NOT NULL,
            PRIMARY KEY (bill_id, block)
        ) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS idx_bill_topic_period ON bill_topic(period_number);
        CREATE INDEX IF NOT EXISTS idx_bill_topic_label ON bill_topic(label);
    """)


_TEXT_DECODERS = {".xz": lzma.decompress, ".gz": gzip.decompress}


def _documents_root(documents_dir: str | Path | None,
                    data_dir: str | Path | None = None) -> Path | None:
    """Where the scraper's mirrored document text lives, or ``None``.

    ``PARLAMONITOR_DOCUMENTS_DIR`` wins; otherwise it is ``documents/`` under the
    loader's data directory, which is where the scraper writes it (DOC-1). A
    server that was never given the mirror simply has neither, which is the
    ordinary production case — the pass then replays the shipped cache."""
    for candidate in (documents_dir, settings.documents_dir,
                      (Path(data_dir) / "documents") if data_dir else None):
        if candidate:
            p = Path(candidate)
            if p.is_dir():
                return p
    return None


def _document_texts(root: Path | None, urls: set[str]) -> dict[str, str]:
    """``{document url: extracted text}`` for the URLs we were asked about.

    Reads every cycle's ``index.json`` in the mirror and pulls back the text of
    the entries whose ``url`` a bill links to. Keyed on the URL rather than on the
    manifest's ``billId`` so the join is to *the document this iromány links to*,
    which is what the bill row actually records — and so a manifest written by a
    different scrape still lines up.

    A document that is missing, unreadable, or was stored without text (an
    image-only scan) is simply absent from the result: the iromány then has no
    text to classify, which is not an error."""
    out: dict[str, str] = {}
    if root is None or not urls:
        return out
    for index_path in sorted(root.glob("*/index.json")):
        try:
            manifest = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("Document index %s unreadable (%s); skipping",
                           index_path, exc)
            continue
        base = index_path.parent
        for entry in manifest.get("documents") or []:
            url, rel = entry.get("url"), entry.get("textFile")
            if not url or not rel or url not in urls or url in out:
                continue
            f = base / rel
            try:
                raw = f.read_bytes()
            except OSError:
                continue
            decode = _TEXT_DECODERS.get(f.suffix, lambda b: b)
            try:
                out[url] = decode(raw).decode("utf-8", "replace")
            except (lzma.LZMAError, OSError, ValueError) as exc:
                logger.warning("Could not read document text %s (%s)", f, exc)
    return out


def rebuild_bill_topics(conn: sqlite3.Connection,
                        cache_dir: str | Path | None = None,
                        documents_dir: str | Path | None = None,
                        data_dir: str | Path | None = None,
                        only_periods: set[int] | None = None) -> None:
    """Classify irományok into CAP major topics, block by block, into
    ``bill_topic`` (TOPIC-8) — the document counterpart of
    :func:`rebuild_speech_topics`, sharing its model, its cache file, its
    threshold-on-read contract and its refusal to guess.

    What differs is the **input**. A speech is in the DB; an iromány's text is
    not — the registry only ever held a *link* to the PDF, so this pass reads the
    text the scraper's optional ``documents`` stage mirrored and extracted
    (DOC-1). Which gives three states, all of them normal:

    * **mirror present** (a dev or analysis host): the text is fingerprinted and
      anything new or changed is classified.
    * **mirror absent, cache present** (the production server): there is no text
      to fingerprint, so each iromány's cached rows are **replayed as they
      stand**. This is the whole delivery story — classify where the documents
      and the GPU are, ship ``parlacap-cache.json``, replay it on a server that
      has neither. The entry cannot be verified there, which is precisely why the
      cache is a trusted build artefact rather than an optimisation.
    * **neither**: nothing is written and no badge appears. Never an error.

    ``only_periods`` scopes the rebuild to some electoral cycles, leaving other
    cycles' rows untouched.
    """
    if not (settings.parlacap and settings.bill_topics):
        return
    _ensure_bill_topic_tables(conn)

    method = parlacap.document_method_tag()
    cache_path = _parlacap_cache_path(cache_dir) if cache_dir else None
    cache: dict = {"sessions": {}, "bills": {}}
    if cache_path and cache_path.exists():
        try:
            loaded = json.loads(cache_path.read_text())
            for key in ("sessions", "bills"):
                if isinstance(loaded.get(key), dict):
                    cache[key] = loaded[key]
            # Keys this loader does not know about must survive a rewrite: the
            # speech pass and this one share one file and take turns writing it.
            for key, value in loaded.items():
                cache.setdefault(key, value)
        except (OSError, ValueError):
            logger.warning("Could not read ParlaCAP cache %s; recomputing", cache_path)

    def _flush():
        if cache_path:
            try:
                cache_path.write_text(json.dumps(cache, ensure_ascii=False))
            except OSError as exc:
                logger.warning("Could not write ParlaCAP cache %s (%s)",
                               cache_path, exc)

    sql = ("SELECT id, period_number, text_url FROM bill "
           "WHERE text_url IS NOT NULL AND text_url <> ''")
    params: list = []
    if only_periods:
        sql += " AND period_number IN (" + ",".join("?" * len(only_periods)) + ")"
        params = sorted(only_periods)
    bills = conn.execute(sql, params).fetchall()
    if not bills:
        return

    root = _documents_root(documents_dir, data_dir)
    texts = _document_texts(root, {b[2] for b in bills})
    logger.info("ParlaCAP irományok: %d with a document link, %d with mirrored "
                "text%s", len(bills), len(texts),
                "" if root else " (no document mirror on this host — replaying cache)")

    latest = conn.execute("SELECT MAX(period_number) FROM bill").fetchone()[0]

    def _write(bill_id: str, period: int | None, entries: list) -> None:
        """Expand a cache entry's positional rows into ``bill_topic``.

        Rows are ``[block, paragraph, label_idx, score, runner_idx, runner_score,
        words]`` — label *indices* against ``parlacap.LABELS``, exactly as the
        speech cache stores them and for the same reason."""
        if not entries:
            return
        conn.executemany(
            "INSERT OR REPLACE INTO bill_topic(bill_id, block, paragraph, "
            "period_number, label, score, runner_up, runner_score, words) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            [(bill_id, blk, para, period, parlacap.LABELS[lab], score,
              parlacap.LABELS[ru] if ru is not None else None, rus, words)
             for (blk, para, lab, score, ru, rus, words) in entries])

    # Decide reuse before deleting anything, so an iromány we end up not
    # reclassifying keeps the rows it has rather than being cleared and left empty.
    reuse: list[tuple[str, int | None]] = []
    replay: list[tuple[str, int | None]] = []
    misses: list[tuple[str, int | None, str, list]] = []
    untexted = stale = 0
    for bill_id, period, url in bills:
        entry = cache["bills"].get(bill_id)
        text = texts.get(url)
        if text is None:
            # No mirror here (or no text for this document). There is nothing to
            # fingerprint the cache against, so the one check still worth making
            # is the *method*: stored rows are label indices against
            # `parlacap.LABELS`, so replaying an entry produced by a different
            # model would not error anywhere — it would quietly relabel the
            # corpus. Same reasoning as the Modal method-tag check: refuse.
            if entry and entry.get("rows") is not None:
                if entry.get("method") in (None, method):
                    replay.append((bill_id, period))
                else:
                    stale += 1
            else:
                untexted += 1
            continue
        blocks = parlacap.build_text_blocks(text)
        fp = _session_fingerprint(method, [t for (_o, _p, t) in blocks])
        if entry and entry.get("fp") == fp:
            reuse.append((bill_id, period))
        else:
            misses.append((bill_id, period, fp, blocks))

    if only_periods:
        conn.executemany("DELETE FROM bill_topic WHERE period_number = ?",
                         [(p,) for p in sorted(only_periods)])
    else:
        conn.execute("DELETE FROM bill_topic")

    labelled = 0
    for bill_id, period in reuse + replay:
        entries = cache["bills"][bill_id].get("rows") or []
        _write(bill_id, period, entries)
        labelled += len(entries)

    processed = 0

    def _store(bill_id, period, fp, blocks, preds):
        """Cache and write one iromány's predictions.

        A document with nothing classifiable still gets an entry, so it is not
        rediscovered as a miss (and re-dispatched) on every future run."""
        nonlocal labelled, processed
        entries = [[blk, para, pred[0], pred[1], pred[2], pred[3],
                    parlacap.word_count(text)]
                   for (blk, para, text), pred in zip(blocks, preds)
                   if pred is not None]
        cache["bills"][bill_id] = {"fp": fp, "method": method, "rows": entries}
        _write(bill_id, period, entries)
        labelled += len(entries)
        processed += 1
        if processed % 50 == 0:
            conn.commit()
            _flush()
            logger.info("ParlaCAP irományok: %d/%d classified", processed, len(misses))

    # Split the misses by which backend may serve them, exactly as the speech pass
    # does, so this cycle's new irományok can go to Modal while an out-of-scope
    # archive cycle is left alone rather than dragging the run to a common backend.
    by_backend: dict[str | None, list] = {}
    for miss in misses:
        allowed = settings.modal_cycle_allowed(miss[1], latest)
        by_backend.setdefault(parlacap.backend(modal_ok=allowed), []).append(miss)

    unreachable = by_backend.pop(None, [])
    if unreachable:
        logger.warning(
            "ParlaCAP: %d iromány document(s) miss the cache and cannot be "
            "classified here (no Modal deployment reachable for their cycle and "
            "no local torch/transformers) — leaving them unlabelled.",
            len(unreachable))

    for name, group in by_backend.items():
        if name == "modal":
            from . import parlacap_modal
            meta = {bid: (period, blocks) for (bid, period, _fp, blocks) in group}
            try:
                for bid, fp, preds in parlacap_modal.classify(
                        [(bid, fp, [t for (_o, _p, t) in blocks])
                         for (bid, _period, fp, blocks) in group]):
                    period, blocks = meta[bid]
                    _store(bid, period, fp, blocks, preds)
            except Exception as exc:
                # Never fatal, for the same reason as the speech pass: an outage
                # costs this build its new topics, not the build.
                logger.warning("ParlaCAP: Modal classification of irományok "
                               "failed (%s) — %d left unlabelled", exc, len(group))
            continue
        for bid, period, fp, blocks in group:
            _store(bid, period, fp, blocks,
                   parlacap.classify([t for (_o, _p, t) in blocks]))

    conn.commit()
    _flush()
    if stale:
        logger.warning(
            "ParlaCAP: %d cached iromány prediction(s) were made by a different "
            "method than this host expects (%s) and there is no document text "
            "here to reclassify from — left unlabelled rather than replayed under "
            "the wrong labels. Re-run the pass where the document mirror is.",
            stale, method)
    logger.info("ParlaCAP iromány topics: %d classified, %d cached, %d replayed "
                "from cache without text, %d with no text at all; %d blocks "
                "labelled", processed, len(reuse), len(replay), untexted, labelled)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

# Writer processes currently holding the lock in THIS process, by resolved DB
# path → depth. flock is per open-file-description, so a nested acquire from the
# same process (update_database falling back to build_database) would deadlock
# against itself; count depth instead of re-locking.
_writer_lock_depth: dict[str, int] = {}


def _writer_lock_path(db_path: Path) -> Path:
    return db_path.with_name(db_path.name + ".loader.lock")


@contextlib.contextmanager
def _writer_lock(db_path: Path):
    """Serialize DB-writing loader runs across processes (ING-2).

    The loader is the only writer, but there can be several writer *processes*:
    ``./deploy.sh`` runs ``init`` (``ensure-db``) while the ``sync`` sidecar may
    be mid ``--update``, and both stage their output at the same
    ``<db>.building`` path — each clears that path when it starts, so whichever
    finishes second finds its own temp file gone and dies with ``FileNotFoundError``
    on the final rename, after doing all the work. A blocking lock beside the DB
    makes the second one wait for the first instead.

    Best-effort: if the lock file cannot be created (read-only dir, no fcntl) the
    run proceeds unlocked rather than failing — the lock is a safety net, not a
    correctness requirement for the single-writer case.
    """
    db_path = Path(db_path)
    key = str(db_path.resolve())
    if _writer_lock_depth.get(key):
        _writer_lock_depth[key] += 1
        try:
            yield
        finally:
            _writer_lock_depth[key] -= 1
        return

    fh = None
    if fcntl is not None:
        try:
            db_path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(_writer_lock_path(db_path), "a+")
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                logger.info("Another loader run holds %s — waiting for it to finish",
                            _writer_lock_path(db_path).name)
                fcntl.flock(fh, fcntl.LOCK_EX)
        except OSError as exc:
            logger.warning("Could not take the loader lock (%s); proceeding unlocked", exc)
            if fh is not None:
                fh.close()
                fh = None

    _writer_lock_depth[key] = 1
    try:
        yield
    finally:
        _writer_lock_depth.pop(key, None)
        if fh is not None:
            try:
                fcntl.flock(fh, fcntl.LOCK_UN)
            finally:
                fh.close()


# --- the Aktuális page: the sitting that is coming (NR-3) -------------------

def _ensure_agenda_doc_tables(conn: sqlite3.Connection) -> None:
    """Create the NR tables in place if missing, so an existing DB gains the
    module on the next load rather than needing a full rebuild (mirrors the
    other late-added modules)."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS agenda_doc (
            slug          TEXT PRIMARY KEY,
            kind          TEXT NOT NULL,
            url           TEXT NOT NULL,
            label         TEXT,
            grp           TEXT,
            ord           INTEGER NOT NULL DEFAULT 0,
            doc_date      TEXT,
            title         TEXT,
            first_date    TEXT,
            last_date     TEXT,
            extraordinary INTEGER NOT NULL DEFAULT 0,
            term_year     INTEGER,
            term_season   TEXT,
            status_label  TEXT,
            status_at     TEXT,
            item_count    INTEGER NOT NULL DEFAULT 0,
            fetched_at    TEXT,
            parse_error   TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_agenda_doc_kind ON agenda_doc(kind, ord);
        CREATE TABLE IF NOT EXISTS agenda_doc_day (
            doc_slug       TEXT NOT NULL REFERENCES agenda_doc(slug) ON DELETE CASCADE,
            ord            INTEGER NOT NULL,
            date           TEXT,
            weekday        TEXT,
            starts_at      TEXT,
            decisions_from TEXT,
            ends_note      TEXT,
            break_note     TEXT,
            PRIMARY KEY (doc_slug, ord)
        );
        CREATE TABLE IF NOT EXISTS agenda_doc_item (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_slug    TEXT NOT NULL REFERENCES agenda_doc(slug) ON DELETE CASCADE,
            day_ord     INTEGER NOT NULL,
            date        TEXT,
            ordinal     INTEGER,
            ref         TEXT,
            bill_code   TEXT,
            bill_id     TEXT REFERENCES bill(id),
            section     TEXT,
            title       TEXT,
            submitter   TEXT,
            stage       TEXT,
            time_window TEXT,
            flags       TEXT,
            notes       TEXT,
            detail      TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_agenda_doc_item_doc
            ON agenda_doc_item(doc_slug, day_ord, ordinal);
        CREATE INDEX IF NOT EXISTS idx_agenda_doc_item_bill
            ON agenda_doc_item(bill_id);
        CREATE TABLE IF NOT EXISTS agenda_meta (
            key   TEXT PRIMARY KEY,
            value TEXT
        );
        -- The lookup that turns a printed iromány number into a bill. Without
        -- it the relink below scans the whole registry once per agenda item.
        CREATE INDEX IF NOT EXISTS idx_bill_number ON bill(bill_number);
    """)
    conn.commit()


def _has_agenda_doc_tables(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agenda_doc_item'"
    ).fetchone() is not None


def _unlink_agenda_bills(conn: sqlite3.Connection, period) -> None:
    """Drop the order paper's links into a cycle whose bills are about to be
    replaced, so the replace is not blocked by them. :func:`_relink_agenda_bills`
    puts them back from the printed iromány number."""
    if not _has_agenda_doc_tables(conn):
        return
    conn.execute(
        "UPDATE agenda_doc_item SET bill_id = NULL WHERE bill_id IN "
        "(SELECT id FROM bill WHERE period_number IS ?)", (period,))


def _relink_agenda_bills(conn: sqlite3.Connection) -> None:
    """Re-resolve every order-paper item against the bill registry.

    The link is derived, not stored upstream: an order paper prints "T/438" and
    the registry is what turns that into a bill. So it is re-derived whenever
    either side moves — which also means an item announcing a bill that had not
    been registered yet when the napirend was parsed gains its link as soon as
    the iromány lands, with no re-scrape."""
    if not _has_agenda_doc_tables(conn):
        return
    conn.execute("""
        UPDATE agenda_doc_item
           SET bill_id = (SELECT b.id FROM bill b
                           WHERE b.bill_number = agenda_doc_item.bill_code
                           ORDER BY b.period_number DESC LIMIT 1)
         WHERE bill_code IS NOT NULL""")


def _load_aktualis_file(conn: sqlite3.Connection, data_dir: Path) -> int:
    """Load ``processed/aktualis.json`` if the scrape has produced one.

    Absent on a corpus scraped before this stage existed, which is not an error:
    the site then simply shows no upcoming sitting."""
    path = Path(data_dir) / "processed" / "aktualis.json"
    if not path.exists():
        logger.info("No aktualis.json in %s — skipping the upcoming agenda",
                    path.parent)
        return 0
    try:
        registry = json.loads(path.read_text())
    except ValueError as e:
        logger.warning("Could not parse %s (%s) — skipping", path, e)
        return 0
    return load_aktualis(conn, registry)


def load_aktualis(conn: sqlite3.Connection, registry: dict) -> int:
    """Load the Aktuális page's documents and the napirend parsed out of it.

    Replaces the whole set: the page states only the House's current position,
    and an order paper the House has withdrawn must disappear with it rather
    than linger as a sitting that is never going to happen (NR-3)."""
    _ensure_agenda_doc_tables(conn)
    data = registry.get("data") or {}
    meta = registry.get("meta") or {}
    documents = data.get("documents") or []
    agenda = data.get("agenda") or {}
    agenda_slug = agenda.get("slug")
    items = 0
    try:
        for table in ("agenda_doc_item", "agenda_doc_day", "agenda_doc", "agenda_meta"):
            conn.execute(f"DELETE FROM {table}")

        for ord_, doc in enumerate(documents):
            parsed = agenda if doc.get("slug") == agenda_slug else {}
            term = parsed.get("term") or {}
            conn.execute(
                """INSERT INTO agenda_doc(slug, kind, url, label, grp, ord, doc_date,
                       title, first_date, last_date, extraordinary, term_year,
                       term_season, status_label, status_at, item_count, fetched_at,
                       parse_error)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (doc.get("slug"), doc.get("kind") or "document", doc.get("url"),
                 doc.get("label"), doc.get("group"), ord_, doc.get("date"),
                 parsed.get("title"), parsed.get("firstDate"), parsed.get("lastDate"),
                 1 if parsed.get("extraordinary") else 0, term.get("year"),
                 term.get("season"), parsed.get("statusLabel"), parsed.get("statusAt"),
                 parsed.get("itemCount") or 0, parsed.get("fetchedAt"),
                 parsed.get("error")))

        for day_ord, day in enumerate(agenda.get("days") or []):
            conn.execute(
                """INSERT INTO agenda_doc_day(doc_slug, ord, date, weekday, starts_at,
                       decisions_from, ends_note, break_note)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (agenda_slug, day_ord, day.get("date"), day.get("weekday"),
                 day.get("startsAt"), ",".join(day.get("decisionsFrom") or []) or None,
                 day.get("endsNote"), day.get("breakNote")))
            for item in day.get("items") or []:
                code = item.get("billCode")
                conn.execute(
                    """INSERT INTO agenda_doc_item(doc_slug, day_ord, date, ordinal,
                           ref, bill_code, bill_id, section, title, submitter, stage,
                           time_window, flags, notes, detail)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (agenda_slug, day_ord, day.get("date"), item.get("ordinal"),
                     item.get("ref"), code, None,
                     item.get("section"), item.get("title"), item.get("submitter"),
                     item.get("stage"), item.get("timeWindow"),
                     ",".join(item.get("flags") or []) or None,
                     "\n".join(item.get("notes") or []) or None,
                     json.dumps(item["detail"], ensure_ascii=False)
                     if item.get("detail") else None))
                items += 1

        for key, value in (("house_committee", data.get("houseCommittee")),
                           ("page", {"url": meta.get("pageUrl"),
                                     "scrapedAt": meta.get("scrapedAt"),
                                     "agendaSlug": agenda_slug,
                                     "agendaError": meta.get("agendaError")})):
            if value:
                conn.execute("INSERT INTO agenda_meta(key, value) VALUES (?,?)",
                             (key, json.dumps(value, ensure_ascii=False)))
        # The bill links are derived from the printed iromány numbers, in one
        # indexed pass rather than by carrying the whole registry in memory.
        _relink_agenda_bills(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    logger.info("Loaded the Aktuális page (%d documents, %d agenda items)",
                len(documents), items)
    return items


# ---------------------------------------------------------------------------
# Asset declarations from the EVNYR system (REP-18)
# ---------------------------------------------------------------------------

def _ensure_asset_declaration_table(conn: sqlite3.Connection) -> None:
    """Create ``asset_declaration`` on a pre-existing DB (REP-18), so the
    declarations land on an already-built deployment through the incremental
    update alone (dropping in ``asset-declarations.json``). A no-op on a fresh
    DB."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS asset_declaration (
            declaration_id   TEXT PRIMARY KEY,
            person_id        TEXT REFERENCES person(person_id),
            name             TEXT NOT NULL,
            organisation     TEXT,
            office           TEXT,
            declaration_type TEXT,
            finalized_at     TEXT,
            modified_at      TEXT,
            schema_version   TEXT,
            url              TEXT NOT NULL,
            pdf_url          TEXT,
            content_json     TEXT,
            snapshot_at      TEXT,
            assets_as_of     TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_asset_declaration_person
            ON asset_declaration(person_id);
    """)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(asset_declaration)")]
    if "assets_as_of" not in cols:
        conn.execute("ALTER TABLE asset_declaration ADD COLUMN assets_as_of TEXT")


# Academic titles a declarant may or may not write in front of their name. They
# never tell two people apart, so they are dropped from the match key. "ifj." /
# "id." / "özv." are NOT: they are how a son is told from his father, and
# dropping them could hand one's declaration to the other.
_DECLARANT_TITLES = frozenset({"dr", "prof", "habil", "phd"})
# How far before a declaration its filer's seat or office may have ended. A
# closing declaration (*záró*) comes after the mandate ends and a yearly one
# describes the year before, so a year and a bit covers both.
_DECLARANT_LOOKBACK_DAYS = 400
# The office-holder registry's categories (officeholders.scrape) whose holders
# are the "politikai felsővezetők" a non-MP official's declaration is filed by.
_GOVERNMENT_CATEGORIES = frozenset({"pm", "minister", "state-secretary"})


def _declarant_key(name: str | None) -> str:
    """Case/title-folded match key for a declarant's name. The system writes
    names in capitals ("DR. HOFFMAN ISTVÁN") and the person table does not, so
    case is folded. Accents are kept: folding them would merge distinct names
    (cf. kmonitor._norm)."""
    s = unicodedata.normalize("NFC", name or "").casefold()
    s = re.sub(r"\s*-\s*", "-", s)
    return " ".join(t for t in re.split(r"[\s.,]+", s)
                    if t and t not in _DECLARANT_TITLES)


def _declarant_role(office: str | None) -> str | None:
    """Which kind of person the declaration's office says the filer is:
    ``mp``, ``advocate`` (nemzetiségi szószóló), ``official`` (a minister or
    state secretary with no seat, "…képviselői megbízással nem rendelkező
    politikai felsővezető"), or ``None`` for an office text not recognised."""
    o = (office or "").casefold()
    if "nem rendelkező" in o or "felsővezető" in o:
        return "official"
    if "szószóló" in o:
        return "advocate"
    if "képviselő" in o:
        return "mp"
    return None


def _filed_as_mep(office: str | None) -> bool:
    """Whether the declaration was filed as a Member of the European Parliament
    ("Európai Parlament magyarországi képviselője")."""
    return "európai parlament" in (office or "").casefold()


def _declarations_on_adatlap(conn: sqlite3.Connection) -> dict[str, set[str]]:
    """EVNYR declaration id -> the people whose parlament.hu adatlap lists it.

    The adatlap links an MP's (or advocate's) declaration by its page address,
    which ends in the declaration's id, so for them the House itself says whose
    it is (EXT-2)."""
    _ensure_person_document_columns(conn)
    out: dict[str, set[str]] = {}
    for pid, blob in conn.execute(
            "SELECT person_id, asset_declarations_json FROM person "
            "WHERE asset_declarations_json LIKE '%vagyonnyilatkozat-pub%'"):
        for d in json.loads(blob):
            if (did := evnyr_declaration_id(d.get("url"))):
                out.setdefault(did, set()).add(pid)
    return out


def _link_asset_declarations(conn: sqlite3.Connection) -> int:
    """Set ``asset_declaration.person_id`` where the declarant is unambiguous.

    A declaration listed on somebody's adatlap is theirs, by its id
    (:func:`_declarations_on_adatlap`), whatever name it was filed under: the
    system uses the full legal name ("KARDOSNÉ GYURKÓ KATALIN", "SZEKERES LEVENTE
    PÁL"), the House the one the MP goes by ("Kardosné Gyurkó Kata", "Szekeres
    Pál").

    An MP who came from the European Parliament, or left for it, files there too,
    and no adatlap lists that one. It goes to the person whose own declaration,
    linked by its id, was filed under the same full name.

    The rest, which is every non-MP official's and any MP's the roster has not
    been refreshed for, have only what the snapshot says: the declarant's name
    and the post they filed for. That is a name match, kept deliberately
    narrow, because a wrong match would attribute one person's assets to
    another, which is far worse than a declaration listed without a profile
    link. A person is a candidate only if:

    * their name matches exactly, titles and case aside (:func:`_declarant_key`);
    * they held a role of the kind the filed office names: a seat for an MP's
      declaration, an advocate's seat for an advocate's, and for a non-MP
      official's a government office term from the office-holder registry
      (minister, state secretary, PM) **and no seat on the day of filing**, since
      that is what the office says ("…képviselői megbízással nem rendelkező…");
    * they held it around the time of filing: started by the declaration's
      finalisation date and not ended more than ``_DECLARANT_LOOKBACK_DAYS``
      before it.

    The link is made only when **exactly one** person passes. Two people of the
    same name who both qualify (or a declarant not in the corpus at all) leave
    the row unlinked, still listed. Re-run whenever the people move (a registry
    or a sitting changed), since a declarant may appear in the corpus after
    their declaration does. Returns the number of declarations linked."""
    _ensure_advocate_columns(conn)
    conn.execute("UPDATE asset_declaration SET person_id = NULL")
    rows = conn.execute(
        "SELECT declaration_id, name, office, finalized_at, snapshot_at "
        "FROM asset_declaration").fetchall()
    if not rows:
        return 0

    by_key: dict[str, set[str]] = {}
    flags: dict[str, tuple[bool, bool]] = {}
    for r in conn.execute("SELECT person_id, label, label_full, is_mp, "
                          "is_advocate FROM person"):
        flags[r[0]] = (bool(r[3]), bool(r[4]))
        for label in (r[1], r[2]):
            key = _declarant_key(label)
            if key:
                by_key.setdefault(key, set()).add(r[0])

    # (kind, start, end) per person: every seat (per cycle, dated by the cycle)
    # and every registry office term, a government one ("government") or any
    # other ("office"). Dates compared as YYYY-MM-DD.
    roles: dict[str, list[tuple[str, str, str | None]]] = {}
    for r in conn.execute(
            "SELECT m.person_id, e.date_start, e.date_end FROM membership m "
            "JOIN electoral_period e ON e.number = m.period_number"):
        roles.setdefault(r[0], []).append(("seat", (r[1] or "")[:10], (r[2] or "")[:10] or None))
    if _table_exists(conn, "person_office"):
        _ensure_person_office(conn)
        for r in conn.execute("SELECT person_id, category, date_start, date_end "
                              "FROM person_office WHERE source = 'registry'"):
            kind = "government" if r[1] in _GOVERNMENT_CATEGORIES else "office"
            roles.setdefault(r[0], []).append((kind, (r[2] or "")[:10], (r[3] or "")[:10] or None))

    def held(pid: str, kinds: set[str] | None, start_by: str, end_from: str) -> bool:
        return any((kinds is None or kind in kinds)
                   and start <= start_by and (end is None or end >= end_from)
                   for kind, start, end in roles.get(pid, ()))

    def qualifies(pid: str, role: str | None, on: str, since: str) -> bool:
        is_mp, is_advocate = flags.get(pid, (False, False))
        if role == "mp":
            return is_mp and held(pid, {"seat"}, on, since)
        if role == "advocate":
            return is_advocate and held(pid, {"seat"}, on, since)
        if role == "official":
            return (held(pid, {"government"}, on, since)
                    and not held(pid, {"seat"}, on, on))
        return held(pid, None, on, since)

    on_adatlap = _declarations_on_adatlap(conn)
    # The full name each of those was filed under -> whose it is.
    filed_as: dict[str, set[str]] = {}
    for r in rows:
        filed_as.setdefault(_declarant_key(r["name"]), set()).update(
            on_adatlap.get(r["declaration_id"], ()))
    linked = 0
    for r in rows:
        owners = on_adatlap.get(r["declaration_id"])
        if not owners and _filed_as_mep(r["office"]):
            owners = filed_as[_declarant_key(r["name"])]
        if owners:
            if len(owners) == 1:
                conn.execute("UPDATE asset_declaration SET person_id = ? "
                             "WHERE declaration_id = ?",
                             (*owners, r["declaration_id"]))
                linked += 1
            else:
                logger.warning("Asset declaration %s (%s): the adatlaps name %d "
                               "people, left unlinked", r["declaration_id"],
                               r["name"], len(owners))
            continue
        on = (r["finalized_at"] or r["snapshot_at"] or "")[:10]
        if not on:
            continue
        try:
            since = (datetime.fromisoformat(on).date()
                     - timedelta(days=_DECLARANT_LOOKBACK_DAYS)).isoformat()
        except ValueError:
            continue
        role = _declarant_role(r["office"])
        candidates = [pid for pid in by_key.get(_declarant_key(r["name"]), ())
                      if qualifies(pid, role, on, since)]
        if len(candidates) == 1:
            conn.execute("UPDATE asset_declaration SET person_id = ? "
                         "WHERE declaration_id = ?", (candidates[0], r["declaration_id"]))
            linked += 1
        elif candidates:
            logger.warning("Asset declaration %s (%s): %d people fit, left unlinked",
                           r["declaration_id"], r["name"], len(candidates))
    unlinked = len(rows) - linked
    if unlinked:
        logger.info("%d of %d asset declaration(s) matched no single person",
                    unlinked, len(rows))
    return linked


def _load_asset_declarations_file(conn: sqlite3.Connection, data_dir: Path) -> int:
    """Load ``processed/asset-declarations.json`` if the scrape has produced one.

    Absent on a corpus scraped before this stage existed, which is not an error:
    profiles then show the parlament.hu adatlap's declarations only."""
    path = Path(data_dir) / "processed" / "asset-declarations.json"
    if not path.exists():
        logger.info("No asset-declarations.json in %s — skipping EVNYR declarations",
                    path.parent)
        return 0
    try:
        registry = json.loads(path.read_text())
    except ValueError as e:
        logger.warning("Could not parse %s (%s) — skipping", path, e)
        return 0
    return load_asset_declarations(conn, registry)


def load_asset_declarations(conn: sqlite3.Connection, registry: dict) -> int:
    """Load the EVNYR snapshot (REP-18) and link each declaration to its filer.

    Replaces the whole set: the snapshot is the system's complete list of
    public declarations, so one withdrawn or corrected upstream must change or
    leave here too rather than linger as a stale copy of what the House no
    longer publishes."""
    _ensure_asset_declaration_table(conn)
    snapshot = (registry.get("meta") or {}).get("snapshotAt")
    n = linked = 0
    try:
        conn.execute("DELETE FROM asset_declaration")
        for d in registry.get("data") or []:
            did, name, url = d.get("id"), (d.get("name") or "").strip(), d.get("url")
            if not (did and name and url):
                continue
            conn.execute(
                """INSERT OR REPLACE INTO asset_declaration(declaration_id, name,
                       organisation, office, declaration_type, finalized_at,
                       modified_at, schema_version, url, pdf_url, content_json,
                       snapshot_at, assets_as_of)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (did, name, d.get("organisation"), d.get("office"), d.get("type"),
                 d.get("finalizedAt"), d.get("modifiedAt"), d.get("schemaVersion"),
                 url, d.get("pdfUrl"),
                 json.dumps(d.get("content") or {}, ensure_ascii=False),
                 snapshot, d.get("assetsAsOf")))
            n += 1
        linked = _link_asset_declarations(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    logger.info("Loaded %d EVNYR asset declaration(s), %d linked to a person",
                n, linked)
    return n


# ---------------------------------------------------------------------------
# Link repairs
# ---------------------------------------------------------------------------

# Links already in a DB that the loader now derives differently, on rows whose
# source file will never change again (the archive cycles) — so no incremental
# update would ever reload them. Bump the version when adding a step: the next
# `--update` then runs the pass once, even when no processed file moved.
# v2: non-MP names follow the office-holder registry (`_correct_registry_name`);
# that step is the registry reload `update_database` does when this is stale.
# v3: an EVNYR declaration goes to the person whose adatlap lists its id
# (`_declarations_on_adatlap`), and carries its assets' date; that step is the
# snapshot reload `update_database` does.
_LINK_REPAIRS_KEY = "link_repairs"
_LINK_REPAIRS_VERSION = "3"


def _link_repairs_stale(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute("SELECT value FROM build_meta WHERE key = ?",
                           (_LINK_REPAIRS_KEY,)).fetchone()
    except sqlite3.OperationalError:        # a DB built before build_meta
        return True
    return (row[0] if row else None) != _LINK_REPAIRS_VERSION


def repair_links(conn: sqlite3.Connection, data_dir) -> None:
    """Bring every stored link in line with how the loader derives it now, then
    stamp the version. Idempotent; each step is a no-op on a fresh build except
    the day-id backfill, which is how a build gets the archive days' ids."""
    days = backfill_session_day_ids(conn, data_dir)
    photos = minutes = gazettes = 0
    if _table_exists(conn, "person"):
        # Never hot-link a parlament.hu portrait (see load_representatives).
        photos = conn.execute(
            "UPDATE person SET photo_uri = NULL WHERE photo_uri LIKE 'http%'").rowcount
    if _table_exists(conn, "committee_meeting"):
        rows = conn.execute(
            "SELECT id, minutes_url FROM committee_meeting WHERE minutes_url LIKE ?",
            (_COMMITTEE_FILE_BASE + "%",)).fetchall()
        for mid, url in rows:
            fixed = _committee_file_url(url)
            if fixed != url:
                conn.execute("UPDATE committee_meeting SET minutes_url = ? WHERE id = ?",
                             (fixed, mid))
                minutes += 1
    if _table_exists(conn, "bill"):
        gazettes = conn.execute(
            """UPDATE bill SET kozlony_url = NULL
               WHERE kozlony_url IS NOT NULL AND kozlony_doc_url IS NULL
                 AND CAST(substr(promulgation_date, 1, 4) AS INTEGER)
                     BETWEEN 1 AND ?""", (_KOZLONY_ONLINE_FROM - 1,)).rowcount
    conn.execute("INSERT OR REPLACE INTO build_meta(key, value) VALUES (?,?)",
                 (_LINK_REPAIRS_KEY, _LINK_REPAIRS_VERSION))
    logger.info("Link repairs v%s: %d day id(s), %d hot-linked portrait(s), "
                "%d minutes URL(s), %d empty gazette listing(s)",
                _LINK_REPAIRS_VERSION, days, photos, minutes, gazettes)


def build_database(data_dir: str | Path, db_path: str | Path, *,
                   only_session: str | None = None,
                   skip_wordcloud: bool = False) -> None:
    """Full rebuild into a fresh file, then atomic swap over the live DB (DB-4).

    ``skip_wordcloud`` skips the (expensive) per-sitting term extraction that feeds
    the word cloud / new-words features (WCLOUD-2). Those tables are left empty, so
    those views come up blank — handy for a fast dev rebuild when they aren't needed.

    Waits for any other loader process writing the same DB (see ``_writer_lock``).
    """
    with _writer_lock(Path(db_path)):
        _build_database(data_dir, db_path, only_session=only_session,
                        skip_wordcloud=skip_wordcloud)


def _build_database(data_dir: str | Path, db_path: str | Path, *,
                    only_session: str | None = None,
                    skip_wordcloud: bool = False) -> None:
    data_dir = Path(data_dir)
    db_path = Path(db_path)
    tmp_path = db_path.with_suffix(db_path.suffix + ".building")
    for p in (tmp_path, tmp_path.with_suffix(tmp_path.suffix + "-wal"),
              tmp_path.with_suffix(tmp_path.suffix + "-shm")):
        if p.exists():
            p.unlink()

    conn = connect(tmp_path)
    try:
        init_schema(conn)

        # Periods (date ranges from the representative registries when present).
        reps = sorted((data_dir / "processed").glob("representatives-*.json"))
        for rp in reps:
            registry = json.loads(rp.read_text())
            _load_period_meta(conn, registry.get("meta", {}))
            load_representatives(conn, registry)

        # Nationality advocates right after the MP roster: they are `person` rows
        # too, and load before bills/votes so an advocate who submitted an iromány
        # is linked as its sponsor rather than staying a label (EXT-2).
        for ap in sorted((data_dir / "processed").glob("advocates-*.json")):
            registry = json.loads(ap.read_text())
            _load_period_meta(conn, registry.get("meta", {}))
            load_advocates(conn, registry)

        # Bills load after representatives so sponsor person/faction links
        # resolve against already-loaded core entities (EXT-2).
        for bp in sorted((data_dir / "processed").glob("bills-*.json")):
            load_bills(conn, json.loads(bp.read_text()))

        # What each bill changes (BILL-14..16). Keyed by bill id only, so its
        # place in the order is a matter of reading order, not of links.
        for lp in sorted((data_dir / "processed").glob("law-changes-*.json")):
            load_law_changes(conn, json.loads(lp.read_text()))
        for lp in sorted((data_dir / "processed").glob("law-texts-*.jsonl.gz")):
            load_law_texts(conn, lp)

        # Votes load after bills so a vote's subject links to a held bill and its
        # roll call / faction breakdown to loaded persons/factions (EXT-2).
        for vp in sorted((data_dir / "processed").glob("votes-*.json")):
            load_votes(conn, json.loads(vp.read_text()))

        # Committees after bills for the same reason: a committee's iromány
        # listings resolve against held bills, and its seats against the roster
        # loaded above (EXT-2).
        for cp in sorted((data_dir / "processed").glob("committees-*.json")):
            load_committees(conn, json.loads(cp.read_text()))

        # The minutes hang off the meetings the stage above loaded, and resolve
        # their speakers against the roster and their agenda against the bills
        # (EXT-2), so they come after all three (BIZ-15).
        for mp in sorted((data_dir / "processed").glob("committee-minutes-*.json")):
            load_committee_minutes(conn, json.loads(mp.read_text()))

        # What those committees decided on the bills' amendments (BIZ-36).
        for rp in sorted((data_dir / "processed").glob("committee-reports-*.json")):
            load_committee_reports(conn, json.loads(rp.read_text()))

        # Recordings last of the committee stages: a video is matched to a body
        # and then to that body's meeting, so both have to be in first (BIZ-16).
        vp = data_dir / "processed" / "committee-videos.json"
        if vp.exists():
            load_committee_videos(conn, json.loads(vp.read_text()))
        # The sentence timings made from those recordings (BIZ-30).
        tp = data_dir / "processed" / "committee-timing.json"
        if tp.exists():
            load_committee_timing(conn, json.loads(tp.read_text()))

        sessions = sorted((data_dir / "processed").glob("*-session.json"))
        loaded = 0
        for sp in sessions:
            record = json.loads(sp.read_text())
            if only_session and record.get("meta", {}).get("session") != only_session:
                continue
            load_session(conn, record)
            loaded += 1

        # Office holders load LAST of the registries: a non-MP minister exists as a
        # `person` row only once the sittings they spoke in are in (the speaker stub),
        # and their office terms are exactly what this registry supplies (REP-2).
        _load_office_holders_file(conn, data_dir)
        _load_aktualis_file(conn, data_dir)
        # After every person registry and sitting: the declarations are linked to
        # their filers against the people loaded above (REP-18).
        _load_asset_declarations_file(conn, data_dir)

        # Lemmatize / entity-extract each sitting's text into session_word_count
        # before the aggregates so word_doc_freq can derive from it (WCLOUD-2);
        # cached on disk in the DB's dir (writable + persisted; the source data
        # dir is mounted read-only) so unchanged sittings aren't reprocessed.
        if skip_wordcloud:
            logger.info("Skipping word-cloud term extraction (--skip-wordcloud)")
            # Nothing stored, so nothing to normalize later either.
            _stamp_word_models(conn, normalized=True)
        else:
            rebuild_session_word_counts(conn, db_path.parent)
        # Entity NEL (§10): extract PERSON + ORG mentions, then resolve names to
        # K-Monitor (primary) / Wikipedia (fallback) and set MP K-Monitor links.
        # Every step degrades gracefully (no model / no network / disabled).
        if not skip_wordcloud:
            rebuild_entity_mentions(conn, db_path.parent)
            resolve_entity_links(conn, db_path.parent)
        # Per-speech readability + lexical diversity (READ-1..7). Cached on disk
        # like the passes above; the readability half needs no model, so it lands
        # even under --skip-wordcloud (which only drops the lemma pass).
        rebuild_speech_metrics(conn, db_path.parent, lemmas=not skip_wordcloud)
        # CAP topics (TOPIC-1..7). Cache-driven: on a host without torch this
        # writes whatever `parlacap-cache.json` already covers and leaves the
        # rest unlabelled, so a server build never needs the model.
        rebuild_speech_topics(conn, db_path.parent)
        # The same pass over the irományok's own document text (TOPIC-8). Reads
        # the scraper's optional document mirror where there is one and replays
        # the shipped cache where there is not, so a server build needs neither
        # the documents nor the model.
        rebuild_bill_topics(conn, db_path.parent, data_dir=data_dir)
        rebuild_aggregates(conn)
        # Settlement mentions (§6D). Needs no model and no other pass's output — only
        # the register (cached) and the transcript, which is where gate 2's ambiguity
        # evidence is measured from as well (TEL-3).
        rebuild_settlements(conn)
        rebuild_settlement_mentions(conn)
        rebuild_settlement_stats(conn)
        # Interjections (§6E). Needs no model and no other pass's output either —
        # only the transcript and the register, whose person rows are all loaded by
        # now (the office-holder file above seats the non-MP ministers).
        rebuild_interjections(conn)
        repair_links(conn, data_dir)
        wire_nonmp_photos(conn, Path(data_dir) / "media" / "photos")
        conn.execute("INSERT OR REPLACE INTO build_meta(key, value) VALUES (?,?)",
                     ("sessions_loaded", str(loaded)))
        conn.execute("INSERT OR REPLACE INTO build_meta(key, value) VALUES (?,?)",
                     ("source_dir", str(data_dir)))
        # When the data was last (re)built — surfaced in /meta so the UI can show
        # an "utolsó adatfrissítés" line. Timezone-aware UTC; the SPA localises it.
        conn.execute("INSERT OR REPLACE INTO build_meta(key, value) VALUES (?,?)",
                     ("data_updated_at", datetime.now(timezone.utc).isoformat()))
        # Record every processed file's (mtime, size) so a later `--update` can
        # tell which sittings/registries changed and reload only those (SCR-2).
        _seed_load_state(conn, data_dir)
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("ANALYZE")
        conn.commit()
    finally:
        conn.close()

    # Atomic swap (DB-4): rename the freshly built file over the live one.
    _swap_in(tmp_path, db_path)
    logger.info("Built database at %s", db_path)


# ---------------------------------------------------------------------------
# Incremental update (SCR-2 / DB-4) — reload only changed files, then swap
# ---------------------------------------------------------------------------

# The processed-file globs, in the load order full builds use (reps → advocates →
# bills → votes → committees → sessions) so cross-module person/faction/bill links resolve
# (EXT-2). A newly-added glob is "changed" for every existing DB (nothing is in its
# load_state yet), which is exactly how a new domain lands on an already-built
# deployment through the incremental path alone.
_PROCESSED_GLOBS = ("representatives-*.json", "advocates-*.json", "bills-*.json",
                    "law-changes-*.json", "law-texts-*.jsonl.gz", "votes-*.json",
                    "committees-*.json",
                    "committee-minutes-*.json", "committee-reports-*.json",
                    "committee-videos.json",
                    "committee-timing.json", "*-session.json", "officeholders.json", "aktualis.json",
                    "asset-declarations.json")


def _file_sig(path: Path) -> tuple[float, int]:
    st = path.stat()
    return (round(st.st_mtime, 3), st.st_size)


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,)).fetchone() is not None


def _read_load_state(conn: sqlite3.Connection) -> dict[str, tuple[float, int]]:
    return {r["name"]: (r["mtime"], r["size"])
            for r in conn.execute("SELECT name, mtime, size FROM load_state")}


def _write_load_state(conn: sqlite3.Connection, path: Path) -> None:
    mtime, size = _file_sig(path)
    conn.execute(
        "INSERT INTO load_state(name, mtime, size) VALUES (?,?,?) "
        "ON CONFLICT(name) DO UPDATE SET mtime=excluded.mtime, size=excluded.size",
        (path.name, mtime, size))


def _seed_load_state(conn: sqlite3.Connection, data_dir: Path) -> None:
    conn.execute("DELETE FROM load_state")
    processed = Path(data_dir) / "processed"
    for pattern in _PROCESSED_GLOBS:
        for p in sorted(processed.glob(pattern)):
            _write_load_state(conn, p)


def _changed_files(processed: Path, pattern: str,
                   prev: dict[str, tuple[float, int]]) -> list[Path]:
    """Processed files matching ``pattern`` whose (mtime, size) differs from the
    last load (or that are brand new)."""
    out = []
    for p in sorted(processed.glob(pattern)):
        if prev.get(p.name) != _file_sig(p):
            out.append(p)
    return out


_SESSION_SUFFIX = "-session.json"


def _removed_sessions(processed: Path,
                      prev: dict[str, tuple[float, int]]) -> list[str]:
    """Session ids whose processed file was loaded before but is now GONE.

    The only way a sitting ever leaves the site: parlament.hu announces sittings
    days ahead and sometimes cancels one, at which point the scraper deletes its
    files (``proceedings.scrape.prune_cancelled``). Loading is otherwise purely
    additive — an unmatched session row would keep being served as an upcoming
    sitting for ever, and its ülésnap number is by then the day announced in its
    place, so the site would show the cancelled day *and* miss the real one.

    Scoped to ``load_state`` (what this data dir gave us last time) rather than
    to the whole ``session`` table, so a partially-populated or differently-rooted
    processed dir can never be read as "everything else was deleted"."""
    return sorted(name[:-len(_SESSION_SUFFIX)] for name in prev
                  if name.endswith(_SESSION_SUFFIX)
                  and not (processed / name).exists())


def _remove_db_side_files(base: Path) -> None:
    for suffix in ("-wal", "-shm"):
        side = base.with_suffix(base.suffix + suffix)
        if side.exists():
            side.unlink()


def _swap_in(tmp_path: Path, db_path: Path) -> None:
    """Atomically move the freshly built ``tmp_path`` over the live ``db_path``
    (DB-4), leaving neither file's WAL side-files behind.

    ``os.replace`` swaps the *main* file only. Any ``<db>-wal`` / ``<db>-shm`` next
    to the destination belongs to the file we just replaced — an orphan left by an
    earlier crashed or killed writer — and SQLite will happily try to recover it
    over the new database, whose pages it knows nothing about. The result is a DB
    that passes ``integrity_check`` when opened ``immutable=1`` and fails every
    ordinary open with "malformed database schema … invalid rootpage". Observed
    for real: a WAL orphaned hours earlier survived a swap and made the whole DB
    unreadable, while the file underneath was perfectly intact.

    Nothing is lost by deleting them: the temp DB was checkpointed
    (``wal_checkpoint(TRUNCATE)``) before it was closed, so it needs no WAL of its
    own, and the snapshot it was built from was read *through* the old WAL, so
    whatever that WAL held is already inside the file now being swapped in.

    The unlink happens immediately **after** the replace, not before: until the new
    file is in place the old WAL is still the truth for anyone reading the old one,
    and readers that already hold it open keep their descriptors regardless.
    """
    os.replace(tmp_path, db_path)
    _remove_db_side_files(db_path)
    _remove_db_side_files(tmp_path)


def _remove_db_files(base: Path) -> None:
    if base.exists():
        base.unlink()
    _remove_db_side_files(base)


def _snapshot_live_db(db_path: Path, tmp_path: Path) -> sqlite3.Connection:
    """Copy the live DB to ``tmp_path``, the private copy an update changes
    before swapping it in (DB-4), and return a writable connection to the copy.

    The copy needs as much free space as the live file, in the same directory,
    while the live file stays in place. Running out part-way through surfaces
    only as SQLite's "database or disk is full", and it used to leave a
    multi-GB partial copy behind until the next run cleared it. So the free
    space is checked first, the error says how much is missing, and a failed
    copy is deleted.

    One cause of a shortfall that ``du`` will not show is a DB that was already
    swapped out but is still held open by a process: its blocks are only freed
    once the last descriptor closes (``lsof +L1`` lists such files). Idle API
    workers' pooled connections used to do that; see
    ``db.release_stale_connections``.
    """
    _remove_db_files(tmp_path)
    need = db_path.stat().st_size
    free = shutil.disk_usage(tmp_path.parent).free
    # Every run, so the sync log keeps a free-space history: a shortfall is
    # often transient and gone by the time anyone looks at the disk.
    logger.info("Snapshotting the %.2f GB DB; %.2f GB free beside it",
                need / 1e9, free / 1e9)
    if free < need:
        raise OSError(errno.ENOSPC, (
            f"not enough disk space to snapshot {db_path.name}: the copy needs "
            f"{need / 1e9:.2f} GB, {tmp_path.parent} has {free / 1e9:.2f} GB free "
            "(deleted files still held open count as used: `lsof +L1`)"))
    if free < 2 * need:
        logger.warning("Disk is getting tight: %.2f GB free beside a %.2f GB DB; "
                       "the update's snapshot leaves %.2f GB", free / 1e9,
                       need / 1e9, (free - need) / 1e9)
    src = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    conn = connect(tmp_path)
    try:
        src.backup(conn)
    except BaseException:
        conn.close()
        _remove_db_files(tmp_path)
        raise
    finally:
        src.close()
    return conn


def update_database(data_dir: str | Path, db_path: str | Path, *,
                    skip_wordcloud: bool = False) -> bool:
    """Incrementally reconcile the live DB to the scraper's processed JSON.

    Compares each ``processed/*.json`` against the ``load_state`` recorded at the
    last build/update, drops the sittings whose file has since been deleted
    (:func:`_removed_sessions`), and reloads **only the changed files** into a private
    snapshot of the current DB, rebuilds the (cheap, SQL-only) aggregates, and
    atomically swaps the result over the live file (DB-4) — so the running API
    picks it up on its next request with no restart and no downtime, having
    reprocessed only what actually changed (SCR-2).

    Degrades to a full :func:`build_database` when there is no DB yet, or when the
    existing DB predates the ``load_state`` table (one rebuild seeds the baseline).
    Returns ``True`` if the DB was changed, ``False`` if nothing was stale.

    Waits for any other loader process writing the same DB (see ``_writer_lock``) —
    notably ``./deploy.sh``'s ``init`` run racing the ``sync`` sidecar.
    """
    with _writer_lock(Path(db_path)):
        return _update_database(data_dir, db_path, skip_wordcloud=skip_wordcloud)


def _update_database(data_dir: str | Path, db_path: str | Path, *,
                     skip_wordcloud: bool = False) -> bool:
    data_dir = Path(data_dir)
    db_path = Path(db_path)
    processed = data_dir / "processed"

    if not db_path.exists():
        logger.info("No DB at %s yet — doing a full build", db_path)
        build_database(data_dir, db_path, skip_wordcloud=skip_wordcloud)
        return True

    # Cheap pre-check against the LIVE DB (read-only): decide what changed before
    # paying for a snapshot copy, so an idle tick costs ~a few file stats.
    live = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    live.row_factory = sqlite3.Row
    try:
        if not _table_exists(live, "load_state"):
            logger.info("DB has no load_state table — full rebuild to seed baseline")
            live.close()
            build_database(data_dir, db_path, skip_wordcloud=skip_wordcloud)
            return True
        prev = _read_load_state(live)
        # The one thing a file comparison cannot see: the §6C tárca mapping is
        # code, so an edit to it (or to PARLAMONITOR_PORTFOLIO_MAP) leaves every
        # processed file untouched while making the derived tables wrong.
        portfolios_stale = _portfolios_stale(live)
        # The same blind spot for a change to how links are derived (see
        # `repair_links`): it reaches rows no processed file will ever reload.
        repairs_stale = _link_repairs_stale(live)
        # And for how the word counts are normalized (WCLOUD-7): a rule change or
        # a newly installed dictionary reaches every stored sitting, archive
        # included, which no processed file will ever reload.
        norm_stale = _word_norm_stale(live)
        # And for the last-update column of a DB built before it (BILL-17): the
        # archive cycles' bills files will never change to bring it in.
        bill_dates_missing = _bill_updated_date_missing(live)
    finally:
        live.close()

    changed = {pat: _changed_files(processed, pat, prev) for pat in _PROCESSED_GLOBS}
    removed = _removed_sessions(processed, prev)
    n_changed = sum(len(v) for v in changed.values())
    if n_changed == 0 and not removed:
        if not (portfolios_stale or repairs_stale or norm_stale
                or bill_dates_missing):
            logger.info("No processed file changed since last load; DB is up to date")
            return False
        logger.info("No processed file changed, but %s did — updating",
                    " and ".join(what for what, stale in (
                        ("the portfolio mapping", portfolios_stale),
                        ("the link derivation", repairs_stale),
                        ("the word normalization", norm_stale),
                        ("the bills' last-update column", bill_dates_missing))
                        if stale))
    else:
        logger.info("Incremental update: %d changed file(s), %d removed sitting(s) — %s",
                    n_changed, len(removed),
                    {k: len(v) for k, v in changed.items() if v})

    # Snapshot the live DB into a temp copy we mutate in place, then swap it in.
    tmp_path = db_path.with_suffix(db_path.suffix + ".building")
    conn = _snapshot_live_db(db_path, tmp_path)

    loaded_sessions: list[str] = []
    ok = False
    try:
        conn.execute("PRAGMA journal_mode=WAL")

        for p in changed["representatives-*.json"]:
            registry = json.loads(p.read_text())
            _load_period_meta(conn, registry.get("meta", {}))
            load_representatives(conn, registry)
        for p in changed["advocates-*.json"]:
            registry = json.loads(p.read_text())
            _load_period_meta(conn, registry.get("meta", {}))
            load_advocates(conn, registry)
        _ensure_bill_updated_date(conn)
        reloaded_bill_periods: set[int] = set()
        for p in changed["bills-*.json"]:
            registry = json.loads(p.read_text())
            load_bills(conn, registry)
            cycle = (registry.get("meta") or {}).get("cycle")
            if cycle is not None:
                reloaded_bill_periods.add(int(cycle))
        # Its own file, its own schedule: a bills reload leaves these rows alone
        # (no foreign key), so only a change to the file itself reloads them.
        for p in changed["law-changes-*.json"]:
            load_law_changes(conn, json.loads(p.read_text()))
        for p in changed["law-texts-*.jsonl.gz"]:
            load_law_texts(conn, p)
        for p in changed["votes-*.json"]:
            load_votes(conn, json.loads(p.read_text()))
        reloaded_committee_periods: set[int] = set()
        for p in changed["committees-*.json"]:
            registry = json.loads(p.read_text())
            load_committees(conn, registry)
            cycle = (registry.get("meta") or {}).get("cycle")
            if cycle is not None:
                reloaded_committee_periods.add(int(cycle))
        # Reloading a cycle's committees deletes its meetings and everything
        # keyed by them — so the minutes of a cycle whose registry just moved
        # have to be reloaded too, even when the minutes file itself has not
        # changed. Without this a routine committee refresh silently empties the
        # jegyzőkönyvek until the next minutes scrape happens to rewrite them.
        minutes_files = set(changed["committee-minutes-*.json"])
        for cycle in sorted(reloaded_committee_periods):
            stale = processed / f"committee-minutes-{cycle}.json"
            if stale.exists():
                minutes_files.add(stale)
        for p in sorted(minutes_files):
            load_committee_minutes(conn, json.loads(p.read_text()))
        # Linked to the bills and the sittings when served, so only a change to
        # the file itself reloads it.
        for p in changed["committee-reports-*.json"]:
            load_committee_reports(conn, json.loads(p.read_text()))
        # A video points at a committee and a meeting, so the same reload
        # invalidates the matching. It is one small file and the whole of it is
        # rewritten each pass, so it is simply re-run whenever anything it links
        # to moved.
        videos = changed["committee-videos.json"]
        if not videos and reloaded_committee_periods:
            candidate = processed / "committee-videos.json"
            videos = [candidate] if candidate.exists() else []
        for p in videos:
            load_committee_videos(conn, json.loads(p.read_text()))
        # Checked against the speech text when served rather than keyed to the
        # minutes rows, so only a change to the file itself reloads it.
        for p in changed["committee-timing.json"]:
            load_committee_timing(conn, json.loads(p.read_text()))

        for p in changed["*-session.json"]:
            record = json.loads(p.read_text())
            load_session(conn, record)
            sid = record.get("meta", {}).get("session")
            if sid:
                loaded_sessions.append(sid)

        # A sitting whose source file disappeared is gone from the site too (a
        # cancelled announced sitting — see _removed_sessions). _delete_session
        # takes its speeches/sentences/entities/agenda with it; the aggregates
        # below are rebuilt from what is left.
        for sid in removed:
            _delete_session(conn, sid)
            conn.execute("DELETE FROM load_state WHERE name = ?",
                         (f"{sid}{_SESSION_SUFFIX}",))
            logger.info("Removed sitting %s: its processed file is gone", sid)

        # Office terms after the sittings, and also when only a sitting changed: a
        # non-MP minister becomes a `person` row the day their first speech lands,
        # and this registry is the only thing that dates their office (REP-2). It is
        # a single small file, so re-reading it costs nothing.
        if changed["officeholders.json"] or loaded_sessions or repairs_stale:
            # A corrected name can match committee speakers it did not before, and
            # their minutes may not change again for weeks (a recess) or ever.
            if _load_office_holders_file(conn, data_dir):
                for p in sorted(processed.glob("committee-minutes-*.json")):
                    load_committee_minutes(conn, json.loads(p.read_text()))

        # The Aktuális page (NR-3). Reloaded whenever its file changed, and also
        # when the bill registry did: an order paper links to its irományok by
        # number, and a bill that was only submitted after the napirend was
        # parsed has no row to link to until the registry catches up.
        if changed["aktualis.json"] or changed["bills-*.json"]:
            _load_aktualis_file(conn, data_dir)

        # EVNYR declarations (REP-18): reloaded when the snapshot changed, and
        # re-linked when only the people did. A declarant can enter the corpus
        # after their declaration (a new state secretary's first speech, the next
        # office-holder refresh), and the link is a match against who is there.
        if changed["asset-declarations.json"] or repairs_stale:
            _load_asset_declarations_file(conn, data_dir)
        elif ((loaded_sessions or changed["representatives-*.json"]
               or changed["advocates-*.json"] or changed["officeholders.json"])
              and _table_exists(conn, "asset_declaration")):
            _link_asset_declarations(conn)
            conn.commit()

        # Aggregates are speech-derived, so they only need rebuilding when a
        # sitting changed (bills/votes/reps carry their own rows). Word counts are
        # scoped to just the changed sittings (cached; the rest stay intact).
        if loaded_sessions:
            if not skip_wordcloud:
                rebuild_session_word_counts(conn, db_path.parent,
                                            only_sessions=set(loaded_sessions))
                rebuild_entity_mentions(conn, db_path.parent,
                                        only_sessions=set(loaded_sessions))
            rebuild_speech_metrics(conn, db_path.parent,
                                   only_sessions=set(loaded_sessions),
                                   lemmas=not skip_wordcloud)
            rebuild_speech_topics(conn, db_path.parent,
                                  only_sessions=set(loaded_sessions))
        # Iromány topics follow the *bills* file, not the sittings: a poll that
        # brought in new irományok and no new sitting must still classify them,
        # and one that changed neither must not walk the corpus (TOPIC-8).
        if reloaded_bill_periods:
            rebuild_bill_topics(conn, db_path.parent, data_dir=data_dir,
                                only_periods=reloaded_bill_periods)
        # Once per normalization version, every stored sitting (WCLOUD-7) — after
        # the changed sittings above were written, before the aggregates read them.
        if norm_stale:
            renormalize_word_counts(conn, db_path.parent)
        # A removal needs no per-sitting pass (its rows are gone) but does need the
        # corpus-wide aggregates — word document frequencies and the §6C portfolio
        # links among them — recomputed from what remains.
        if loaded_sessions or removed:
            rebuild_aggregates(conn)
            # §6D. The register refresh is cheap (a cached, version-scoped fetch) and
            # the mention pass is scoped to the sittings that changed; the stats are
            # rebuilt wholesale so the per-cycle and all-cycles rows stay in step.
            # Gate 2's case evidence is NOT re-measured: it is a corpus-wide ratio
            # that a single new sitting day cannot move, and measuring it means
            # reading every sentence in the corpus (TEL-3). A DB that has never been
            # measured is the exception — `rebuild_settlements` measures that one.
            rebuild_settlements(conn, rescan_case=False)
            if loaded_sessions:
                rebuild_settlement_mentions(conn,
                                            only_sessions=set(loaded_sessions))
            rebuild_settlement_stats(conn)
            # §6E. Scoped to the sittings that changed, like the mention pass; a
            # removal needs nothing beyond `_delete_session`, which took the
            # sitting's interjections with it. There are no aggregate tables to
            # keep in step — the graph is grouped at request time (INT-5).
            if loaded_sessions:
                rebuild_interjections(conn, only_sessions=set(loaded_sessions))
        # §6C. Only ONE of the four sources the tárca tables are derived from is a
        # sitting (`speech.speaker_office`): the answered/submitted iromány links
        # come from `bill_event` / `bill_sponsor`, and the office terms from
        # `person_office`. So a poll that brought in newly answered questions or a
        # refreshed roster — the common case between sitting weeks — must rebuild
        # them too, or the section quietly lags the data it is derived from.
        # `rebuild_aggregates` above already covers the sitting case; this is the
        # rest of it, plus a mapping edit that changed no file at all.
        elif (portfolios_stale or changed["bills-*.json"]
                or changed["representatives-*.json"]
                or changed["advocates-*.json"] or changed["officeholders.json"]):
            rebuild_portfolios(conn)
        # The word aggregates follow the renormalized rows even when no sitting
        # changed (the branch above rebuilds them along with everything else).
        if norm_stale and not (loaded_sessions or removed):
            rebuild_word_doc_freq(conn)
            rebuild_word_first_seen(conn)
        # Day ids for the sittings just loaded from records that predate
        # `meta.dayId` — or, once per link-repair version, everything.
        if repairs_stale:
            repair_links(conn, data_dir)
        elif loaded_sessions:
            backfill_session_day_ids(conn, data_dir)
        # Wire any non-MP speaker portraits the scraper has downloaded since the
        # last load (global, cheap — see wire_nonmp_photos). Also runs for an
        # advocates-only update: advocates are non-MP rows, so this is what gives
        # them a face when their portrait landed after the registry did.
        if loaded_sessions or changed["advocates-*.json"]:
            wire_nonmp_photos(conn, Path(data_dir) / "media" / "photos")
        # Re-resolve entity links when the transcript OR a person registry changed:
        # new mentions need resolving, and a roster change can flip a name from a
        # Wikipedia link to an internal profile (or set a K-Monitor link). Cheap when
        # nothing new (K-Monitor index + Wikidata names are cached; entity_link is
        # just rebuilt from cache).
        if (loaded_sessions or changed["representatives-*.json"]
                or changed["advocates-*.json"]):
            resolve_entity_links(conn, db_path.parent)

        for files in changed.values():
            for p in files:
                _write_load_state(conn, p)
        conn.execute("INSERT OR REPLACE INTO build_meta(key, value) VALUES (?,?)",
                     ("last_update_sessions", ",".join(loaded_sessions)))
        # Bump the data-freshness timestamp only when an incremental update
        # actually changed something (this path returns early when nothing did).
        conn.execute("INSERT OR REPLACE INTO build_meta(key, value) VALUES (?,?)",
                     ("data_updated_at", datetime.now(timezone.utc).isoformat()))
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("ANALYZE")
        conn.commit()
        ok = True
    finally:
        conn.close()
        if not ok:
            _remove_db_files(tmp_path)

    _swap_in(tmp_path, db_path)
    logger.info("Updated database at %s (%d sittings, %d removed, "
                "%d rep/bill/vote file(s))", db_path, len(loaded_sessions),
                len(removed), n_changed - len(loaded_sessions))
    return True


def reextract_entities(db_path: str | Path, *, period: int | None = None) -> bool:
    """Re-run entity NER + link resolution over an EXISTING DB, in place (NEL, §10).

    The escape hatch for the case ``--update`` cannot cover: the NLP passes are
    scoped to the sittings whose *source file* changed, so a change on the model
    side alone — a model becoming available (the Modal backend finally configured),
    or a sitting having been skipped when it wasn't — is a no-op for an update even
    though those sittings hold no (or stale-method) mentions. This re-runs the NLP
    for a chosen electoral period against the DB that is already built, without
    reloading any JSON and without the multi-minute full rebuild.

    ``period`` scopes it to one electoral period (the usual case: only the current
    cycle needs the expensive model); ``None`` covers every sitting. Sittings whose
    cached spans still fingerprint-match are reused, so this is cheap for anything
    already done. Snapshot-and-swap like :func:`update_database`, so the serving API
    picks the result up on its next request with no downtime, and it takes the same
    writer lock as every other loader run.

    Returns ``True`` when the DB was replaced, ``False`` when there was nothing to do.
    """
    with _writer_lock(Path(db_path)):
        return _reextract_entities(db_path, period=period)


def _reextract_entities(db_path: str | Path, *, period: int | None = None) -> bool:
    db_path = Path(db_path)
    if not db_path.exists():
        logger.error("No DB at %s — build it first", db_path)
        return False

    tmp_path = db_path.with_suffix(db_path.suffix + ".building")
    conn = _snapshot_live_db(db_path, tmp_path)

    ok = False
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        only: set[str] | None = None
        if period is not None:
            only = {r[0] for r in conn.execute(
                "SELECT id FROM session WHERE period_number = ?", (period,))}
            if not only:
                logger.warning("No sittings in period %s — nothing to re-extract", period)
                return False
            logger.info("Re-extracting entity mentions for %d sitting(s) in period %s",
                        len(only), period)
        rebuild_entity_mentions(conn, db_path.parent, only_sessions=only)
        # entity_link is rebuilt wholesale from the mentions of the WHOLE corpus, so
        # this always runs unscoped — a period-scoped mention pass still changes which
        # names exist overall.
        resolve_entity_links(conn, db_path.parent)
        n_ment, n_names = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT entity_key) FROM entity").fetchone()
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()
        ok = True
    finally:
        conn.close()
        if not ok:
            _remove_db_files(tmp_path)

    _swap_in(tmp_path, db_path)
    logger.info("Re-extracted entities into %s (%d mentions, %d distinct names)",
                db_path, n_ment, n_names)
    return True


def remeasure_speeches(db_path: str | Path, *, period: int | None = None) -> bool:
    """Re-run the readability / lexical-diversity pass over an EXISTING DB, in place
    (READ-1..7). The metrics counterpart of :func:`reextract_entities`, and it
    exists for the same reason: ``--update`` only revisits sittings whose *source
    file* changed, so anything that changes on the measurement side alone — a
    saphes upgrade, a different long-word threshold or MATTR window, a lemmatizer
    finally becoming reachable — is a no-op for an update even though every stored
    row is now stale (or missing its diversity half).

    ``period`` scopes it to one electoral cycle; ``None`` covers every sitting.
    Sittings whose cache entry still fingerprint-matches are reused, so re-running
    it is cheap. Snapshot-and-swap like :func:`update_database`, under the same
    writer lock.

    Returns ``True`` when the DB was replaced, ``False`` when there was nothing to do.
    """
    with _writer_lock(Path(db_path)):
        return _remeasure_speeches(db_path, period=period)


def _remeasure_speeches(db_path: str | Path, *, period: int | None = None) -> bool:
    db_path = Path(db_path)
    if not db_path.exists():
        logger.error("No DB at %s — build it first", db_path)
        return False

    tmp_path = db_path.with_suffix(db_path.suffix + ".building")
    conn = _snapshot_live_db(db_path, tmp_path)

    ok = False
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        only: set[str] | None = None
        if period is not None:
            only = {r[0] for r in conn.execute(
                "SELECT id FROM session WHERE period_number = ?", (period,))}
            if not only:
                logger.warning("No sittings in period %s — nothing to measure", period)
                return False
            logger.info("Re-measuring %d sitting(s) in period %s", len(only), period)
        rebuild_speech_metrics(conn, db_path.parent, only_sessions=only)
        n_rows, n_div = conn.execute(
            "SELECT COUNT(*), COUNT(mattr) FROM speech_metrics").fetchone()
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()
        ok = True
    finally:
        conn.close()
        if not ok:
            _remove_db_files(tmp_path)

    _swap_in(tmp_path, db_path)
    logger.info("Re-measured speeches into %s (%d scored, %d with MATTR)",
                db_path, n_rows, n_div)
    return True


def reclassify_topics(db_path: str | Path, *, period: int | None = None,
                      data_dir: str | Path | None = None) -> bool:
    """Re-run the CAP topic pass over an EXISTING DB, in place (TOPIC-1..7).

    The topic counterpart of :func:`remeasure_speeches`, and it is the command the
    GPU host runs: ``--update`` only revisits sittings whose *source file* changed,
    so a first classification of an already-loaded corpus is a no-op for it even
    though every speech is unlabelled.

    Note what this is **not** for. Retuning the confidence threshold needs nothing
    here at all — predictions are stored raw and the cut is made on read, so a new
    ``PARLAMONITOR_PARLACAP_THRESHOLD`` takes effect on the next server restart.
    Run this only when the *predictions* would change: a new model, a different
    truncation length or minimum paragraph length, or a corpus that has never been
    classified.

    ``period`` scopes it to one electoral cycle; ``None`` covers every sitting.
    Sittings whose cache entry still fingerprint-matches are reused, so re-running
    it is cheap and a partial run can simply be resumed.

    It classifies **irományok** as well (TOPIC-8), reading their document text from
    the scraper's mirror under ``data_dir``; where there is no mirror that half
    replays the cache and nothing else.
    """
    with _writer_lock(Path(db_path)):
        return _reclassify_topics(db_path, period=period, data_dir=data_dir)


def _reclassify_topics(db_path: str | Path, *, period: int | None = None,
                       data_dir: str | Path | None = None) -> bool:
    db_path = Path(db_path)
    if not db_path.exists():
        logger.error("No DB at %s — build it first", db_path)
        return False

    tmp_path = db_path.with_suffix(db_path.suffix + ".building")
    conn = _snapshot_live_db(db_path, tmp_path)

    ok = False
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        only: set[str] | None = None
        if period is not None:
            only = {r[0] for r in conn.execute(
                "SELECT id FROM session WHERE period_number = ?", (period,))}
            if not only:
                logger.warning("No sittings in period %s — nothing to classify", period)
                return False
            logger.info("Classifying %d sitting(s) in period %s", len(only), period)
        rebuild_speech_topics(conn, db_path.parent, only_sessions=only)
        # The iromány half of the same pass (TOPIC-8). Scoped by cycle rather than
        # by sitting: an iromány belongs to a cycle, not to a sitting day.
        rebuild_bill_topics(conn, db_path.parent, data_dir=data_dir,
                            only_periods={period} if period is not None else None)
        n_rows, n_speeches = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT speech_id) FROM speech_topic").fetchone()
        n_blocks, n_bills = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT bill_id) FROM bill_topic").fetchone()
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()
        ok = True
    finally:
        conn.close()
        if not ok:
            _remove_db_files(tmp_path)

    _swap_in(tmp_path, db_path)
    logger.info("Classified topics into %s (%d paragraphs across %d speeches; "
                "%d blocks across %d irományok)",
                db_path, n_rows, n_speeches, n_blocks, n_bills)
    return True


def _load_period_meta(conn: sqlite3.Connection, meta: dict) -> None:
    num = meta.get("cycle")
    if num is None:
        return
    conn.execute(
        """INSERT INTO electoral_period(number, label, date_start, date_end)
           VALUES (?,?,?,?)
           ON CONFLICT(number) DO UPDATE SET
               date_start = COALESCE(excluded.date_start, electoral_period.date_start),
               date_end   = COALESCE(excluded.date_end, electoral_period.date_end)""",
        (num, f"{num}. ciklus", meta.get("cycleStart"), meta.get("cycleEnd")))
    conn.commit()


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _json_or_none(v):
    if not v:
        return None
    return json.dumps(v, ensure_ascii=False)


def _loads_json(v):
    """Parse a stored JSON column back to a Python value (``None`` if unusable)."""
    if not v:
        return None
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return None


def _as_bool(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, str):
        return 1 if v.strip().lower() in ("i", "igen", "true", "1", "y") else 0
    return 1 if v else 0


def _first_source_page(record: dict):
    for sp in record.get("data", []):
        media = sp.get("media") or {}
        if media.get("sourcePage"):
            return media["sourcePage"]
    return None


def _day_duration(record: dict):
    for sp in record.get("data", []):
        d = (sp.get("media") or {}).get("duration")
        if d:
            return d
    return None


def _day_license(record: dict):
    for sp in record.get("data", []):
        v = (sp.get("media") or {}).get("license")
        if v:
            return v
    return None


def _day_creator(record: dict):
    for sp in record.get("data", []):
        v = (sp.get("media") or {}).get("creator")
        if v:
            return v
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build the Parlamonitor SQLite DB")
    ap.add_argument("data_dir", help="scraper data directory (contains processed/)")
    ap.add_argument("db_path", help="output SQLite file")
    ap.add_argument("--update", action="store_true",
                    help="incrementally reload only the processed files that "
                         "changed since the last load, then atomically swap in the "
                         "result (fast, zero-downtime); full build if no DB yet")
    ap.add_argument("--session", help="load only this session id (e.g. 43003); "
                    "full-build only")
    ap.add_argument("--reextract-entities", action="store_true",
                    help="re-run entity NER + link resolution over the EXISTING DB "
                         "in place (no JSON reload, no full rebuild) and swap it in; "
                         "use with --period to scope it to one electoral cycle. The "
                         "way to pick up a model-side change, which --update — scoped "
                         "to changed source files — never revisits")
    ap.add_argument("--remeasure-speeches", action="store_true",
                    help="re-run the readability / lexical-diversity measurement "
                         "over the EXISTING DB in place and swap it in; use with "
                         "--period to scope it to one cycle. Same escape hatch as "
                         "--reextract-entities, for a saphes upgrade, a changed "
                         "threshold/window, or a lemmatizer becoming reachable")
    ap.add_argument("--reclassify-topics", action="store_true",
                    help="re-run the CAP policy-topic classification over the "
                         "existing DB (TOPIC-1..7) and refresh parlacap-cache.json. "
                         "Needs torch+transformers (a GPU host) for sittings that "
                         "miss the cache; changing the confidence threshold needs "
                         "no run at all, only a restart")
    ap.add_argument("--period", type=int,
                    help="electoral cycle number to scope --reextract-entities / "
                         "--remeasure-speeches to (e.g. 43); omit to cover every "
                         "sitting")
    ap.add_argument("--skip-wordcloud", action="store_true",
                    help="skip per-sitting word-cloud/new-words term extraction "
                         "(faster dev rebuild; those views come up empty)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("parlamonitor.loader").setLevel(logging.INFO)
    in_place = (args.reextract_entities or args.remeasure_speeches
                or args.reclassify_topics)
    if args.period is not None and not in_place:
        ap.error("--period is only valid with --reextract-entities, "
                 "--remeasure-speeches or --reclassify-topics")
    if in_place:
        if args.update or args.session:
            ap.error("--reextract-entities / --remeasure-speeches / "
                     "--reclassify-topics operate on the existing DB; they cannot "
                     "be combined with --update or --session")
        # data_dir is unused here (nothing is reloaded) but stays a required
        # positional so every loader invocation has the same shape.
        if args.reextract_entities:
            reextract_entities(args.db_path, period=args.period)
        if args.remeasure_speeches:
            remeasure_speeches(args.db_path, period=args.period)
        if args.reclassify_topics:
            # data_dir matters here after all: the iromány half of the pass reads
            # its text from the scraper's document mirror under it (TOPIC-8).
            reclassify_topics(args.db_path, period=args.period,
                              data_dir=args.data_dir)
    elif args.update:
        if args.session:
            ap.error("--session is only valid for a full build, not --update")
        update_database(args.data_dir, args.db_path,
                        skip_wordcloud=args.skip_wordcloud)
    else:
        build_database(args.data_dir, args.db_path, only_session=args.session,
                       skip_wordcloud=args.skip_wordcloud)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
