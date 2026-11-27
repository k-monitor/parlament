"""The UI's full-text search index.

A separate SQLite file (``<data>/ui-index.db``) that the UI builds and keeps
current by itself, so the UI never writes the archiver's database and the index
can be deleted at any time (it is rebuilt on the next start).

What is searchable, per post:

* ``text``  — the post's own text, exactly as archived, so FTS ``highlight()``
  returns the whole post with the matches marked;
* ``extra`` — the title, hashtags, link previews (title, description, source,
  URL), the shared post's text, the place, and **the page's own comments** (the
  "link in the first comment" pattern). Other people's comments are shown in the
  post view but deliberately not indexed: they were written by private persons.

The tokenizer folds diacritics (``migracio`` finds ``migráció``) and every typed
word is a prefix query (``migráci`` finds ``migrációs``, ``migrációról``):
Hungarian is agglutinative, and SQLite has no Hungarian stemmer.

Freshness: a post is re-indexed when its ``content_hash`` or ``last_seen_at``
differs from what was indexed (``fbarchive reparse`` changes the former, every
re-sighting the latter), or the page's own comments under it changed.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from ..pages import _slug

logger = logging.getLogger(__name__)

# Bump when what goes into the index changes: the index is then rebuilt.
INDEX_VERSION = "1"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS doc (
    id        INTEGER PRIMARY KEY,          -- = doc_fts.rowid
    post_key  TEXT NOT NULL UNIQUE,
    stamp     TEXT NOT NULL                 -- content_hash|last_seen_at when indexed
);
CREATE VIRTUAL TABLE IF NOT EXISTS doc_fts USING fts5(
    text, extra, tokenize = 'unicode61 remove_diacritics 2'
);
-- The representatives' party / mandate / status, read out of the CSV's free-form
-- extra columns (whatever they were called) so that SQL can filter and group on them.
CREATE TABLE IF NOT EXISTS rep_info (
    rep_id    TEXT PRIMARY KEY,
    name      TEXT,
    party     TEXT,
    mandate   TEXT,
    status    TEXT,
    resigned  INTEGER NOT NULL DEFAULT 0
);
"""

_PARTY_KEYS = {"group", "party", "frakcio", "part", "faction", "partja", "frakcioja"}
_MANDATE_KEYS = {"mandate", "mandatum", "constituency", "valasztokerulet", "oevk", "district"}
_STATUS_KEYS = {"status", "statusz", "allapot"}
_RESIGNED_RE = re.compile(r"resign|lemond|megsz[uű]n|former|elhuny|died|deceased|inactive", re.I)


def rep_fields(extra_json: str | None) -> dict:
    """party / mandate / status out of a representative's extra CSV columns."""
    try:
        extra = json.loads(extra_json) if extra_json else {}
    except ValueError:
        extra = {}
    out = {"party": None, "mandate": None, "status": None}
    for key, value in extra.items():
        slug = _slug(key)
        for field, keys in (("party", _PARTY_KEYS), ("mandate", _MANDATE_KEYS),
                            ("status", _STATUS_KEYS)):
            if slug in keys and out[field] is None and str(value).strip():
                out[field] = str(value).strip()
    out["resigned"] = int(bool(out["status"] and _RESIGNED_RE.search(out["status"])))
    return out


def connect(index_path: Path, archive_path: Path) -> sqlite3.Connection:
    """A connection to the index with the archive attached read-only as ``a``."""
    conn = sqlite3.connect(Path(index_path).resolve().as_uri(), uri=True, timeout=30,
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.create_function("fbx_contains", 2, contains_exactly, deterministic=True)
    conn.execute("ATTACH DATABASE ? AS a", (Path(archive_path).resolve().as_uri() + "?mode=ro",))
    return conn


def _loads(v):
    try:
        return json.loads(v) if v else None
    except ValueError:
        return None


def document(row: sqlite3.Row, page_comments: list[str]) -> tuple[str, str]:
    """(text, extra) — the two indexed columns of one post."""
    parts: list[str] = []
    if row["title"]:
        parts.append(row["title"])
    parts += ["#" + h for h in _loads(row["hashtags_json"]) or []]
    for card in _loads(row["link_cards_json"]) or []:
        parts += [card.get(k) for k in ("title", "description", "source", "url") if card.get(k)]
    parts += [u for u in _loads(row["links_json"]) or []]
    shared = _loads(row["shared_json"]) or {}
    if shared.get("text"):
        parts.append(shared["text"])
    parts += [a.get("name") for a in shared.get("actors") or [] if isinstance(a, dict) and a.get("name")]
    place = _loads(row["place_json"]) or {}
    if place.get("name"):
        parts.append(place["name"])
    parts += [c for c in page_comments if c]
    return row["text"] or "", "\n".join(parts)


class SearchIndex:
    """Owns the index file: builds it, refreshes it, reports how far it got."""

    def __init__(self, index_path: Path, archive_path: Path):
        self.index_path = Path(index_path)
        self.archive_path = Path(archive_path)
        self._lock = threading.Lock()
        self.status: dict = {"indexed": 0, "pending": 0, "building": False,
                             "last_refresh": None, "error": None}
        self._ensure_schema()

    def connect(self) -> sqlite3.Connection:
        return connect(self.index_path, self.archive_path)

    def _ensure_schema(self) -> None:
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.index_path), timeout=30)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            have = conn.execute("SELECT name FROM sqlite_master WHERE name='meta'").fetchone()
            version = have and conn.execute(
                "SELECT value FROM meta WHERE key='index_version'").fetchone()
            if have and (not version or version[0] != INDEX_VERSION):
                logger.info("search index format changed: rebuilding %s", self.index_path)
                conn.executescript("DROP TABLE IF EXISTS doc_fts; DROP TABLE IF EXISTS doc; "
                                   "DROP TABLE IF EXISTS rep_info; DROP TABLE IF EXISTS meta;")
            conn.executescript(SCHEMA)
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('index_version', ?)",
                         (INDEX_VERSION,))
            conn.commit()
        finally:
            conn.close()

    # -- refresh ---------------------------------------------------------------

    def refresh(self, batch: int = 300) -> int:
        """Bring the index up to date with the archive; returns posts (re)indexed."""
        if not self._lock.acquire(blocking=False):
            return 0                        # a refresh is already running
        conn = None
        try:
            conn = self.connect()
            self._refresh_reps(conn)
            done = self._refresh_docs(conn, batch)
            self.status.update(last_refresh=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                               error=None)
            return done
        except sqlite3.Error as e:
            # e.g. the archiver holding a write lock for long: try again next time
            logger.warning("search index refresh failed: %s", e)
            self.status["error"] = str(e)
            return 0
        finally:
            self.status["building"] = False
            if conn is not None:
                conn.close()
            self._lock.release()

    def _refresh_reps(self, conn: sqlite3.Connection) -> None:
        want = []
        for r in conn.execute("SELECT rep_id, name, extra_json FROM a.representatives ORDER BY rep_id"):
            f = rep_fields(r["extra_json"])
            want.append((r["rep_id"], r["name"], f["party"], f["mandate"], f["status"], f["resigned"]))
        have = [tuple(r) for r in conn.execute(
            "SELECT rep_id, name, party, mandate, status, resigned FROM rep_info ORDER BY rep_id")]
        if want != have:
            conn.execute("DELETE FROM rep_info")
            conn.executemany("INSERT INTO rep_info(rep_id, name, party, mandate, status, resigned) "
                             "VALUES (?,?,?,?,?,?)", want)
            conn.commit()

    # What a post's index entry depends on: its content (hash), its last sighting
    # (an enriched re-sighting can add link previews without an edit), and the
    # page's own comments under it. Equal stamps = nothing to re-index.
    _STAMPED = """
        SELECT p.*, coalesce(p.content_hash, '') || '|' || p.last_seen_at || '|'
                    || coalesce(pc.seen, '') AS stamp
        FROM a.posts p
        LEFT JOIN (SELECT post_key, max(last_seen_at) || ':' || count(*) AS seen
                   FROM a.comments WHERE is_page_author = 1 GROUP BY post_key) pc
          ON pc.post_key = p.post_key"""

    def _refresh_docs(self, conn: sqlite3.Connection, batch: int) -> int:
        stale = [r[0] for r in conn.execute(
            f"""SELECT s.post_key FROM ({self._STAMPED}) s
                LEFT JOIN doc d ON d.post_key = s.post_key
                WHERE d.stamp IS NOT s.stamp""")]
        total = conn.execute("SELECT count(*) FROM a.posts").fetchone()[0]
        self.status.update(pending=len(stale), building=bool(stale),
                           indexed=max(0, total - len(stale)))
        done = 0
        for i in range(0, len(stale), batch):
            keys = stale[i:i + batch]
            qs = ",".join("?" * len(keys))
            comments: dict[str, list[str]] = {}
            for c in conn.execute(
                    f"""SELECT post_key, text FROM a.comments
                        WHERE is_page_author = 1 AND post_key IN ({qs})
                        ORDER BY created_ts""", keys):
                comments.setdefault(c["post_key"], []).append(c["text"])
            rows = conn.execute(f"SELECT * FROM ({self._STAMPED}) WHERE post_key IN ({qs})",
                                keys).fetchall()
            for row in rows:
                text, extra = document(row, comments.get(row["post_key"], []))
                found = conn.execute("SELECT id FROM doc WHERE post_key=?",
                                     (row["post_key"],)).fetchone()
                if found:
                    doc_id = found[0]
                    conn.execute("UPDATE doc SET stamp=? WHERE id=?", (row["stamp"], doc_id))
                    conn.execute("DELETE FROM doc_fts WHERE rowid=?", (doc_id,))
                else:
                    doc_id = conn.execute("INSERT INTO doc(post_key, stamp) VALUES (?,?)",
                                          (row["post_key"], row["stamp"])).lastrowid
                conn.execute("INSERT INTO doc_fts(rowid, text, extra) VALUES (?,?,?)",
                             (doc_id, text, extra))
            conn.commit()
            done += len(rows)
            self.status.update(indexed=self.status["indexed"] + len(rows),
                               pending=max(0, len(stale) - done))
        # posts gone from the archive (a replaced or rebuilt archive)
        if conn.execute("SELECT count(*) FROM doc").fetchone()[0] > total:
            gone = [r[0] for r in conn.execute(
                "SELECT id FROM doc WHERE post_key NOT IN (SELECT post_key FROM a.posts)")]
            for doc_id in gone:
                conn.execute("DELETE FROM doc_fts WHERE rowid=?", (doc_id,))
                conn.execute("DELETE FROM doc WHERE id=?", (doc_id,))
            conn.commit()
        if done:
            logger.info("search index: %d posts (re)indexed", done)
        return done

    def run_forever(self, interval_s: float, stop: threading.Event) -> None:
        """The background refresher: now, then every ``interval_s``."""
        while True:
            started = time.monotonic()
            self.refresh()
            if stop.wait(max(1.0, interval_s - (time.monotonic() - started))):
                return


# --- the search box ---------------------------------------------------------

_QUERY_RE = re.compile(r'(-?)"([^"]*)"?|(\S+)')


def _term(s: str, prefix: bool) -> str | None:
    s = s.strip()
    if not re.search(r"\w", s):
        return None                         # punctuation only: nothing to match
    return '"' + s.replace('"', '""') + '"' + ("*" if prefix else "")


def parse_query(q: str | None) -> tuple[list[list[tuple[str, bool]]], list[tuple[str, bool]]]:
    """The search box → (AND-ed groups of OR-ed terms, excluded terms); a term is
    ``(text as typed, is_prefix)``. Words are prefix terms, ``"…"`` an exact
    phrase, ``-szó`` / ``-"…"`` excludes, ``OR`` / ``VAGY`` between two terms
    makes either do."""
    groups: list[list[tuple[str, bool]]] = []
    nots: list[tuple[str, bool]] = []
    want_or = False
    for m in _QUERY_RE.finditer(q or ""):
        neg, phrase, word = m.group(1), m.group(2), m.group(3)
        if word is not None:
            if word in ("OR", "VAGY", "|"):
                want_or = bool(groups)
                continue
            neg = "-" if word.startswith("-") and len(word) > 1 else ""
            term = ((word[1:] if neg else word).strip(), True)
        else:
            term = (phrase.strip(), False)
        if not re.search(r"\w", term[0]):
            continue
        if neg:
            nots.append(term)
        elif want_or:
            groups[-1].append(term)
        else:
            groups.append([term])
        want_or = False
    return groups, nots


def fts_query(q: str | None, columns: list[str] | None = None) -> str | None:
    """The search box → an FTS5 MATCH expression (``None`` when there is nothing to
    match on), optionally limited to some of the indexed ``columns``. Every term
    is quoted, so no input can be an FTS syntax error."""
    groups, nots = parse_query(q)
    if not groups:
        return None
    def fmt(group):
        terms = [_term(t, prefix) for t, prefix in group]
        return f"({' OR '.join(terms)})" if len(terms) > 1 else terms[0]
    expr = " AND ".join(fmt(g) for g in groups)
    for t, prefix in nots:
        expr = f"({expr}) NOT {_term(t, prefix)}"
    if columns:
        expr = "{" + " ".join(columns) + "} : (" + expr + ")"
    return expr


def contains_exactly(haystack: str | None, needle: str | None) -> int:
    """Accent-sensitive, case-insensitive substring test (``fbx_contains`` in SQL):
    the index folds diacritics, so "kép" also matches "kep"; this tells them apart."""
    if not haystack or not needle:
        return 0
    norm = lambda t: unicodedata.normalize("NFC", t).casefold()   # noqa: E731
    return int(norm(needle) in norm(haystack))
