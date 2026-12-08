"""SQLite storage for the archive.

What is kept, and why each table exists:

* ``representatives`` / ``pages`` / ``page_representatives`` — the CSV, synced
  on every run (a page dropped from the CSV is marked inactive, never deleted).
* ``page_snapshots`` — the page's name, follower/like counts, verification and
  profile picture, once per crawl: follower growth over time comes for free.
* ``posts`` — one row per post, holding the **latest** normalised state.
* ``post_versions`` — every distinct *content* (text / media / links / shared
  post) a post has been seen with. Edits by the author show up as new versions;
  the first version is what was originally published (as far as we saw it).
* ``post_stats`` — reaction / comment / share / view counts, snapshotted
  whenever they change.
* ``post_raw`` — the raw Facebook JSON fragments of the post (zlib-compressed),
  stored with each new version and each permalink visit. Everything the field
  extraction does not (yet) understand is in here; ``fbarchive reparse``
  re-derives ``posts`` from it.
* ``media`` — every photo / video / thumbnail / link preview image, with the
  local file once downloaded (content-addressed by SHA-256, so a picture posted
  twice is stored once).
* ``comments`` — a *minimal* selection: every comment the page itself wrote (the
  "link in the first comment" pattern), the comment such a reply answers, and
  the top few others.
* ``runs`` / ``crawls`` — what each run did, per page, with its stop reason or
  error.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .extract import content_hash

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS representatives (
    rep_id      TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    extra_json  TEXT,
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS pages (
    page_url          TEXT PRIMARY KEY,   -- normalised URL from the CSV
    source_url        TEXT,
    fb_id             TEXT,               -- numeric profile/page id, once resolved
    delegate_page_id  TEXT,
    name              TEXT,
    active            INTEGER NOT NULL DEFAULT 1,
    status            TEXT,               -- ok | unavailable | error | blocked
    last_error        TEXT,
    added_at          TEXT,
    first_crawled_at  TEXT,
    last_crawled_at   TEXT,
    last_success_at   TEXT,
    oldest_reached_ts INTEGER,            -- the oldest post a timeline crawl got down to (--before auto)
    page_viewed_at    TEXT,               -- the page's own view last opened (its facts; weekly logged out)
    -- the history backfill (backfill.py): where in the plugin feed it got to
    backfill_cursor    TEXT,              -- the feed cursor of the next five posts to read
    backfill_cursor_at TEXT,              -- … saved then
    backfill_ts        INTEGER,           -- the oldest feed post it has gone past
    backfill_end       INTEGER,           -- 1: the feed has nothing older
    backfill_at        TEXT               -- its last turn on the page
);

CREATE TABLE IF NOT EXISTS page_representatives (
    page_url  TEXT NOT NULL REFERENCES pages(page_url),
    rep_id    TEXT NOT NULL REFERENCES representatives(rep_id),
    PRIMARY KEY (page_url, rep_id)
);

CREATE TABLE IF NOT EXISTS page_snapshots (
    id               INTEGER PRIMARY KEY,
    page_url         TEXT NOT NULL REFERENCES pages(page_url),
    fetched_at       TEXT NOT NULL,
    fb_id            TEXT,
    name             TEXT,
    followers        INTEGER,
    followers_text   TEXT,
    likes            INTEGER,
    likes_text       TEXT,
    verified         INTEGER,
    category         TEXT,
    profile_pic_url  TEXT,
    cover_photo_url  TEXT,
    raw_gz           BLOB
);
CREATE INDEX IF NOT EXISTS page_snapshots_page ON page_snapshots(page_url, fetched_at);

CREATE TABLE IF NOT EXISTS posts (
    post_key          TEXT PRIMARY KEY,   -- Facebook post id (or story id)
    page_url          TEXT NOT NULL REFERENCES pages(page_url),
    story_id          TEXT,
    post_id           TEXT,
    url               TEXT,
    created_ts        INTEGER,
    created_at        TEXT,
    author_id         TEXT,
    author_name       TEXT,
    is_page_author    INTEGER,            -- any archived page is among the authors
    author_count      INTEGER,            -- > 1: a collaborative post
    text              TEXT,
    title             TEXT,
    privacy           TEXT,
    actors_json       TEXT,
    mentions_json     TEXT,
    hashtags_json     TEXT,
    links_json        TEXT,
    link_cards_json   TEXT,
    attachments_json  TEXT,
    shared_json       TEXT,
    place_json        TEXT,
    tagged_json       TEXT,
    edit_count        INTEGER,
    media_count       INTEGER,
    reactions         INTEGER,
    reactions_json    TEXT,
    comments_count    INTEGER,
    shares            INTEGER,
    views             INTEGER,
    content_hash      TEXT,
    version_count     INTEGER NOT NULL DEFAULT 1,
    first_seen_at     TEXT NOT NULL,
    last_seen_at      TEXT NOT NULL,
    stats_at          TEXT,
    comments_fetched_at   TEXT,
    comments_fetch_count  INTEGER NOT NULL DEFAULT 0,
    unavailable_at    TEXT,               -- permalink said "content isn't available" (deleted/hidden)
    verified_at       TEXT,               -- last permalink check that found it
    normalized_json   TEXT
);
CREATE INDEX IF NOT EXISTS posts_page_created ON posts(page_url, created_ts);

-- Which pages a post was seen on. Usually one; a collaborative (co-authored)
-- post appears on every co-author's timeline, and a page's timeline can show
-- posts by others (e.g. ones it is tagged in).
CREATE TABLE IF NOT EXISTS post_pages (
    post_key       TEXT NOT NULL REFERENCES posts(post_key),
    page_url       TEXT NOT NULL REFERENCES pages(page_url),
    is_author      INTEGER,               -- the page is one of the post's authors
    first_seen_at  TEXT NOT NULL,
    last_seen_at   TEXT NOT NULL,
    PRIMARY KEY (post_key, page_url)
);
CREATE INDEX IF NOT EXISTS post_pages_page ON post_pages(page_url);

CREATE TABLE IF NOT EXISTS post_versions (
    id            INTEGER PRIMARY KEY,
    post_key      TEXT NOT NULL REFERENCES posts(post_key),
    version       INTEGER NOT NULL,
    seen_at       TEXT NOT NULL,
    content_hash  TEXT NOT NULL,
    text          TEXT,
    normalized_json TEXT,
    UNIQUE (post_key, version)
);

CREATE TABLE IF NOT EXISTS post_stats (
    id          INTEGER PRIMARY KEY,
    post_key    TEXT NOT NULL REFERENCES posts(post_key),
    fetched_at  TEXT NOT NULL,
    reactions   INTEGER,
    reactions_json TEXT,
    comments    INTEGER,
    shares      INTEGER,
    views       INTEGER
);
CREATE INDEX IF NOT EXISTS post_stats_post ON post_stats(post_key, fetched_at);

CREATE TABLE IF NOT EXISTS post_raw (
    id          INTEGER PRIMARY KEY,
    post_key    TEXT NOT NULL REFERENCES posts(post_key),
    fetched_at  TEXT NOT NULL,
    source      TEXT NOT NULL,           -- timeline | permalink | dialog
    version     INTEGER,
    raw_gz      BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS post_raw_post ON post_raw(post_key);

CREATE TABLE IF NOT EXISTS media (
    id            INTEGER PRIMARY KEY,
    post_key      TEXT REFERENCES posts(post_key),
    page_url      TEXT,
    media_key     TEXT NOT NULL,         -- Facebook media id, or a URL-path hash
    position      INTEGER,
    kind          TEXT,                  -- photo | video | link_image | profile_pic | cover_photo | …
    fb_id         TEXT,
    source_url    TEXT,                  -- image URL (signed, expires) or video URL
    fb_page_url   TEXT,                  -- the media's own facebook.com page
    width         INTEGER,
    height        INTEGER,
    alt_text      TEXT,
    duration_s    REAL,
    meta_json     TEXT,
    local_path    TEXT,                  -- relative to the data dir
    sha256        TEXT,
    mime          TEXT,
    bytes         INTEGER,
    downloaded_at TEXT,
    attempts      INTEGER NOT NULL DEFAULT 0,
    error         TEXT,
    video_path    TEXT,
    video_error   TEXT,
    first_seen_at TEXT,
    UNIQUE (post_key, media_key)
);
CREATE INDEX IF NOT EXISTS media_pending ON media(downloaded_at, attempts);

CREATE TABLE IF NOT EXISTS comments (
    comment_key     TEXT PRIMARY KEY,    -- legacy fbid, or the comment node id
    post_key        TEXT NOT NULL REFERENCES posts(post_key),
    comment_id      TEXT,
    parent_key      TEXT,
    author_id       TEXT,
    author_name     TEXT,
    author_url      TEXT,
    is_page_author  INTEGER NOT NULL DEFAULT 0,
    keep_reason     TEXT,                -- page_author | parent_of_page_reply | top
    created_ts      INTEGER,
    created_at      TEXT,
    text            TEXT,
    links_json      TEXT,
    images_json     TEXT,
    reactions       INTEGER,
    depth           INTEGER,
    url             TEXT,
    first_seen_at   TEXT NOT NULL,
    last_seen_at    TEXT NOT NULL,
    text_history_json TEXT,              -- earlier texts if the comment was edited
    raw_json        TEXT
);
CREATE INDEX IF NOT EXISTS comments_post ON comments(post_key);

CREATE TABLE IF NOT EXISTS runs (
    id            INTEGER PRIMARY KEY,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    mode          TEXT,
    account_id    TEXT,
    pages_total   INTEGER,
    pages_ok      INTEGER DEFAULT 0,
    pages_failed  INTEGER DEFAULT 0,
    posts_new     INTEGER DEFAULT 0,
    posts_changed INTEGER DEFAULT 0,
    comments_new  INTEGER DEFAULT 0,
    media_downloaded INTEGER DEFAULT 0,
    loads         INTEGER,            -- Facebook loads (pages, post pages, plugin + feed requests)
    pages_skipped INTEGER,            -- logged out: quiet pages not due this run (weekly turn)
    status        TEXT,
    error         TEXT
);

CREATE TABLE IF NOT EXISTS crawls (
    id            INTEGER PRIMARY KEY,
    run_id        INTEGER REFERENCES runs(id),
    page_url      TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT,
    stop_reason   TEXT,
    scrolls       INTEGER,
    posts_seen    INTEGER,
    posts_new     INTEGER,
    posts_changed INTEGER,
    comments_new  INTEGER,
    permalinks    INTEGER,
    media_downloaded INTEGER,
    loads         INTEGER,
    via           TEXT,               -- the exit it went through (exits.Exit.name)
    error         TEXT
);
CREATE INDEX IF NOT EXISTS crawls_page ON crawls(page_url, started_at);
"""


_REASON_RANK = {"top": 1, "parent_of_page_reply": 2, "page_author": 3}

# ``read_from`` of a post the history backfill read from the plugin feed's markup
# (fbarchive.feedposts), in its normalised JSON
FEED_READ = "plugin_feed"


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def ts_iso(ts: int | float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def gz(obj: Any) -> bytes:
    return zlib.compress(json.dumps(obj, ensure_ascii=False, default=str).encode(), 6)


def ungz(blob: bytes) -> Any:
    return json.loads(zlib.decompress(blob).decode())


def _j(v: Any) -> str | None:
    if v in (None, [], {}):
        return None
    return json.dumps(v, ensure_ascii=False)


def _norm_text(t: str | None) -> str:
    t = (t or "").strip()
    for tail in ("…", "...", "See more", "Továbbiak"):
        if t.endswith(tail):
            t = t[: -len(tail)].rstrip()
    return t


def same_content(old: dict, new: dict) -> bool:
    """Is ``new`` the same version as ``old``, possibly seen less completely?

    The timeline and the permalink page do not always carry the same amount of a
    post: an album shows its first few photos, a long text may arrive
    truncated, a shared post may be a bare reference. Treating each of those as an
    *edit* would flood ``post_versions`` with noise, so a sighting that is a
    subset (or prefix) of the stored one — or a superset of it — is the same
    version, enriched. Only a real difference is a new version."""
    if content_hash(old) == content_hash(new):
        return True
    ot, nt = _norm_text(old.get("text")), _norm_text(new.get("text"))
    if ot != nt and not (ot.startswith(nt) or nt.startswith(ot)):
        return False
    om = {m.get("key") for m in old.get("media") or []}
    nm = {m.get("key") for m in new.get("media") or []}
    if not (om <= nm or nm <= om):
        return False
    ol, nl = set(old.get("links") or []), set(new.get("links") or [])
    if not (ol <= nl or nl <= ol):
        return False
    osh = (old.get("shared") or {}).get("post_id") or (old.get("shared") or {}).get("story_id")
    nsh = (new.get("shared") or {}).get("post_id") or (new.get("shared") or {}).get("story_id")
    if osh and nsh and osh != nsh:
        return False
    return True


def enrich(old: dict, new: dict) -> dict:
    """Union of two sightings of the same version (see :func:`same_content`)."""
    merged = dict(new)
    for k, v in old.items():
        if merged.get(k) in (None, "", [], {}):
            merged[k] = v
    if len(_norm_text(old.get("text"))) > len(_norm_text(new.get("text"))):
        merged["text"] = old.get("text")
    keys = {m.get("key") for m in new.get("media") or []}
    merged["media"] = list(new.get("media") or []) + [
        m for m in old.get("media") or [] if m.get("key") not in keys]
    merged["links"] = list(dict.fromkeys((new.get("links") or []) + (old.get("links") or [])))
    return merged


class Store:
    def __init__(self, path: str | Path, *, threads: bool = False):
        """``threads``: the connection may be used from other threads than this
        one — through a :class:`SharedStore`, one call at a time."""
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path), timeout=60, check_same_thread=not threads)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self._migrate_columns()
        self.db.executescript(SCHEMA)
        self.db.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
                        (str(SCHEMA_VERSION),))
        # comments stored before extract_comment trusted Facebook's own depth: a
        # top-level comment could carry its own reply's id as "parent"
        self.db.execute("UPDATE comments SET parent_key = NULL "
                        "WHERE depth = 0 AND parent_key IS NOT NULL")
        # archives from before post_pages existed: every post was on its own page
        self.db.execute("""INSERT OR IGNORE INTO post_pages(post_key, page_url, is_author,
                             first_seen_at, last_seen_at)
                           SELECT post_key, page_url, is_page_author, first_seen_at, last_seen_at
                           FROM posts""")
        self.db.commit()

    # crawls of the history backfill (runs of mode 'backfill') are turns deep in a page's
    # feed, not crawls of the page: whatever asks how a page's latest crawl went skips them
    NOT_BACKFILL = "(run_id IS NULL OR run_id NOT IN (SELECT id FROM runs WHERE mode = 'backfill'))"

    # columns added after the first release; CREATE TABLE IF NOT EXISTS does not add them
    _ADDED_COLUMNS = {"posts": {"author_count": "INTEGER", "unavailable_at": "TEXT",
                                "verified_at": "TEXT"},
                      "pages": {"oldest_reached_ts": "INTEGER", "page_viewed_at": "TEXT",
                                "backfill_cursor": "TEXT", "backfill_cursor_at": "TEXT",
                                "backfill_ts": "INTEGER", "backfill_end": "INTEGER",
                                "backfill_at": "TEXT"},
                      "runs": {"loads": "INTEGER", "pages_skipped": "INTEGER"},
                      "crawls": {"loads": "INTEGER", "via": "TEXT"}}

    def _migrate_columns(self) -> None:
        for table, cols in self._ADDED_COLUMNS.items():
            have = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}
            if not have:
                continue                    # fresh DB: the schema creates it whole
            for name, typ in cols.items():
                if name not in have:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
                    if (table, name) == ("pages", "page_viewed_at"):
                        # every crawl so far opened the page itself: its last snapshot says when
                        self.db.execute("""UPDATE pages SET page_viewed_at =
                                             (SELECT max(s.fetched_at) FROM page_snapshots s
                                              WHERE s.page_url = pages.page_url)""")

    def close(self) -> None:
        self.db.close()

    def commit(self) -> None:
        self.db.commit()

    # --- pages / representatives ------------------------------------------

    def sync_pages(self, entries: Iterable) -> dict:
        """Mirror the CSV: upsert representatives and pages, link them, and mark
        pages no longer listed as inactive (their archive is kept)."""
        now = now_iso()
        entries = list(entries)
        urls = set()
        for e in entries:
            urls.add(e.url)
            self.db.execute(
                """INSERT INTO representatives(rep_id, name, extra_json, updated_at)
                   VALUES (?,?,?,?)
                   ON CONFLICT(rep_id) DO UPDATE SET name=excluded.name,
                     extra_json=excluded.extra_json, updated_at=excluded.updated_at""",
                (e.rep_id, e.rep_name, _j(e.extra), now))
            self.db.execute(
                """INSERT INTO pages(page_url, source_url, added_at, active) VALUES (?,?,?,1)
                   ON CONFLICT(page_url) DO UPDATE SET active=1, source_url=excluded.source_url""",
                (e.url, e.source_url, now))
            self.db.execute("INSERT OR IGNORE INTO page_representatives(page_url, rep_id) VALUES (?,?)",
                            (e.url, e.rep_id))
        # links that are no longer in the CSV
        for row in self.db.execute("SELECT page_url, rep_id FROM page_representatives").fetchall():
            if not any(e.url == row["page_url"] and e.rep_id == row["rep_id"] for e in entries):
                self.db.execute("DELETE FROM page_representatives WHERE page_url=? AND rep_id=?",
                                (row["page_url"], row["rep_id"]))
        deactivated = 0
        for row in self.db.execute("SELECT page_url FROM pages WHERE active=1").fetchall():
            if row["page_url"] not in urls:
                self.db.execute("UPDATE pages SET active=0 WHERE page_url=?", (row["page_url"],))
                deactivated += 1
        self.db.commit()
        return {"pages": len(urls), "deactivated": deactivated}

    def active_pages(self) -> list[sqlite3.Row]:
        """Active pages, least recently crawled first — so a run cut short by a
        page limit or a block resumes with the pages that waited longest."""
        return self.db.execute(
            """SELECT p.*, group_concat(r.name, ', ') AS rep_names,
                      group_concat(r.rep_id, ', ') AS rep_ids
               FROM pages p
               LEFT JOIN page_representatives pr ON pr.page_url = p.page_url
               LEFT JOIN representatives r ON r.rep_id = pr.rep_id
               WHERE p.active = 1
               GROUP BY p.page_url
               ORDER BY coalesce(p.last_crawled_at, '') ASC, p.page_url""").fetchall()

    def page(self, url: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM pages WHERE page_url=?", (url,)).fetchone()

    def update_page(self, url: str, **fields) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE pages SET {cols} WHERE page_url=?", (*fields.values(), url))

    def add_page_snapshot(self, url: str, info: dict) -> None:
        self.db.execute(
            """INSERT INTO page_snapshots(page_url, fetched_at, fb_id, name, followers,
                 followers_text, likes, likes_text, verified, category, profile_pic_url,
                 cover_photo_url, raw_gz) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (url, now_iso(), info.get("fb_id"), info.get("name"), info.get("followers"),
             info.get("followers_text"), info.get("likes"), info.get("likes_text"),
             None if info.get("verified") is None else int(bool(info["verified"])),
             info.get("category"), info.get("profile_pic_url"), info.get("cover_photo_url"),
             gz(info.get("raw")) if info.get("raw") else None))

    # --- posts ---------------------------------------------------------------

    def known_posts(self, page_url: str) -> dict[str, int | None]:
        return {r["post_key"]: r["created_ts"] for r in self.db.execute(
            "SELECT p.post_key, p.created_ts FROM posts p JOIN post_pages pp "
            "ON pp.post_key = p.post_key WHERE pp.page_url=?", (page_url,))}

    def post_locators(self, page_url: str) -> list[tuple[str, str | None, int | None]]:
        """``(post_key, url, created_ts)`` of every post seen on the page: what a
        logged-out crawl recognises its posts by (it sees links and times, not ids)."""
        return [(r["post_key"], r["url"], r["created_ts"]) for r in self.db.execute(
            "SELECT p.post_key, p.url, p.created_ts FROM posts p JOIN post_pages pp "
            "ON pp.post_key = p.post_key WHERE pp.page_url=?", (page_url,))]

    def post(self, post_key: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM posts WHERE post_key=?", (post_key,)).fetchone()

    def upsert_post(self, page_url: str, story: dict, raw: Any, *, source: str = "timeline",
                    page_ids: set[str] | None = None, force_raw: bool = False) -> str:
        """Record one sighting of a post. Returns ``new`` / ``changed`` /
        ``unchanged``."""
        now = now_iso()
        key = story["post_key"]
        row = self.post(key)
        stats = story.get("stats") or {}
        actors = story.get("actors") or []
        author = actors[0] if actors else {}
        ids = {a.get("id") for a in actors}
        is_author = None if not page_ids else int(bool(ids & page_ids))
        status = "unchanged"
        version = row["version_count"] if row else 1
        if row is None:
            status = "new"
            norm = story
        else:
            old = json.loads(row["normalized_json"] or "{}")
            from_feed, was_feed = (story.get("read_from") == FEED_READ,
                                   old.get("read_from") == FEED_READ)
            if from_feed and not was_feed:
                # the feed's reading of a post read in full before adds nothing (its
                # likes would even replace the reactions by type): only that it was
                # seen, and where (a collaborative post, on another page's feed)
                self.db.execute("UPDATE posts SET last_seen_at=? WHERE post_key=?", (now, key))
                self.db.execute(
                    """INSERT INTO post_pages(post_key, page_url, is_author, first_seen_at,
                         last_seen_at) VALUES (?,?,?,?,?)
                       ON CONFLICT(post_key, page_url) DO UPDATE SET last_seen_at=excluded.last_seen_at""",
                    (key, page_url, is_author, now, now))
                return "unchanged"
            if was_feed and not from_feed:
                # the first full read of a post the backfill read from the feed: the
                # fuller reading replaces the feed's (its spacing, emoji, a missing
                # link id differ), not an edit of the post
                norm = story
            elif same_content(old, story):
                norm = enrich(old, story)
            else:
                status = "changed"
                version += 1
                norm = story
        h = content_hash(norm)
        values = dict(
            page_url=page_url, story_id=norm.get("story_id"), post_id=norm.get("post_id"),
            url=norm.get("url"), created_ts=norm.get("created_ts"),
            created_at=ts_iso(norm.get("created_ts")), author_id=author.get("id"),
            author_name=author.get("name"), is_page_author=is_author, text=norm.get("text"),
            title=norm.get("title"), privacy=norm.get("privacy"), actors_json=_j(actors),
            mentions_json=_j(norm.get("mentions")), hashtags_json=_j(norm.get("hashtags")),
            links_json=_j(norm.get("links")), link_cards_json=_j(norm.get("link_cards")),
            attachments_json=_j(norm.get("attachments")), shared_json=_j(norm.get("shared")),
            place_json=_j(norm.get("place")), tagged_json=_j(norm.get("tagged")),
            edit_count=norm.get("edit_count"),
            author_count=len(actors) or None,
            media_count=max([len(norm.get("media") or [])] +
                            [a.get("media_total") or 0 for a in norm.get("attachments") or []]),
            content_hash=h, version_count=version, last_seen_at=now,
            normalized_json=json.dumps({k: v for k, v in norm.items() if k != "stats"},
                                       ensure_ascii=False),
        )
        if row is None:
            values.update(post_key=key, first_seen_at=now)
            cols = ", ".join(values)
            self.db.execute(f"INSERT INTO posts({cols}) VALUES ({', '.join('?' * len(values))})",
                            tuple(values.values()))
        else:
            if row["page_url"] != page_url:
                values.pop("page_url")       # keep the page it was first archived under
            if values.get("is_page_author") is None:
                values.pop("is_page_author")
            elif row["is_page_author"]:
                values["is_page_author"] = 1  # an author for any of its pages stays one
            cols = ", ".join(f"{k}=?" for k in values)
            self.db.execute(f"UPDATE posts SET {cols} WHERE post_key=?", (*values.values(), key))
        if status in ("new", "changed"):
            self.db.execute(
                """INSERT INTO post_versions(post_key, version, seen_at, content_hash, text,
                     normalized_json) VALUES (?,?,?,?,?,?)""",
                (key, version, now, h, norm.get("text"), values["normalized_json"]))
        elif row is not None and row["content_hash"] != h:
            # same version, more complete now: keep the version row in step
            self.db.execute(
                "UPDATE post_versions SET text=?, normalized_json=?, content_hash=? "
                "WHERE post_key=? AND version=?",
                (norm.get("text"), values["normalized_json"], h, key, version))
        if raw is not None and (status != "unchanged" or force_raw):
            self.db.execute(
                "INSERT INTO post_raw(post_key, fetched_at, source, version, raw_gz) VALUES (?,?,?,?,?)",
                (key, now, source, version, gz(raw)))
        self.db.execute(
            """INSERT INTO post_pages(post_key, page_url, is_author, first_seen_at, last_seen_at)
               VALUES (?,?,?,?,?)
               ON CONFLICT(post_key, page_url) DO UPDATE SET last_seen_at=excluded.last_seen_at,
                 is_author=coalesce(excluded.is_author, post_pages.is_author)""",
            (key, page_url, is_author, now, now))
        self._record_stats(key, stats, now, row)
        self._record_media(key, page_url, norm.get("media") or [], norm.get("link_cards") or [], now)
        return status

    def _record_stats(self, key: str, stats: dict, now: str, row) -> None:
        if not any(stats.get(k) is not None for k in ("reactions", "comments", "shares", "views")):
            return
        last = self.db.execute(
            "SELECT reactions, comments, shares, views, reactions_json FROM post_stats "
            "WHERE post_key=? ORDER BY id DESC LIMIT 1", (key,)).fetchone()
        rj = _j(stats.get("reaction_breakdown"))
        cur = (stats.get("reactions"), stats.get("comments"), stats.get("shares"),
               stats.get("views"), rj)
        merged = cur
        if last is not None:
            # a field missing from this sighting keeps its last known value
            merged = tuple(c if c is not None else last[i] for i, c in enumerate(cur))
        if last is None or tuple(last) != merged:
            self.db.execute(
                """INSERT INTO post_stats(post_key, fetched_at, reactions, reactions_json,
                     comments, shares, views) VALUES (?,?,?,?,?,?,?)""",
                (key, now, merged[0], merged[4], merged[1], merged[2], merged[3]))
        self.db.execute(
            "UPDATE posts SET reactions=?, reactions_json=?, comments_count=?, shares=?, views=?, "
            "stats_at=? WHERE post_key=?",
            (merged[0], merged[4], merged[1], merged[2], merged[3], now, key))

    def _record_media(self, key: str, page_url: str, media: list, cards: list, now: str) -> None:
        items = list(media)
        for c in cards:
            if c.get("image_url"):
                items.append({"key": "card:" + c["url"][:200], "kind": "link_image",
                              "image_url": c["image_url"], "position": len(items)})
        for m in items:
            meta = {k: v for k, v in m.items() if k in ("views", "title", "is_live", "has_dash",
                                                         "typename", "video_url")}
            existing = self.db.execute(
                "SELECT id, downloaded_at FROM media WHERE post_key=? AND media_key=?",
                (key, m["key"])).fetchone()
            src = m.get("image_url") or m.get("video_url")
            if existing is None:
                self.db.execute(
                    """INSERT INTO media(post_key, page_url, media_key, position, kind, fb_id,
                         source_url, fb_page_url, width, height, alt_text, duration_s, meta_json,
                         first_seen_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (key, page_url, m["key"], m.get("position"), m.get("kind"), m.get("fb_id"),
                     src, m.get("page_url"), m.get("width"), m.get("height"), m.get("alt_text"),
                     m.get("duration_s"), _j(meta), now))
            elif src:
                # CDN URLs are signed and expire: always keep the freshest one
                self.db.execute(
                    "UPDATE media SET source_url=?, meta_json=coalesce(?, meta_json), "
                    "alt_text=coalesce(alt_text, ?) WHERE id=?",
                    (src, _j(meta), m.get("alt_text"), existing["id"]))

    def add_profile_media(self, page_url: str, kind: str, url: str) -> None:
        """Profile / cover pictures are media without a post (post_key NULL)."""
        from hashlib import sha1
        from urllib.parse import urlparse
        mkey = f"{kind}:" + sha1(urlparse(url).path.encode()).hexdigest()[:16]
        exists = self.db.execute("SELECT id FROM media WHERE post_key IS NULL AND page_url=? AND media_key=?",
                                 (page_url, mkey)).fetchone()
        if exists:
            self.db.execute("UPDATE media SET source_url=? WHERE id=?", (url, exists["id"]))
        else:
            self.db.execute(
                "INSERT INTO media(post_key, page_url, media_key, kind, source_url, first_seen_at) "
                "VALUES (NULL,?,?,?,?,?)", (page_url, mkey, kind, url, now_iso()))

    def posts_needing_comments(self, page_url: str, now_ts: float, recheck_after_s: float,
                               limit: int, *, max_age_s: float = 0,
                               reread: bool = True) -> list[sqlite3.Row]:
        """Posts whose comments should be read now, newest first.

        A post's comments are read once it is ``recheck_after_s`` old (a day):
        authors often add the link or the context a while after posting. A
        younger post is read early too — and then once more at that age — unless
        there is nothing to wait for: it has no comments yet, or the timeline
        already showed the page's own comment under it. Posts older than
        ``max_age_s`` (0: no limit) are not read at all: that is history a
        backfill reached, not something to follow. ``reread=False`` (logged out,
        where each read is a post page load): a post read once is not read again."""
        cutoff = now_ts - max_age_s if max_age_s and max_age_s > 0 else None
        rows = self.db.execute(
            """SELECT p.*, EXISTS(SELECT 1 FROM comments c WHERE c.post_key = p.post_key
                                  AND c.is_page_author = 1) AS has_own_comment
               FROM posts p JOIN post_pages pp ON pp.post_key = p.post_key
               WHERE pp.page_url=? AND p.url IS NOT NULL
                 AND coalesce(pp.is_author, 1) = 1
                 AND p.comments_fetch_count < 2
                 AND (? IS NULL OR p.created_ts IS NULL OR p.created_ts >= ?)
               ORDER BY coalesce(p.created_ts, 0) DESC""", (page_url, cutoff, cutoff)).fetchall()
        out = []
        for r in rows:
            created = r["created_ts"]
            if r["comments_fetched_at"] is None:
                young = bool(created) and now_ts - created < recheck_after_s
                if young and (r["comments_count"] == 0 or r["has_own_comment"]):
                    continue                    # nothing to read before the day-old visit
                out.append(r)
            elif created and reread:
                fetched = datetime.fromisoformat(r["comments_fetched_at"]).timestamp()
                if fetched - created < recheck_after_s <= now_ts - created:
                    out.append(r)
            if len(out) >= limit:
                break
        return out

    def timeline_floor(self, page_url: str, isolated_s: float = 30 * 86400) -> int | None:
        """Where a resumed backfill (``--before auto``) starts: the oldest post a
        timeline crawl of the page has reached. Pages crawled before that was
        recorded fall back to the oldest archived post that is not isolated — a
        post pinned on top can be years older than the rest, and starting below
        it would skip everything in between (starting a little too late only
        re-reads known posts)."""
        row = self.page(page_url)
        if row is not None and row["oldest_reached_ts"]:
            return int(row["oldest_reached_ts"])
        ts = [r[0] for r in self.db.execute(
            """SELECT p.created_ts FROM posts p JOIN post_pages pp ON pp.post_key = p.post_key
               WHERE pp.page_url=? AND coalesce(pp.is_author, 1) = 1 AND p.created_ts IS NOT NULL
               ORDER BY p.created_ts""", (page_url,))]
        while len(ts) > 1 and ts[1] - ts[0] > isolated_s:
            ts.pop(0)
        return ts[0] if ts else None

    def mark_post_availability(self, post_key: str, *, available: bool) -> None:
        if available:
            self.db.execute("UPDATE posts SET unavailable_at=NULL WHERE post_key=?", (post_key,))
        else:
            self.db.execute("UPDATE posts SET unavailable_at=coalesce(unavailable_at, ?) "
                            "WHERE post_key=?", (now_iso(), post_key))

    def mark_verified(self, post_key: str) -> None:
        self.db.execute("UPDATE posts SET verified_at=? WHERE post_key=?", (now_iso(), post_key))

    def posts_to_verify(self, page_url: str, *, since_ts: float, limit: int) -> list[sqlite3.Row]:
        """Recent posts, least recently verified first."""
        return self.db.execute(
            """SELECT p.* FROM posts p JOIN post_pages pp ON pp.post_key = p.post_key
               WHERE pp.page_url=? AND p.url IS NOT NULL AND coalesce(p.created_ts, 0) >= ?
               ORDER BY coalesce(p.verified_at, '') ASC, p.created_ts DESC LIMIT ?""",
            (page_url, int(since_ts), limit)).fetchall()

    def mark_comments_fetched(self, post_key: str) -> None:
        self.db.execute(
            "UPDATE posts SET comments_fetched_at=?, comments_fetch_count=comments_fetch_count+1 "
            "WHERE post_key=?", (now_iso(), post_key))

    # --- comments -------------------------------------------------------------

    def save_comments(self, post_key: str, comments: list[dict], raws: dict[str, dict], *,
                      page_ids: set[str], top_n: int = 0, keep_names: bool = True,
                      author_replies: bool = False) -> int:
        """Apply the keep policy and store the survivors. Returns how many were new.

        By default only the page's own **top-level** comments are kept (where the
        "link is in the first comment"). ``author_replies`` also keeps the page's
        replies inside comment threads, plus the comment each one answers;
        ``top_n`` keeps the first ``top_n`` other top-level comments too (Facebook's
        "most relevant" order), counted per post across runs, so re-reading a post
        never grows its sample."""
        now = now_iso()
        # every author of a collaborative post counts as "the page" here
        post = self.post(post_key)
        page_ids = set(page_ids) | {a.get("id") for a in json.loads(
            (post["actors_json"] if post else None) or "[]") if a.get("id")}
        by_id = {c["comment_id"]: c for c in comments}
        keep: dict[str, str] = {}
        for c in comments:
            author_id = (c.get("author") or {}).get("id")
            if (author_id and author_id in page_ids) or c.get("is_original_poster"):
                pid = c.get("parent_id")
                depth = c.get("depth")
                is_reply = depth > 0 if isinstance(depth, int) else bool(pid)
                if is_reply and not author_replies:
                    continue                # a reply inside someone's thread
                keep[c["comment_id"]] = "page_author"
                if pid and pid in by_id and pid not in keep:
                    keep[pid] = "parent_of_page_reply"
        promoted = {self._ckey(by_id[cid]) for cid in keep}
        stored_top = sum(1 for (k,) in self.db.execute(
            "SELECT comment_key FROM comments WHERE post_key=? AND keep_reason='top'", (post_key,))
            if k not in promoted)       # a "top" comment now kept for a better reason frees its slot
        for c in comments:
            if stored_top >= top_n:
                break
            if c["comment_id"] in keep or not c.get("text") or c.get("depth", 0):
                continue
            exists = self.db.execute("SELECT 1 FROM comments WHERE comment_key=?",
                                     (self._ckey(c),)).fetchone()
            keep[c["comment_id"]] = "top"
            if not exists:
                stored_top += 1
        new = 0
        for cid, reason in keep.items():
            c = by_id[cid]
            if not (c.get("text") or c.get("images") or c.get("links")):
                continue
            author = c.get("author") or {}
            is_page = int(reason == "page_author")
            name, aid, aurl = author.get("name"), author.get("id"), author.get("url")
            raw = raws.get(cid)
            if not keep_names and not is_page:
                name = aid = aurl = None
                raw = None
            ckey = self._ckey(c)
            row = self.db.execute("SELECT text, text_history_json, keep_reason FROM comments "
                                  "WHERE comment_key=?", (ckey,)).fetchone()
            parent_key = None
            if c.get("parent_id") and c["parent_id"] in by_id:
                parent_key = self._ckey(by_id[c["parent_id"]])
            elif c.get("parent_id"):
                parent_key = c["parent_id"]
            if row is None:
                new += 1
                self.db.execute(
                    """INSERT INTO comments(comment_key, post_key, comment_id, parent_key, author_id,
                         author_name, author_url, is_page_author, keep_reason, created_ts, created_at,
                         text, links_json, images_json, reactions, depth, url, first_seen_at,
                         last_seen_at, raw_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (ckey, post_key, cid, parent_key, aid, name, aurl, is_page, reason,
                     c.get("created_ts"), ts_iso(c.get("created_ts")), c.get("text"),
                     _j(c.get("links")), _j(c.get("images")), c.get("reactions"), c.get("depth"),
                     c.get("url"), now, now, _j(raw)))
            else:
                history = json.loads(row["text_history_json"] or "[]")
                if c.get("text") and row["text"] and c["text"] != row["text"]:
                    history.append({"text": row["text"], "replaced_at": now})
                # a "top" comment the page later answered becomes context for that answer
                if _REASON_RANK.get(reason, 0) < _REASON_RANK.get(row["keep_reason"], 0):
                    reason = row["keep_reason"]
                self.db.execute(
                    """UPDATE comments SET text=coalesce(?, text), reactions=coalesce(?, reactions),
                         links_json=coalesce(?, links_json), last_seen_at=?, text_history_json=?,
                         keep_reason=?, is_page_author=max(is_page_author, ?),
                         parent_key=coalesce(parent_key, ?)
                       WHERE comment_key=?""",
                    (c.get("text"), c.get("reactions"), _j(c.get("links")), now, _j(history),
                     reason, is_page, parent_key, ckey))
        return new

    def prune_comments(self, *, top_n: int = 0, author_replies: bool = False,
                       dry_run: bool = False) -> dict[str, int]:
        """Drop stored comments the keep policy no longer allows (e.g. ones kept
        under an earlier, wider policy). ``top_n > 0`` leaves "top" comments alone:
        which ones were the first N is not recorded."""
        rules = {}
        if top_n <= 0:
            rules["others"] = "keep_reason = 'top'"
        if not author_replies:
            rules["answered"] = "keep_reason = 'parent_of_page_reply'"
            rules["page_replies"] = ("keep_reason = 'page_author' AND coalesce(depth, "
                                     "CASE WHEN parent_key IS NULL THEN 0 ELSE 1 END) > 0")
        counts = {}
        for name, where in rules.items():
            counts[name] = self.db.execute(f"SELECT count(*) FROM comments WHERE {where}").fetchone()[0]
            if not dry_run:
                self.db.execute(f"DELETE FROM comments WHERE {where}")
        if not dry_run:
            self.db.commit()
        return counts

    @staticmethod
    def _ckey(c: dict) -> str:
        return str(c.get("legacy_fbid") or c["comment_id"])

    # --- media downloads ------------------------------------------------------

    def pending_media(self, page_url: str | None = None, limit: int = 500,
                      max_attempts: int = 3) -> list[sqlite3.Row]:
        # A video's source_url is its thumbnail image whenever Facebook gave one (the
        # video file itself is meta_json.video_url, fetched by pending_videos):
        # only skip the rows where it *is* the video.
        q = ("SELECT * FROM media WHERE downloaded_at IS NULL AND source_url IS NOT NULL "
             "AND attempts < ? AND (kind != 'video' OR (source_url NOT LIKE '%.mp4%' "
             "AND source_url IS NOT json_extract(meta_json, '$.video_url')))")
        args: list = [max_attempts]
        if page_url:
            q += " AND page_url=?"
            args.append(page_url)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return self.db.execute(q, args).fetchall()

    def pending_videos(self, page_url: str | None = None, limit: int = 20) -> list[sqlite3.Row]:
        q = """SELECT m.*, p.url AS post_url FROM media m JOIN posts p ON p.post_key = m.post_key
               WHERE m.kind='video' AND m.video_path IS NULL AND m.video_error IS NULL"""
        args: list = []
        if page_url:
            q += " AND m.page_url=?"
            args.append(page_url)
        q += " ORDER BY m.id DESC LIMIT ?"
        args.append(limit)
        return self.db.execute(q, args).fetchall()

    def media_done(self, media_id: int, *, local_path: str, sha256: str, mime: str | None,
                   size: int) -> None:
        self.db.execute(
            "UPDATE media SET local_path=?, sha256=?, mime=?, bytes=?, downloaded_at=?, "
            "attempts=attempts+1, error=NULL WHERE id=?",
            (local_path, sha256, mime, size, now_iso(), media_id))

    def media_failed(self, media_id: int, error: str) -> None:
        self.db.execute("UPDATE media SET attempts=attempts+1, error=? WHERE id=?",
                        (error[:500], media_id))

    def video_result(self, media_id: int, *, path: str | None = None, error: str | None = None) -> None:
        self.db.execute("UPDATE media SET video_path=?, video_error=? WHERE id=?",
                        (path, error[:500] if error else None, media_id))

    # --- runs -----------------------------------------------------------------

    def page_activity(self) -> dict[str, tuple[int | None, str | None]]:
        """Per page: the creation time of the newest post archived on it (its own
        or one its timeline shows), and why its latest successful crawl stopped."""
        newest = dict(self.db.execute(
            """SELECT pp.page_url, max(p.created_ts) FROM post_pages pp
               JOIN posts p ON p.post_key = pp.post_key GROUP BY pp.page_url"""))
        for url, ts in self.db.execute("SELECT page_url, max(created_ts) FROM posts GROUP BY page_url"):
            if ts is not None and (newest.get(url) or 0) < ts:
                newest[url] = ts
        stops = dict(self.db.execute(
            """SELECT page_url, stop_reason FROM crawls WHERE id IN
                 (SELECT max(id) FROM crawls WHERE status='ok' AND """ + self.NOT_BACKFILL
            + " GROUP BY page_url)"))
        return {url: (newest.get(url), stops.get(url)) for url in set(newest) | set(stops)}

    # the pages a logged-out crawl has read the plugin feed of: such a crawl's scrolls
    # are the feed pages it read (0 when the plugin gave no timeline). Logged in,
    # scrolls are the timeline's, which a page without a plugin feed has too.
    _FEED_READ = ("SELECT DISTINCT c.page_url FROM crawls c JOIN runs r ON r.id = c.run_id "
                  "WHERE r.account_id IS NULL AND c.scrolls > 0")

    # … or whose plugin feed answered with posts, scrolled or not (the backfill's pages)
    _FEED_ANSWERED = ("SELECT DISTINCT c.page_url FROM crawls c JOIN runs r ON r.id = c.run_id "
                      "WHERE r.account_id IS NULL AND (c.scrolls > 0 OR c.posts_seen > 0)")

    def pages_with_feed(self) -> set[str]:
        """The pages whose plugin feed a logged-out crawl has read, ever. A later
        crawl that got no timeline does not make one a page without a feed: a login
        wall can let the plugin answer with an empty one (2026-12-04)."""
        return {r[0] for r in self.db.execute(self._FEED_READ)}

    def feed_read(self, page_url: str) -> bool:
        """A logged-out crawl has read this page's plugin feed (see :meth:`pages_with_feed`)."""
        return self.db.execute(self._FEED_READ + " AND c.page_url=? LIMIT 1",
                               (page_url,)).fetchone() is not None

    # --- the history backfill (backfill.py) ---------------------------------

    def backfill_frontier(self, page_row) -> int | None:
        """How far back the page's archive reaches: the oldest feed post the
        backfill has gone past, or — before its first turn — where the daily crawl
        got down to (:meth:`timeline_floor`, which skips an old pinned post).
        None: nothing archived yet."""
        if page_row["backfill_ts"]:
            return int(page_row["backfill_ts"])
        return self.timeline_floor(page_row["page_url"])

    def backfill_pages(self, until_ts: int) -> list[tuple[sqlite3.Row, int | None]]:
        """The active pages whose archive does not reach back to ``until_ts`` yet,
        each with its frontier (:meth:`backfill_frontier`), the newest frontier
        first — so the archive grows back evenly in time across the pages. Not the
        pages whose feed has nothing older (``backfill_end``), nor the ones not
        available, nor those whose plugin feed no crawl has read yet (no feed — a
        personal profile, a page gone — or not crawled yet: the daily crawl tells).
        Here a feed whose first answer held every post the crawl wanted counts as
        read too (no scroll: :meth:`pages_with_feed` would leave it out)."""
        rows = self.db.execute(
            """SELECT p.*, group_concat(r.name, ', ') AS rep_names,
                      group_concat(r.rep_id, ', ') AS rep_ids
               FROM pages p
               LEFT JOIN page_representatives pr ON pr.page_url = p.page_url
               LEFT JOIN representatives r ON r.rep_id = pr.rep_id
               WHERE p.active = 1 AND coalesce(p.backfill_end, 0) = 0
                 AND coalesce(p.status, '') != 'unavailable'
               GROUP BY p.page_url ORDER BY p.page_url""").fetchall()
        fed = {r[0] for r in self.db.execute(self._FEED_ANSWERED)}
        out = []
        for r in rows:
            if r["page_url"] not in fed:
                continue
            frontier = self.backfill_frontier(r)
            if frontier is None or frontier > until_ts:
                out.append((r, frontier))
        out.sort(key=lambda rf: -(rf[1] if rf[1] is not None else float("inf")))
        return out

    def backfill_loads(self, since_iso: str) -> dict[str | None, int]:
        """The Facebook loads the backfill has spent since then, per exit (``via``)."""
        return {via: int(n or 0) for via, n in self.db.execute(
            """SELECT c.via, sum(c.loads) FROM crawls c JOIN runs r ON r.id = c.run_id
               WHERE r.mode = 'backfill' AND c.started_at >= ? GROUP BY c.via""",
            (since_iso,))}

    def last_pass(self) -> sqlite3.Row | None:
        """The latest pass over the pages (mode ``run``), however it ended."""
        return self.db.execute("SELECT * FROM runs WHERE mode='run' ORDER BY id DESC LIMIT 1"
                               ).fetchone()

    def backfill_progress(self, until_ts: int) -> dict:
        """Where the backfill stands, for ``status``."""
        active = self.db.execute("SELECT count(*) FROM pages WHERE active=1").fetchone()[0]
        left = self.backfill_pages(until_ts)
        fronts = sorted(f for _, f in left if f is not None)
        return {"pages": active, "left": len(left),
                "never": sum(1 for r, _ in left if not r["backfill_at"]),
                "oldest_frontier": fronts[0] if fronts else None,
                "median_frontier": fronts[len(fronts) // 2] if fronts else None,
                "newest_frontier": fronts[-1] if fronts else None,
                "posts_from_feed": self.db.execute(
                    "SELECT count(DISTINCT post_key) FROM post_raw WHERE source='plugin'"
                ).fetchone()[0]}

    def last_full_run(self) -> sqlite3.Row | None:
        """The latest crawl that covered every active page and finished ok
        (pages that failed in it still count: a run is not redone for them)."""
        return self.db.execute(
            """SELECT * FROM runs WHERE mode='run' AND status='ok'
                 AND pages_total >= (SELECT count(*) FROM pages WHERE active=1)
               ORDER BY id DESC LIMIT 1""").fetchone()

    def start_run(self, mode: str, pages_total: int, account_id: str | None) -> int:
        cur = self.db.execute(
            "INSERT INTO runs(started_at, mode, pages_total, account_id, status) VALUES (?,?,?,?,?)",
            (now_iso(), mode, pages_total, account_id, "running"))
        self.db.commit()
        return cur.lastrowid

    def finish_run(self, run_id: int, status: str, error: str | None = None, **counts) -> None:
        cols = ", ".join(f"{k}=?" for k in counts)
        sql = "UPDATE runs SET finished_at=?, status=?, error=?" + (f", {cols}" if cols else "") + " WHERE id=?"
        self.db.execute(sql, (now_iso(), status, error, *counts.values(), run_id))
        self.db.commit()

    def start_crawl(self, run_id: int | None, page_url: str, via: str | None = None) -> int:
        cur = self.db.execute(
            "INSERT INTO crawls(run_id, page_url, started_at, status, via) VALUES (?,?,?,?,?)",
            (run_id, page_url, now_iso(), "running", via))
        return cur.lastrowid

    def exits_of_run(self, run_id: int) -> list[sqlite3.Row]:
        """Per exit the run went through: its pages, their loads, and how many were
        blocked (``via`` is NULL for crawls before it was recorded)."""
        return self.db.execute(
            """SELECT via, count(*) AS pages, sum(loads) AS loads,
                      sum(status = 'blocked') AS blocked
               FROM crawls WHERE run_id=? GROUP BY via ORDER BY via""", (run_id,)).fetchall()

    def finish_crawl(self, crawl_id: int, **fields) -> None:
        fields["finished_at"] = now_iso()
        cols = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE crawls SET {cols} WHERE id=?", (*fields.values(), crawl_id))
        self.db.commit()


class SharedStore:
    """A :class:`Store` (opened with ``threads=True``) that the exits of one run
    use at the same time, one call at a time. Every call is short — the waiting
    is the browsers' — so they hardly ever queue for it.

    The exits share one connection, and so its transaction: one exit's commit
    also commits what another has written so far. Nothing depends on a page's
    writes being one transaction (a crawl commits as it goes; a failed page keeps
    what it stored)."""

    def __init__(self, store: Store):
        self._store = store
        self._lock = threading.RLock()

    def __getattr__(self, name: str):
        attr = getattr(self._store, name)
        if not callable(attr):
            return attr

        def locked(*args, **kwargs):
            with self._lock:
                return attr(*args, **kwargs)
        return locked
