"""Get the archive out: JSON Lines (everything) or CSV (one flat row per post)."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from typing import IO

from .store import Store

_POST_SQL = """
SELECT p.*, pg.fb_id AS page_fb_id, pg.name AS page_name
FROM posts p
JOIN pages pg ON pg.page_url = p.page_url
WHERE (? IS NULL OR p.created_ts >= ?)
  AND (? IS NULL OR EXISTS (SELECT 1 FROM post_pages x WHERE x.post_key = p.post_key AND x.page_url = ?))
ORDER BY p.page_url, p.created_ts
"""

# every page a post appeared on (a collaborative post: each co-author's), with its reps
_PAGES_SQL = """
SELECT pp.page_url, pp.is_author, pg.fb_id, pg.name, r.rep_id, r.name AS rep_name
FROM post_pages pp
JOIN pages pg ON pg.page_url = pp.page_url
LEFT JOIN page_representatives pr ON pr.page_url = pp.page_url
LEFT JOIN representatives r ON r.rep_id = pr.rep_id
WHERE pp.post_key = ?
ORDER BY pp.first_seen_at
"""


def _loads(v):
    return json.loads(v) if v else None


def iter_posts(store: Store, since_ts: int | None = None, page_url: str | None = None):
    db = store.db
    for row in db.execute(_POST_SQL, (since_ts, since_ts, page_url, page_url)):
        key = row["post_key"]
        media = [dict(m) for m in db.execute(
            "SELECT kind, fb_id, width, height, alt_text, duration_s, local_path, sha256, mime, "
            "video_path, fb_page_url FROM media WHERE post_key=? ORDER BY position, id", (key,))]
        comments = [dict(c) for c in db.execute(
            "SELECT comment_key, parent_key, author_id, author_name, is_page_author, keep_reason, "
            "created_at, text, links_json, reactions FROM comments WHERE post_key=? "
            "ORDER BY is_page_author DESC, created_ts", (key,))]
        for c in comments:
            c["links"] = _loads(c.pop("links_json"))
        versions = [dict(v) for v in db.execute(
            "SELECT version, seen_at, text FROM post_versions WHERE post_key=? ORDER BY version",
            (key,))]
        stats = [dict(s) for s in db.execute(
            "SELECT fetched_at, reactions, comments, shares, views FROM post_stats "
            "WHERE post_key=? ORDER BY id", (key,))]
        pages: dict[str, dict] = {}
        rep_ids: list[str] = []
        rep_names: list[str] = []
        for pr in db.execute(_PAGES_SQL, (key,)):
            pages.setdefault(pr["page_url"], {"page_url": pr["page_url"], "fb_id": pr["fb_id"],
                                              "name": pr["name"],
                                              "is_author": None if pr["is_author"] is None
                                              else bool(pr["is_author"]), "rep_ids": []})
            if pr["rep_id"]:
                pages[pr["page_url"]]["rep_ids"].append(pr["rep_id"])
                if pr["rep_id"] not in rep_ids:
                    rep_ids.append(pr["rep_id"])
                    rep_names.append(pr["rep_name"])
        authors = _loads(row["actors_json"]) or []
        yield {
            "post_key": key,
            "post_id": row["post_id"],
            "url": row["url"],
            "created_at": row["created_at"],
            "page_url": row["page_url"],
            "page_name": row["page_name"],
            "page_fb_id": row["page_fb_id"],
            "rep_ids": rep_ids,
            "rep_names": rep_names,
            "pages": list(pages.values()),
            "author": {"id": row["author_id"], "name": row["author_name"]},
            "authors": authors,
            "collaborative": len(authors) > 1,
            "is_page_author": None if row["is_page_author"] is None else bool(row["is_page_author"]),
            "text": row["text"],
            "title": row["title"],
            "privacy": row["privacy"],
            "hashtags": _loads(row["hashtags_json"]) or [],
            "mentions": _loads(row["mentions_json"]) or [],
            "links": _loads(row["links_json"]) or [],
            "link_cards": _loads(row["link_cards_json"]) or [],
            "attachments": _loads(row["attachments_json"]) or [],
            "shared": _loads(row["shared_json"]),
            "place": _loads(row["place_json"]),
            "tagged": _loads(row["tagged_json"]) or [],
            "media_count": row["media_count"],
            "media": media,
            "reactions": row["reactions"],
            "reaction_breakdown": _loads(row["reactions_json"]),
            "comments_count": row["comments_count"],
            "shares": row["shares"],
            "views": row["views"],
            "stats_history": stats,
            "versions": versions,
            "comments": comments,
            "first_seen_at": row["first_seen_at"],
            "last_seen_at": row["last_seen_at"],
            "unavailable_at": row["unavailable_at"],
        }


CSV_FIELDS = ["post_key", "created_at", "rep_ids", "rep_names", "authors", "page_name", "page_url", "url",
              "text", "hashtags", "links", "media_count", "reactions", "comments_count", "shares",
              "views", "version_count", "page_comments", "unavailable_at", "first_seen_at",
              "last_seen_at"]


def export(store: Store, fmt: str, out: str | Path | None, since_ts: int | None = None,
           page_url: str | None = None) -> int:
    fh: IO = open(out, "w", encoding="utf-8", newline="") if out and str(out) != "-" else sys.stdout
    n = 0
    try:
        if fmt == "jsonl":
            for post in iter_posts(store, since_ts, page_url):
                fh.write(json.dumps(post, ensure_ascii=False) + "\n")
                n += 1
        elif fmt == "csv":
            w = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
            w.writeheader()
            for post in iter_posts(store, since_ts, page_url):
                w.writerow({
                    **{k: post.get(k) for k in CSV_FIELDS},
                    "rep_ids": "|".join(post["rep_ids"]),
                    "rep_names": "|".join(post["rep_names"]),
                    "authors": "|".join(a.get("name") or a.get("id") or "" for a in post["authors"]),
                    "hashtags": " ".join("#" + h for h in post["hashtags"]),
                    "links": " ".join(post["links"]),
                    "version_count": len(post["versions"]),
                    "page_comments": "\n---\n".join(c["text"] or "" for c in post["comments"]
                                                    if c["is_page_author"]),
                })
                n += 1
        else:
            raise ValueError(f"unknown format {fmt!r}")
    finally:
        if fh is not sys.stdout:
            fh.close()
    return n
