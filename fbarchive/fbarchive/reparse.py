"""Re-derive the normalised post fields from the raw JSON kept in ``post_raw``.

When Facebook changes its payloads, or the extraction learns a new field, run
this after updating ``extract.py``: every post is rebuilt from all the raw
fragments ever stored for it. Versions and stats history are left alone — this
only improves the *reading* of what was already received.
"""

from __future__ import annotations

import json
import logging

from . import extract as X
from .feedposts import reparse_raw, story_for_store
from .store import FEED_READ, Store, _j, enrich, ts_iso, ungz

logger = logging.getLogger(__name__)


def reparse_all(store: Store, only: list[str] | None = None) -> int:
    db = store.db
    keys = only or [r[0] for r in db.execute("SELECT post_key FROM posts")]
    n = 0
    for key in keys:
        row = store.post(key)
        if row is None:
            continue
        col = X.Collector()
        feed_raw = None
        for source, raw in db.execute("SELECT source, raw_gz FROM post_raw WHERE post_key=? "
                                      "ORDER BY id", (key,)):
            if source == "plugin":
                feed_raw = ungz(raw)        # the plugin feed's markup (fbarchive.feedposts)
                continue
            frags = ungz(raw)
            col.add_all(frags if isinstance(frags, list) else [frags])
        sid = row["story_id"] if row["story_id"] in col.story_frags else None
        if sid is None:
            tops = col.toplevel_stories()
            sid = tops[0] if tops else None
        old = json.loads(row["normalized_json"] or "{}")
        if sid is not None:
            story = X.extract_story(col, sid)
            norm = None
        elif feed_raw is not None and old.get("read_from") == FEED_READ:
            # only ever read from the feed: its markup read again replaces that reading
            story = reparse_raw(feed_raw)
            if story is None:
                continue
            story = norm = story_for_store(story)
        else:
            continue
        story["post_key"] = key
        if norm is None:
            norm = enrich(old, story) if old else story
        actors = norm.get("actors") or []
        author = actors[0] if actors else {}
        db.execute(
            """UPDATE posts SET url=coalesce(?, url), created_ts=coalesce(?, created_ts),
                 created_at=coalesce(?, created_at), author_id=coalesce(?, author_id),
                 author_name=coalesce(?, author_name), text=?, title=?, privacy=?, actors_json=?,
                 mentions_json=?, hashtags_json=?, links_json=?, link_cards_json=?,
                 attachments_json=?, shared_json=?, place_json=?, tagged_json=?, edit_count=?,
                 media_count=?, normalized_json=? WHERE post_key=?""",
            (norm.get("url"), norm.get("created_ts"), ts_iso(norm.get("created_ts")),
             author.get("id"), author.get("name"), norm.get("text"), norm.get("title"),
             norm.get("privacy"), _j(actors), _j(norm.get("mentions")), _j(norm.get("hashtags")),
             _j(norm.get("links")), _j(norm.get("link_cards")), _j(norm.get("attachments")),
             _j(norm.get("shared")), _j(norm.get("place")), _j(norm.get("tagged")),
             norm.get("edit_count"), len(norm.get("media") or []),
             json.dumps({k: v for k, v in norm.items() if k != "stats"}, ensure_ascii=False), key))
        store._record_media(key, row["page_url"], norm.get("media") or [],
                            norm.get("link_cards") or [], row["last_seen_at"])
        n += 1
    store.commit()
    return n
