from __future__ import annotations

import json

import pytest

from fbarchive import extract as X

from . import fbfake as F

BASE = "https://www.facebook.com"
TS = 1764000000


def _collect(*objs):
    col = X.Collector()
    col.add_all(objs)
    return col


def test_ids_decode():
    sid = F.story_id("1234567890")
    assert sid.startswith(X.STORY_ID_PREFIX)
    assert X.post_id_from_story_id(sid) == "1234567890"
    cid = F.comment_node_id("1234567890", "555")
    assert cid.startswith(X.COMMENT_ID_PREFIX)
    assert X.comment_fbid_from_id(cid) == "555"


@pytest.mark.parametrize("text,expected", [
    ("12 E követő", 12000), ("1,2 E", 1200), ("12K followers", 12000), ("3.4M", 3400000),
    ("1 234", 1234), ("1,234", 1234), ("15", 15), ("8,1 E kedvelés", 8100), ("", None), (None, None),
])
def test_parse_count(text, expected):
    assert X.parse_count(text) == expected


def test_decode_fb_link():
    wrapped = "https://l.facebook.com/l.php?u=https%3A%2F%2Fexample.hu%2Fcikk%3Fa%3D1%26fbclid%3DXYZ&h=AT0"
    assert X.decode_fb_link(wrapped) == "https://example.hu/cikk?a=1"
    assert X.is_external("https://example.hu/x")
    assert not X.is_external("https://scontent-vie1-1.xx.fbcdn.net/v/t39/1.jpg")
    assert not X.is_external("https://www.facebook.com/foo")


def test_html_payloads():
    html = F.html_page([{"a": 1}, F.header_payload(BASE)]) + '<script type="text/javascript">var x</script>'
    objs = X.parse_html_payloads(html)
    assert len(objs) == 2 and objs[0] == {"a": 1}


def test_story_fields_from_comet_shape():
    shared = F.shared_story(BASE, "777", "Az eredeti poszt", TS - 5000)
    c_page = F.comment(BASE, "101", "9001", "A cikk itt: https://example.hu/teljes", F.actor(BASE),
                       TS + 60, op=True)
    c_other = F.comment(BASE, "101", "9002", "Egyetértek!", F.actor(BASE, "100000000000555", "Kovács Béla", "kb"),
                        TS + 30)
    text = "Ma 🎉 találkoztam Nagy Annával a #parlament ülésén. Részletek: https://example.hu/a"
    s = F.story(BASE, "101", text, TS,
                photos=[F.photo(BASE, "501"), F.photo(BASE, "502"), F.photo(BASE, "503")],
                link={"url": "https://index.hu/belfold/2026/cikk", "title": "Cikk címe",
                      "description": "Leírás", "source": "index.hu"},
                shared=shared, comments=[c_page, c_other],
                mention={"text": "Nagy Annával", "id": "100000000000888", "vanity": "nagyanna"})
    col = _collect(F.timeline_html_payload([s]))
    assert col.toplevel_stories() == [F.story_id("101")]
    assert F.story_id("777", "100000000000777") not in col.story_toplevel

    st = X.extract_story(col, F.story_id("101"))
    assert st["post_id"] == "101" and st["post_key"] == "101"
    assert st["created_ts"] == TS
    assert st["url"] == f"{BASE}/{F.VANITY}/posts/pfbid0101"
    assert st["text"] == text
    assert st["actors"][0]["id"] == F.PAGE_ID and st["actors"][0]["name"] == F.PAGE_NAME
    assert st["privacy"] == "Nyilvános"
    assert st["hashtags"] == ["parlament"]
    assert st["mentions"] == [{"id": "100000000000888", "name": "Nagy Annával",
                               "url": f"{BASE}/nagyanna", "type": "User", "text": "Nagy Annával"}]
    # three album photos (+ the link preview image), best resolution picked
    photos = [m for m in st["media"] if m["kind"] == "photo"]
    assert [m["fb_id"] for m in photos] == ["501", "502", "503"]
    assert photos[0]["width"] == 960 and "501.jpg" in photos[0]["image_url"]
    assert photos[0]["alt_text"].startswith("Lehet, hogy kép")
    assert st["attachments"][0] == {"style": "StoryAttachmentAlbumStyleRenderer", "media_total": 6}
    card = st["link_cards"][0]
    assert card["url"] == "https://index.hu/belfold/2026/cikk"
    assert card["title"] == "Cikk címe" and card["source"] == "index.hu"
    assert "linkimg-101" in card["image_url"]
    assert "https://index.hu/belfold/2026/cikk" in st["links"]
    assert "https://example.hu/a" in st["links"]
    assert not any("facebook.com" in u for u in st["links"])
    # what it shares
    assert st["shared"]["post_id"] == "777" and st["shared"]["text"] == "Az eredeti poszt"
    assert st["shared"]["via"] == "attached_story"
    # the shared post's text did not leak into this post
    assert "eredeti" not in st["text"]
    stats = st["stats"]
    assert stats["reactions"] == 120 and stats["shares"] == 7 and stats["comments"] == 15
    assert stats["reaction_breakdown"] == {"like": 100, "angry": 20}

    # comments are attributed to the story, not mixed into its fields
    cids = [c for c in col.comment_frags]
    assert len(cids) == 2
    c = X.extract_comment(col, F.comment_node_id("101", "9001"))
    assert c["text"].startswith("A cikk itt") and c["is_original_poster"] is True
    assert c["author"]["id"] == F.PAGE_ID and c["legacy_fbid"] == "9001"
    assert c["links"] == ["https://example.hu/teljes"]
    assert c["story_id"] == F.story_id("101")
    assert c["reactions"] == 3


def test_text_only_and_empty_message():
    s = F.story(BASE, "102", None, TS, photos=[F.photo(BASE, "601")])
    col = _collect(s)
    st = X.extract_story(col, F.story_id("102"))
    assert st["text"] is None and st["media"][0]["fb_id"] == "601"
    assert X.is_substantive(st)
    stub = _collect({"id": F.story_id("103")})
    assert not X.is_substantive(X.extract_story(stub, F.story_id("103")))
    # the post id still comes out of the story id
    assert X.extract_story(stub, F.story_id("103"))["post_id"] == "103"


def test_graphql_stream_and_defer_are_assembled():
    s1 = F.story(BASE, "201", "első", TS)
    s2 = F.story(BASE, "202", "második", TS - 100, defer_feedback=True)
    s3 = F.story(BASE, "203", "harmadik", TS - 200)
    body = F.timeline_graphql_body([s1, s2, s3], deferred=[(1, F.deferred_feedback(BASE, "202", 55, 4, 9))])
    objs = X.parse_graphql_body(body)
    col = _collect(*objs)
    assert col.toplevel_stories() == [F.story_id(p) for p in ("201", "202", "203")]
    st = X.extract_story(col, F.story_id("202"))
    assert st["text"] == "második"
    assert st["stats"]["reactions"] == 55 and st["stats"]["shares"] == 4 and st["stats"]["comments"] == 9


def test_graphql_for_prefix_and_errors():
    body = 'for (;;);{"errors":[{"message":"Rate limit exceeded"}]}'
    objs = X.parse_graphql_body(body)
    assert X.graphql_errors(objs) == ["Rate limit exceeded"]


def test_comment_replies_have_parents():
    reply = F.comment(BASE, "301", "8002", "Köszönöm, javítjuk.", F.actor(BASE), TS + 90, op=True, depth=1)
    parent = F.comment(BASE, "301", "8001", "Ez hibás adat!", F.actor(BASE, "100000000000555", "Kovács Béla", "kb"),
                       TS + 30, replies=[reply])
    s = F.story(BASE, "301", "poszt", TS, comments=[parent])
    col = _collect(s)
    r = X.extract_comment(col, F.comment_node_id("301", "8002"))
    assert r["parent_id"] == F.comment_node_id("301", "8001")
    assert r["depth"] == 1
    p = X.extract_comment(col, F.comment_node_id("301", "8001"))
    assert p["text"] == "Ez hibás adat!"           # the reply's text did not leak into the parent
    raw = X.comment_raw(col, F.comment_node_id("301", "8001"))
    assert "Köszönöm" not in json.dumps(raw, ensure_ascii=False)


def test_page_info():
    s = F.story(BASE, "401", "x", TS)
    col = _collect(F.header_payload(BASE), F.timeline_html_payload([s]))
    pid = X.resolve_page_id(col, f"{BASE}/{F.VANITY}", [F.PAGE_ID])
    assert pid == F.PAGE_ID
    info = X.extract_page(col, pid)
    assert info["name"] == F.PAGE_NAME
    assert info["verified"] is True
    assert info["followers"] == 12000 and info["followers_text"] == "12 E követő"
    assert info["likes"] == 8100
    assert info["delegate_page_id"] == F.DELEGATE_ID
    assert info["profile_pic_url"].endswith("profile-large.jpg")
    assert info["cover_photo_url"].endswith("cover.jpg")
    assert info["category"] == "Politikus"
    # numeric profile URLs resolve without any payload
    assert X.resolve_page_id(X.Collector(), f"{BASE}/profile.php?id=1000123") == "1000123"


def test_timeline_page_info():
    """The timeline's cursor arrives last, as a $defer patch on the connection (as
    on facebook.com); a story's own comment list has a page_info too, which must
    not be taken for it."""
    s = F.story(BASE, "402", "x", TS, comments=[
        F.comment(BASE, "402", "c1", "hi", F.actor(BASE), TS)])
    s["comet_sections"]["feedback"]["story"]["comments_connection"] = {
        "page_info": {"has_next_page": True, "end_cursor": "COMMENTS"}}
    body = F.timeline_graphql_body([s, F.story(BASE, "403", "y", TS)], end_cursor="TL-2")
    objs = X.parse_graphql_body(body)
    assert X.timeline_page_info(objs) == (True, "TL-2")
    last = X.parse_graphql_body(F.timeline_graphql_body([s], has_next=False, end_cursor="TL-3"))
    assert X.timeline_page_info(last) == (False, None)
    assert X.timeline_page_info([{"data": {"node": s}}]) == (False, None)


def test_content_hash_ignores_counts_and_cdn_signatures():
    a = X.extract_story(_collect(F.story(BASE, "501", "szöveg", TS, photos=[F.photo(BASE, "1")])),
                        F.story_id("501"))
    s2 = F.story(BASE, "501", "szöveg", TS, photos=[F.photo(BASE, "1")], reactions=999)
    s2["comet_sections"]["content"]["story"]["attachments"][0]["styles"]["attachment"]["media"][
        "viewer_image"]["uri"] += "&new_sig=1"
    b = X.extract_story(_collect(s2), F.story_id("501"))
    assert X.content_hash(a) == X.content_hash(b)
    c = X.extract_story(_collect(F.story(BASE, "501", "szöveg (javítva)", TS, photos=[F.photo(BASE, "1")])),
                        F.story_id("501"))
    assert X.content_hash(a) != X.content_hash(c)


def test_utf16_slice():
    text = "🎉 Anna"
    assert X.utf16_slice(text, 3, 4) == "Anna"


def test_collaborative_post_lists_every_author():
    """A co-authored post ("A and 2 others"): Facebook lists every author in
    ``actors`` (checked against a real one). The post id is the same on each
    co-author's timeline; the story id is not."""
    a1, a2 = F.actor(BASE), F.actor(BASE, F.PAGE_ID2, F.PAGE_NAME2, F.VANITY2)
    party = F.actor(BASE, "100044000000099", "Párt", "part")
    on_1 = F.story(BASE, "601", "Közös poszt", TS, actors=[a2, a1, party])
    on_2 = F.story(BASE, "601", "Közös poszt", TS, actors=[a2, a1, party], owner=F.PAGE_ID2,
                   vanity=F.VANITY2)
    s1 = X.extract_story(_collect(on_1), F.story_id("601"))
    s2 = X.extract_story(_collect(on_2), F.story_id("601", F.PAGE_ID2))
    assert [a["name"] for a in s1["actors"]] == [F.PAGE_NAME2, F.PAGE_NAME, "Párt"]
    assert s1["title"] == f"{F.PAGE_NAME2} and 2 others"
    assert s1["post_key"] == s2["post_key"] == "601"
    assert s1["story_id"] != s2["story_id"]
    assert X.content_hash(s1) == X.content_hash(s2)


def test_top_level_comment_is_not_the_child_of_its_own_reply():
    """Real facebook.com shape: a reply embeds its parent as a bare {"id": …} under
    comment_parent, and the top-level comment says comment_parent: null."""
    base = "https://www.facebook.com"
    top = F.comment(base, "50", "t1", "Link: https://example.hu", F.actor(base), 1764000000)
    top["comment_parent"] = None
    reply = F.comment(base, "50", "r1", "Köszönöm!", F.actor(base), 1764000100, depth=1)
    reply["comment_parent"] = {"id": top["id"]}
    col = X.Collector()
    col.add_all([top, reply])
    t, r = X.extract_comment(col, top["id"]), X.extract_comment(col, reply["id"])
    assert t["parent_id"] is None and t["depth"] == 0
    assert r["parent_id"] == top["id"] and r["depth"] == 1
