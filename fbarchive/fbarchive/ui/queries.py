"""What the UI's JSON API answers: every query runs on an index connection (see
:mod:`.index`) with the archive attached read-only as ``a``.

Filters (query-string parameters, all optional, all combinable):

    q        search text (see :func:`.index.parse_query`)
    in       where to search: text (the post), extra (links, previews, the page's own
             comments); repeatable, default both
    exact    1: accent-sensitive (the index itself folds diacritics)
    rep      representative id; repeatable / comma-separated
    party    party (the CSV's group/frakció column); repeatable
    page     page URL (normalised form); repeatable
    from/to  YYYY-MM-DD, inclusive, Budapest time
    has      link, photo, video, shared, pagecomment; repeatable — all must hold
    flag     edited, deleted, collab; repeatable — all must hold
    author   own (the page wrote it) | others (shown on the page, written by someone else)
    sort     relevance (default with q) | new (default) | old | reactions | comments | shares | views
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from .index import fts_query, parse_query

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Europe/Budapest")
except Exception:                           # pragma: no cover - no tzdata
    TZ = timezone(timedelta(hours=1))

# Parlamonitor's faction colours (backend/app/loader.py), so the two look alike.
PARTY_COLORS = {
    "Fidesz": "#FF6A13", "KDNP": "#0B4C8C", "TISZA": "#00A6A6", "Tisza": "#00A6A6",
    "DK": "#1E5BC6", "Jobbik": "#5A3B1C", "MSZP": "#C8102E", "Momentum": "#8E44AD",
    "LMP": "#3DA639", "Párbeszéd": "#1B9E77", "Mi Hazánk": "#2E5E2E", "független": "#888888",
}
_FALLBACK = ["#7F8C8D", "#D35400", "#16A085", "#9B59B6", "#2C3E50", "#E67E22", "#27AE60"]

SORTS = {
    "new": "p.created_ts IS NULL, p.created_ts DESC, p.post_key",
    "old": "p.created_ts IS NULL, p.created_ts ASC, p.post_key",
    "reactions": "coalesce(p.reactions, -1) DESC, p.created_ts DESC, p.post_key",
    "comments": "coalesce(p.comments_count, -1) DESC, p.created_ts DESC, p.post_key",
    "shares": "coalesce(p.shares, -1) DESC, p.created_ts DESC, p.post_key",
    "views": "coalesce(p.views, -1) DESC, p.created_ts DESC, p.post_key",
    # weights: the post's own text counts ~3× a match in its links / author comments
    "relevance": "bm25(doc_fts, 1.0, 0.35), p.created_ts DESC, p.post_key",
}


class BadRequest(ValueError):
    pass


def _loads(v):
    try:
        return json.loads(v) if v else None
    except ValueError:
        return None


def _many(params: dict, key: str) -> list[str]:
    out: list[str] = []
    for v in params.get(key, []):
        out += [x.strip() for x in v.split(",") if x.strip()]
    return list(dict.fromkeys(out))


def _one(params: dict, key: str, default: str = "") -> str:
    v = params.get(key)
    return v[0].strip() if v else default


def _day_start_ts(text: str, plus_days: int = 0) -> int:
    try:
        d = date.fromisoformat(text)
    except ValueError:
        raise BadRequest(f"not a date: {text!r} (YYYY-MM-DD)") from None
    d += timedelta(days=plus_days)
    return int(datetime(d.year, d.month, d.day, tzinfo=TZ).timestamp())


@dataclass
class Filters:
    q: str = ""
    reps: list[str] = field(default_factory=list)
    parties: list[str] = field(default_factory=list)
    pages: list[str] = field(default_factory=list)
    date_from: str = ""
    date_to: str = ""
    has: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    author: str = ""
    sort: str = ""
    scope: list[str] = field(default_factory=list)
    exact: bool = False

    @classmethod
    def from_params(cls, params: dict) -> "Filters":
        f = cls(q=_one(params, "q"), reps=_many(params, "rep"), parties=_many(params, "party"),
                pages=_many(params, "page"), date_from=_one(params, "from"),
                date_to=_one(params, "to"), has=_many(params, "has"),
                flags=_many(params, "flag"), author=_one(params, "author"),
                sort=_one(params, "sort"), scope=_many(params, "in"),
                exact=_one(params, "exact").lower() in ("1", "true", "on", "yes"))
        unknown = set(f.has) - {"link", "photo", "video", "shared", "pagecomment"}
        unknown |= set(f.flags) - {"edited", "deleted", "collab"}
        unknown |= set(f.scope) - {"text", "extra"}
        if unknown:
            raise BadRequest(f"unknown filter value(s): {', '.join(sorted(unknown))}")
        if f.sort and f.sort not in SORTS:
            raise BadRequest(f"unknown sort {f.sort!r}")
        return f

    # -- SQL -------------------------------------------------------------------

    def sql(self, joins: str = "") -> tuple[str, list, bool]:
        """(``FROM … WHERE …``, args, is_text_search) over posts aliased ``p``;
        ``joins`` are added to the FROM clause (for grouping by page/rep)."""
        args: list = []
        columns = [c for c in ("text", "extra") if c in self.scope]
        columns = None if len(columns) in (0, 2) else columns
        match = fts_query(self.q, columns)
        if match:
            sql = ("FROM doc_fts JOIN doc d ON d.id = doc_fts.rowid "
                   f"JOIN a.posts p ON p.post_key = d.post_key {joins} WHERE doc_fts MATCH ?")
            args.append(match)
            if self.exact:
                # every AND-ed group needs one of its terms exactly as typed (accents
                # included) in the searched columns; exclusions stay accent-blind
                hay = {"text": "doc_fts.text", "extra": "doc_fts.extra"}
                hay = (" || char(10) || ".join(hay[c] for c in columns) if columns
                       else "doc_fts.text || char(10) || doc_fts.extra")
                for group in parse_query(self.q)[0]:
                    sql += " AND (" + " OR ".join(f"fbx_contains({hay}, ?)" for _ in group) + ")"
                    args += [t for t, _ in group]
        else:
            sql = f"FROM a.posts p {joins} WHERE 1"
        on_pages = ("EXISTS (SELECT 1 FROM a.post_pages pp "
                    "JOIN a.page_representatives pr ON pr.page_url = pp.page_url {join} "
                    "WHERE pp.post_key = p.post_key AND {cond})")
        if self.reps:
            sql += " AND " + on_pages.format(
                join="", cond=f"pr.rep_id IN ({','.join('?' * len(self.reps))})")
            args += self.reps
        if self.parties:
            sql += " AND " + on_pages.format(
                join="JOIN rep_info ri ON ri.rep_id = pr.rep_id",
                cond=f"ri.party IN ({','.join('?' * len(self.parties))})")
            args += self.parties
        if self.pages:
            sql += (" AND EXISTS (SELECT 1 FROM a.post_pages pp WHERE pp.post_key = p.post_key "
                    f"AND pp.page_url IN ({','.join('?' * len(self.pages))}))")
            args += self.pages
        if self.date_from:
            sql += " AND p.created_ts >= ?"
            args.append(_day_start_ts(self.date_from))
        if self.date_to:
            sql += " AND p.created_ts < ?"
            args.append(_day_start_ts(self.date_to, plus_days=1))
        media = "EXISTS (SELECT 1 FROM a.media m WHERE m.post_key = p.post_key AND m.kind = '{}')"
        for h in self.has:
            sql += " AND " + {
                "link": "p.links_json IS NOT NULL",
                "photo": media.format("photo"),
                "video": "(" + media.format("video") + " OR p.url LIKE '%/videos/%' "
                         "OR p.url LIKE '%/reel/%' OR p.url LIKE '%/watch/%')",
                "shared": "p.shared_json IS NOT NULL",
                "pagecomment": "EXISTS (SELECT 1 FROM a.comments c WHERE c.post_key = p.post_key "
                               "AND c.is_page_author = 1)",
            }[h]
        for fl in self.flags:
            sql += " AND " + {"edited": "p.version_count > 1",
                              "deleted": "p.unavailable_at IS NOT NULL",
                              "collab": "p.author_count > 1"}[fl]
        if self.author == "own":
            sql += " AND p.is_page_author = 1"
        elif self.author == "others":
            sql += " AND coalesce(p.is_page_author, 0) = 0"
        return sql, args, bool(match)


# --- /api/meta ----------------------------------------------------------------

def party_color(name: str | None, idx: int = 0) -> str:
    return PARTY_COLORS.get(name or "", _FALLBACK[idx % len(_FALLBACK)])


def meta(conn: sqlite3.Connection, index_status: dict) -> dict:
    posts_per_rep = dict(conn.execute(
        """SELECT pr.rep_id, count(DISTINCT pp.post_key) FROM a.page_representatives pr
           JOIN a.post_pages pp ON pp.page_url = pr.page_url GROUP BY pr.rep_id""").fetchall())
    rep_pages: dict[str, list[str]] = {}
    for r in conn.execute("""SELECT pr.rep_id, pr.page_url FROM a.page_representatives pr
                             JOIN a.pages p ON p.page_url = pr.page_url
                             ORDER BY p.active DESC, pr.page_url"""):
        rep_pages.setdefault(r[0], []).append(r[1])
    reps = []
    for r in conn.execute("SELECT * FROM rep_info ORDER BY name COLLATE NOCASE"):
        if r["rep_id"] not in rep_pages:
            continue                        # a representative whose pages were all dropped
        reps.append({"id": r["rep_id"], "name": r["name"], "party": r["party"],
                     "mandate": r["mandate"], "status": r["status"],
                     "resigned": bool(r["resigned"]), "pages": rep_pages[r["rep_id"]],
                     "posts": posts_per_rep.get(r["rep_id"], 0)})
    parties: dict[str, dict] = {}
    for r in reps:
        name = r["party"] or "–"
        p = parties.setdefault(name, {"name": name, "reps": 0, "posts": 0})
        p["reps"] += 1
        p["posts"] += r["posts"]
    party_list = sorted(parties.values(), key=lambda p: (-p["reps"], p["name"]))
    for i, p in enumerate(party_list):
        p["color"] = party_color(p["name"], i)

    avatars = {r[0]: r[1] for r in conn.execute(
        """SELECT page_url, local_path FROM a.media
           WHERE post_key IS NULL AND kind = 'profile_pic' AND local_path IS NOT NULL
           ORDER BY id""")}
    pages = {}
    for r in conn.execute("""SELECT p.page_url, p.name, p.fb_id, p.active,
                                    group_concat(pr.rep_id, char(31)) AS reps
                             FROM a.pages p LEFT JOIN a.page_representatives pr
                               ON pr.page_url = p.page_url GROUP BY p.page_url"""):
        pages[r["page_url"]] = {"name": r["name"], "fb_id": r["fb_id"], "active": bool(r["active"]),
                                "avatar": avatars.get(r["page_url"]),
                                "reps": r["reps"].split("\x1f") if r["reps"] else []}
    t = conn.execute("""SELECT (SELECT count(*) FROM a.posts) AS posts,
                               (SELECT min(created_ts) FROM a.posts) AS first_ts,
                               (SELECT max(created_ts) FROM a.posts) AS last_ts,
                               (SELECT count(*) FROM a.media WHERE local_path IS NOT NULL) AS files,
                               (SELECT count(*) FROM a.comments) AS comments""").fetchone()
    last_run = conn.execute("SELECT * FROM a.runs ORDER BY id DESC LIMIT 1").fetchone()
    return {"reps": reps, "parties": party_list, "pages": pages, "totals": dict(t),
            "last_run": dict(last_run) if last_run else None, "index": index_status}


# --- /api/posts ---------------------------------------------------------------

_LIST_COLS = """p.post_key, p.post_id, p.url, p.created_ts, p.page_url, p.author_id, p.author_name,
    p.is_page_author, p.author_count, p.actors_json, p.text, p.title, p.links_json,
    p.link_cards_json, p.shared_json, p.place_json, p.hashtags_json, p.media_count,
    p.reactions, p.reactions_json, p.comments_count, p.shares, p.views, p.version_count,
    p.unavailable_at, p.first_seen_at, p.last_seen_at"""


# JSON columns are served parsed, without the suffix — except where that would
# shadow a plain column (``reactions`` is the total, its breakdown is a dict).
_JSON_NAMES = {"reactions_json": "reaction_breakdown"}


def _post_dict(r: sqlite3.Row) -> dict:
    keys = r.keys()
    d = {k: r[k] for k in keys if not k.endswith("_json")}
    for k in keys:
        if k.endswith("_json"):
            d[_JSON_NAMES.get(k, k[:-5])] = _loads(r[k])
    return d


def _attach_details(conn: sqlite3.Connection, posts: list[dict], *, all_comments: bool = False) -> None:
    """pages/reps, media, link-card images and the page's own comments, batched."""
    if not posts:
        return
    by_key = {p["post_key"]: p for p in posts}
    keys = list(by_key)
    qs = ",".join("?" * len(keys))
    for p in posts:
        p["pages"], p["media"], p["page_comments"] = [], [], []
    seen_pages: dict[tuple, dict] = {}
    for r in conn.execute(
            f"""SELECT pp.post_key, pp.page_url, pp.is_author, pr.rep_id
                FROM a.post_pages pp
                LEFT JOIN a.page_representatives pr ON pr.page_url = pp.page_url
                WHERE pp.post_key IN ({qs}) ORDER BY pp.first_seen_at""", keys):
        k = (r["post_key"], r["page_url"])
        if k not in seen_pages:
            seen_pages[k] = {"url": r["page_url"], "is_author": r["is_author"], "reps": []}
            by_key[r["post_key"]]["pages"].append(seen_pages[k])
        if r["rep_id"]:
            seen_pages[k]["reps"].append(r["rep_id"])
    card_images: dict[str, dict[str, str]] = {}
    for r in conn.execute(
            f"""SELECT post_key, media_key, kind, local_path, video_path, width, height,
                       alt_text, duration_s, fb_page_url
                FROM a.media WHERE post_key IN ({qs}) ORDER BY post_key, position, id""", keys):
        if r["kind"] == "link_image":
            if r["local_path"]:
                card_images.setdefault(r["post_key"], {})[r["media_key"][5:]] = r["local_path"]
            continue
        by_key[r["post_key"]]["media"].append({k: r[k] for k in r.keys()
                                                if k not in ("post_key", "media_key")})
    for key, imgs in card_images.items():
        for card in by_key[key].get("link_cards") or []:
            card["image"] = imgs.get((card.get("url") or "")[:200])
    where = "" if all_comments else "AND is_page_author = 1"
    for r in conn.execute(
            f"""SELECT post_key, comment_key, parent_key, author_name, author_url, is_page_author,
                       keep_reason, created_ts, text, links_json, reactions, depth, url,
                       text_history_json
                FROM a.comments WHERE post_key IN ({qs}) {where}
                ORDER BY is_page_author DESC, created_ts""", keys):
        c = _post_dict(r)
        by_key[c.pop("post_key")]["page_comments"].append(c)


def posts(conn: sqlite3.Connection, f: Filters, *, offset: int = 0, limit: int = 30) -> dict:
    where, args, searching = f.sql()
    sort = f.sort or ("relevance" if searching else "new")
    if sort == "relevance" and not searching:
        sort = "new"
    hl = (", highlight(doc_fts, 0, char(2), char(3)) AS text_hl, "
          "snippet(doc_fts, 1, char(2), char(3), '…', 24) AS extra_hl") if searching else ""
    total = conn.execute(f"SELECT count(*) {where}", args).fetchone()[0]
    rows = conn.execute(f"SELECT {_LIST_COLS}{hl} {where} ORDER BY {SORTS[sort]} LIMIT ? OFFSET ?",
                        [*args, limit, offset]).fetchall()
    items = [_post_dict(r) for r in rows]
    for p in items:
        if searching and "\x02" not in (p.get("extra_hl") or ""):
            p["extra_hl"] = None            # the match is in the text itself
    _attach_details(conn, items)
    return {"total": total, "offset": offset, "sort": sort, "posts": items}


# --- /api/facets --------------------------------------------------------------

def facets(conn: sqlite3.Connection, f: Filters) -> dict:
    where, args, _ = f.sql()
    days = conn.execute(
        f"""SELECT strftime('%Y-%m-%d', p.created_ts, 'unixepoch', 'localtime') AS day, count(*) AS n
            {where} AND p.created_ts IS NOT NULL GROUP BY day ORDER BY day""", args).fetchall()
    sums = conn.execute(f"""SELECT count(*) AS posts, sum(p.reactions) AS reactions,
                                   sum(p.comments_count) AS comments, sum(p.shares) AS shares
                            {where}""", args).fetchone()
    # A collaborative post counts once for each co-author, and once per party.
    by_rep = ("JOIN a.post_pages fpp ON fpp.post_key = p.post_key "
              "JOIN a.page_representatives fpr ON fpr.page_url = fpp.page_url")
    rwhere, rargs, _ = f.sql(by_rep)
    reps = conn.execute(f"""SELECT fpr.rep_id, count(DISTINCT p.post_key) AS n {rwhere}
                            GROUP BY fpr.rep_id ORDER BY n DESC""", rargs).fetchall()
    pwhere, pargs, _ = f.sql(by_rep + " JOIN rep_info fri ON fri.rep_id = fpr.rep_id")
    parties = conn.execute(f"""SELECT coalesce(fri.party, '–') AS party,
                                      count(DISTINCT p.post_key) AS n {pwhere}
                               GROUP BY 1 ORDER BY n DESC""", pargs).fetchall()
    return {"days": [dict(r) for r in days], "totals": dict(sums),
            "reps": [dict(r) for r in reps], "parties": [dict(r) for r in parties]}


# --- /api/post ----------------------------------------------------------------

def post_detail(conn: sqlite3.Connection, post_key: str) -> dict | None:
    row = conn.execute("SELECT * FROM a.posts WHERE post_key = ?", (post_key,)).fetchone()
    if row is None:
        return None
    p = _post_dict(row)
    p.pop("normalized", None)
    _attach_details(conn, [p], all_comments=True)
    p["comments"] = p.pop("page_comments")
    p["versions"] = []
    for v in conn.execute("""SELECT version, seen_at, text, normalized_json FROM a.post_versions
                             WHERE post_key = ? ORDER BY version""", (post_key,)):
        n = _loads(v["normalized_json"]) or {}
        p["versions"].append({"version": v["version"], "seen_at": v["seen_at"], "text": v["text"],
                              "links": n.get("links") or [], "media": len(n.get("media") or []),
                              "shared": bool(n.get("shared"))})
    p["stats_history"] = [
        {**dict(s), "reactions_json": None, "breakdown": _loads(s["reactions_json"])}
        for s in conn.execute("""SELECT fetched_at, reactions, reactions_json, comments, shares,
                                        views FROM a.post_stats WHERE post_key = ?
                                 ORDER BY fetched_at""", (post_key,))]
    return p


# --- /api/pages ---------------------------------------------------------------

def pages(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """SELECT p.page_url, p.source_url, p.fb_id, p.name, p.active, p.status, p.last_error,
                  p.first_crawled_at, p.last_crawled_at, p.last_success_at,
                  (SELECT group_concat(pr.rep_id, char(31)) FROM a.page_representatives pr
                     WHERE pr.page_url = p.page_url) AS reps,
                  (SELECT count(*) FROM a.post_pages pp WHERE pp.page_url = p.page_url) AS posts,
                  (SELECT max(x.created_ts) FROM a.post_pages pp JOIN a.posts x
                     ON x.post_key = pp.post_key WHERE pp.page_url = p.page_url) AS newest_ts,
                  (SELECT followers FROM a.page_snapshots s WHERE s.page_url = p.page_url
                     AND s.followers IS NOT NULL ORDER BY s.id DESC LIMIT 1) AS followers,
                  (SELECT followers FROM a.page_snapshots s WHERE s.page_url = p.page_url
                     AND s.followers IS NOT NULL ORDER BY s.id ASC LIMIT 1) AS followers_first,
                  (SELECT category FROM a.page_snapshots s WHERE s.page_url = p.page_url
                     AND s.category IS NOT NULL ORDER BY s.id DESC LIMIT 1) AS category,
                  (SELECT verified FROM a.page_snapshots s WHERE s.page_url = p.page_url
                     AND s.verified IS NOT NULL ORDER BY s.id DESC LIMIT 1) AS verified,
                  (SELECT stop_reason FROM a.crawls c WHERE c.page_url = p.page_url
                     AND (c.run_id IS NULL OR c.run_id NOT IN
                          (SELECT id FROM a.runs WHERE mode = 'backfill'))
                     ORDER BY c.id DESC LIMIT 1) AS last_stop
           FROM a.pages p ORDER BY p.active DESC, p.page_url""").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["reps"] = r["reps"].split("\x1f") if r["reps"] else []
        out.append(d)
    return out
