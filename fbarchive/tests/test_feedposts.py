"""Posts read straight from the plugin feed's markup (the history backfill), and
how the archive keeps such a reading apart from a full one."""

from __future__ import annotations

import json

from fbarchive.feedposts import parse_feed_posts, raw_of, story_for_store
from fbarchive.pages import PageEntry
from fbarchive.reparse import reparse_all
from fbarchive.store import FEED_READ, Store

from . import fbfake as F

BASE = "https://www.facebook.com"
PAGE = f"{BASE}/{F.VANITY}"
LONG = ("Első bekezdés, elég hosszú ahhoz, hogy a feed összecsukja\nmásodik sor\n\n"
        "Második bekezdés #parlament https://pelda.hu/x")


def _feed(*items, likes):
    return F.plugin_renderer_body(list(items), cursor="AQHx", likes=likes)


def _one(**kw) -> dict:
    kw = {"like_dom": "u_1_a", "text": LONG, "photo": "777",
          "photo_src": "https://scontent.example/p.jpg", "likes": 74, "comments": None,
          "shares": 11, **kw}
    body = _feed(F.plugin_feed_item(f"/{F.VANITY}/posts/pfbid0AbC?ref=embed_page", 1795860271,
                                    page_href=PAGE, **kw),
                 likes=[("u_1_a", F.PAGE_ID, "1711558640527286")])
    [p] = parse_feed_posts(body)
    return p


def test_a_post_read_from_the_feeds_markup():
    p = _one()
    # the id the like button is set up with: the archive's post key
    assert p["post_key"] == p["post_id"] == "1711558640527286"
    assert p["url"] == f"{BASE}/{F.VANITY}/posts/pfbid0AbC" and p["created_ts"] == 1795860271
    # the folded part is in the markup; the "..." and "Továbbiak" are not the text
    assert p["text"] == LONG
    assert p["hashtags"] == ["parlament"] and p["links"] == ["https://pelda.hu/x"]
    assert [(m["kind"], m["key"], m["image_url"]) for m in p["media"]] == [
        ("photo", "777", "https://scontent.example/p.jpg")]
    assert p["actors"] == [{"id": F.PAGE_ID, "name": F.PAGE_NAME, "url": PAGE}]
    # likes only (not every reaction); a button without a number is a zero
    assert p["stats"] == {"reactions": None, "reaction_breakdown": {"like": 74}, "comments": 0,
                          "shares": 11, "views": None}
    assert p["read_from"] == FEED_READ and p["shared"] is None
    assert "userContent" in p["_raw_html"] and "_raw_html" not in story_for_store(p)


def test_the_like_buttons_element_names_may_carry_a_hash():
    """Some answers name the like button's element "__elem_…@<hash>" in ``elements``
    while the button refers to it without the hash (seen 2026-12-08)."""
    body = F.plugin_renderer_body(
        [F.plugin_feed_item(f"/{F.VANITY}/posts/pfbid01", 1000, page_href=PAGE, like_dom="d1",
                            text="Szöveg")],
        cursor="AQHx", likes=[("d1", F.PAGE_ID, "11")], hashed=True)
    assert "@e8d21bd439ddabd8a7c8895cbb2230be" in body
    assert [p["post_key"] for p in parse_feed_posts(body)] == ["11"]


def test_a_shared_post_and_a_link_preview():
    body = _feed(
        F.plugin_feed_item(f"/{F.VANITY}/posts/pfbid01", 1000, page_href=PAGE, like_dom="d1",
                           text="Nézzétek", shared=(f"{BASE}/masikoldal/posts/pfbid09", 500)),
        F.plugin_feed_item(f"/{F.VANITY}/posts/pfbid02", 900, page_href=PAGE, like_dom="d2",
                           text="Cikk", card=("https://pelda.hu/cikk", "Egy cikk")),
        likes=[("d1", F.PAGE_ID, "11"), ("d2", F.PAGE_ID, "12")])
    shared, linked = parse_feed_posts(body)
    assert shared["text"] == "Nézzétek" and shared["created_ts"] == 1000
    assert shared["shared"] == {"url": f"{BASE}/masikoldal/posts/pfbid09", "created_ts": 500,
                                "text": "Megosztott eredeti", "via": "attached_story",
                                "actors": [{"name": "Másik Oldal", "url": f"{BASE}/masikoldal"}]}
    assert linked["link_cards"] == [{"url": "https://pelda.hu/cikk", "title": "Egy cikk",
                                     "description": "Leírás", "source": "pelda.hu",
                                     "image_url": f"{BASE}/img/card.jpg"}]
    assert linked["links"] == ["https://pelda.hu/cikk"]


def test_a_post_whose_like_button_has_no_id_has_no_key():
    body = _feed(F.plugin_feed_item(f"/{F.VANITY}/posts/pfbid01", 1000, page_href=PAGE,
                                    like_dom="d1"), likes=[])
    [p] = parse_feed_posts(body)
    assert p["post_key"] is None and p["url"].endswith("pfbid01")


def _store(tmp_path) -> Store:
    store = Store(tmp_path / "a.db")
    store.sync_pages([PageEntry(url=PAGE, rep_id="1", rep_name="A")])
    return store


def test_a_full_read_replaces_the_feeds_reading_and_never_the_other_way(tmp_path):
    store = _store(tmp_path)
    p = _one()
    key = p["post_key"]
    assert store.upsert_post(PAGE, story_for_store(p), raw_of(p), source="plugin",
                             page_ids={F.PAGE_ID}) == "new"
    row = store.post(key)
    assert row["is_page_author"] == 1 and row["reactions"] is None
    assert json.loads(row["reactions_json"]) == {"like": 74} and row["comments_count"] == 0
    assert json.loads(row["normalized_json"])["read_from"] == FEED_READ

    # the post's own page, read later: spaced otherwise, all reactions — not an edit
    full = {k: v for k, v in story_for_store(p).items() if k != "read_from"}
    full.update(text=LONG.replace("\n\n", "\n \n") + " 🙂", story_id="S1",
                stats={"reactions": 90, "reaction_breakdown": {"like": 74, "love": 16},
                       "comments": 3, "shares": 11, "views": None})
    assert store.upsert_post(PAGE, full, [{"id": "S1"}], source="permalink",
                             page_ids={F.PAGE_ID}, force_raw=True) == "unchanged"
    row = store.post(key)
    assert row["version_count"] == 1 and row["text"] == full["text"] and row["reactions"] == 90
    assert "read_from" not in json.loads(row["normalized_json"])
    assert store.db.execute("SELECT count(*) FROM post_versions").fetchone()[0] == 1
    assert store.db.execute("SELECT text FROM post_versions").fetchone()[0] == full["text"]

    # the feed's reading once more: seen, nothing else (its likes do not replace reactions)
    assert store.upsert_post(PAGE, story_for_store(p), raw_of(p), source="plugin",
                             page_ids={F.PAGE_ID}) == "unchanged"
    row = store.post(key)
    assert row["text"] == full["text"] and row["reactions"] == 90
    assert json.loads(row["reactions_json"]) == {"like": 74, "love": 16}
    store.close()


def test_reparse_reads_a_feed_post_again_from_its_markup(tmp_path):
    store = _store(tmp_path)
    p = _one()
    store.upsert_post(PAGE, story_for_store(p), raw_of(p), source="plugin", page_ids={F.PAGE_ID})
    norm = json.loads(store.post(p["post_key"])["normalized_json"])
    norm["text"] = "rosszul olvasva"
    store.db.execute("UPDATE posts SET text='rosszul olvasva', normalized_json=? WHERE post_key=?",
                     (json.dumps(norm), p["post_key"]))
    store.commit()
    assert reparse_all(store) == 1
    row = store.post(p["post_key"])
    assert row["text"] == LONG and json.loads(row["normalized_json"])["read_from"] == FEED_READ
    store.close()
