from __future__ import annotations

import copy
import json
import time

from fbarchive import extract as X
from fbarchive.pages import PageEntry
from fbarchive.store import Store, same_content, ungz

from . import fbfake as F

BASE = "https://www.facebook.com"
URL = f"{BASE}/{F.VANITY}"
TS = 1764000000


def _store(tmp_path) -> Store:
    s = Store(tmp_path / "a.db")
    s.sync_pages([PageEntry(url=URL, rep_id="v123", rep_name="Teszt Képviselő")])
    return s


def _story(node):
    col = X.Collector()
    col.add(node)
    sid = col.toplevel_stories()[0]
    return X.extract_story(col, sid), X.raw_fragments(col, sid)


def test_new_unchanged_changed_versions(tmp_path):
    st = _store(tmp_path)
    s1, raw1 = _story(F.story(BASE, "11", "Eredeti szöveg", TS, photos=[F.photo(BASE, "1")]))
    assert st.upsert_post(URL, s1, raw1, page_ids={F.PAGE_ID}) == "new"
    # seen again, more reactions: same version, one more stats snapshot
    s2, raw2 = _story(F.story(BASE, "11", "Eredeti szöveg", TS, photos=[F.photo(BASE, "1")], reactions=300))
    assert st.upsert_post(URL, s2, raw2, page_ids={F.PAGE_ID}) == "unchanged"
    # seen again, nothing changed: no new snapshot
    assert st.upsert_post(URL, s2, raw2, page_ids={F.PAGE_ID}) == "unchanged"
    # the author edits the text
    s3, raw3 = _story(F.story(BASE, "11", "Javított szöveg", TS, photos=[F.photo(BASE, "1")], reactions=300))
    assert st.upsert_post(URL, s3, raw3, page_ids={F.PAGE_ID}) == "changed"
    st.commit()
    row = st.post("11")
    assert row["text"] == "Javított szöveg" and row["version_count"] == 2
    assert row["is_page_author"] == 1 and row["author_name"] == F.PAGE_NAME
    assert row["reactions"] == 300 and row["comments_count"] == 15
    versions = st.db.execute("SELECT version, text FROM post_versions WHERE post_key='11' ORDER BY version").fetchall()
    assert [tuple(v) for v in versions] == [(1, "Eredeti szöveg"), (2, "Javított szöveg")]
    stats = st.db.execute("SELECT reactions FROM post_stats WHERE post_key='11' ORDER BY id").fetchall()
    assert [r[0] for r in stats] == [120, 300]
    raws = st.db.execute("SELECT version, raw_gz FROM post_raw WHERE post_key='11'").fetchall()
    assert [r[0] for r in raws] == [1, 2]
    frags = ungz(raws[0][1])
    assert frags[0]["post_id"] == "11"                 # raw JSON kept as received
    media = st.db.execute("SELECT media_key, kind, width FROM media WHERE post_key='11'").fetchall()
    assert [tuple(m) for m in media] == [("1", "photo", 960)]


def test_partial_sightings_do_not_make_versions(tmp_path):
    st = _store(tmp_path)
    full, raw = _story(F.story(BASE, "12", "Hosszú szöveg, amelynek a vége is megvan.", TS,
                               photos=[F.photo(BASE, str(i)) for i in range(1, 6)]))
    assert st.upsert_post(URL, full, raw) == "new"
    # the timeline shows the first two album photos and a truncated text
    part = copy.deepcopy(full)
    part["text"] = "Hosszú szöveg, amelynek…"
    part["media"] = part["media"][:2]
    assert same_content(full, part)
    assert st.upsert_post(URL, part, raw) == "unchanged"
    row = st.post("12")
    assert row["text"].endswith("megvan.")             # the fuller copy is kept
    assert row["version_count"] == 1
    norm = json.loads(row["normalized_json"])
    assert len(norm["media"]) == 5


def test_comment_keep_policy(tmp_path):
    st = _store(tmp_path)
    s, raw = _story(F.story(BASE, "13", "poszt", TS))
    st.upsert_post(URL, s, raw)
    other = lambda n: F.actor(BASE, f"10000000000{n:04d}", f"Kommentelő {n}", f"k{n}")
    reply = F.comment(BASE, "13", "c-reply", "A forrás: https://example.hu/forras", F.actor(BASE),
                      TS + 100, depth=1)
    parent = F.comment(BASE, "13", "c-q", "Mi a forrás?", other(1), TS + 50, replies=[reply])
    page_c = F.comment(BASE, "13", "c-page", "Link a kommentben: https://example.hu/x", F.actor(BASE), TS + 10)
    others = [F.comment(BASE, "13", f"c-{i}", f"vélemény {i}", other(i + 2), TS + 20 + i) for i in range(6)]
    col = X.Collector()
    col.add_all([parent, page_c] + others)
    comments = [X.extract_comment(col, cid) for cid in col.comment_frags]
    raws = {cid: X.comment_raw(col, cid) for cid in col.comment_frags}
    new = st.save_comments("13", comments, raws, page_ids={F.PAGE_ID}, top_n=2, author_replies=True)
    rows = {r["comment_key"]: r for r in st.db.execute("SELECT * FROM comments")}
    assert rows["c-page"]["keep_reason"] == "page_author" and rows["c-page"]["is_page_author"] == 1
    assert rows["c-reply"]["keep_reason"] == "page_author"
    assert rows["c-reply"]["parent_key"] == "c-q"
    assert rows["c-q"]["keep_reason"] == "parent_of_page_reply"
    assert json.loads(rows["c-page"]["links_json"]) == ["https://example.hu/x"]
    tops = [k for k, r in rows.items() if r["keep_reason"] == "top"]
    assert tops == ["c-0", "c-1"]
    assert new == 5
    # a second read of the same post does not grow the sample
    more = [F.comment(BASE, "13", f"d-{i}", f"új {i}", other(i + 20), TS + 500 + i) for i in range(3)]
    col2 = X.Collector()
    col2.add_all(more)
    c2 = [X.extract_comment(col2, cid) for cid in col2.comment_frags]
    assert st.save_comments("13", c2, {}, page_ids={F.PAGE_ID}, top_n=2, author_replies=True) == 0


def test_default_comment_policy_is_the_pages_own_top_level_comments(tmp_path):
    st = _store(tmp_path)
    s, raw = _story(F.story(BASE, "15", "poszt", TS))
    st.upsert_post(URL, s, raw)
    other = F.actor(BASE, "100000000000555", "Kovács Béla", "kb")
    reply = F.comment(BASE, "15", "r1", "Jövő kedden.", F.actor(BASE), TS + 100, depth=1)
    col = X.Collector()
    col.add_all([F.comment(BASE, "15", "q1", "Mikor szavaznak?", other, TS + 50, replies=[reply]),
                 F.comment(BASE, "15", "p1", "A teljes szöveg: https://example.hu/x", F.actor(BASE), TS + 10),
                 F.comment(BASE, "15", "o1", "Hajrá!", other, TS + 20)])
    comments = [X.extract_comment(col, cid) for cid in col.comment_frags]
    assert st.save_comments("15", comments, {}, page_ids={F.PAGE_ID}) == 1
    rows = {r["comment_key"]: r["keep_reason"] for r in st.db.execute("SELECT * FROM comments")}
    assert rows == {"p1": "page_author"}


def test_prune_comments(tmp_path):
    st = _store(tmp_path)
    s, raw = _story(F.story(BASE, "16", "poszt", TS))
    st.upsert_post(URL, s, raw)
    other = F.actor(BASE, "100000000000555", "Kovács Béla", "kb")
    reply = F.comment(BASE, "16", "r1", "Jövő kedden.", F.actor(BASE), TS + 100, depth=1)
    col = X.Collector()
    col.add_all([F.comment(BASE, "16", "q1", "Mikor szavaznak?", other, TS + 50, replies=[reply]),
                 F.comment(BASE, "16", "p1", "Link: https://example.hu/x", F.actor(BASE), TS + 10),
                 F.comment(BASE, "16", "o1", "Hajrá!", other, TS + 20)])
    comments = [X.extract_comment(col, cid) for cid in col.comment_frags]
    st.save_comments("16", comments, {}, page_ids={F.PAGE_ID}, top_n=3, author_replies=True)
    assert st.prune_comments(dry_run=True) == {"others": 1, "answered": 1, "page_replies": 1}
    assert st.db.execute("SELECT count(*) FROM comments").fetchone()[0] == 4
    assert st.prune_comments(author_replies=True) == {"others": 1}
    assert {r[0] for r in st.db.execute("SELECT comment_key FROM comments")} == {"p1", "q1", "r1"}
    st.prune_comments()
    assert [r[0] for r in st.db.execute("SELECT comment_key FROM comments")] == ["p1"]


def test_commenter_names_can_be_dropped(tmp_path):
    st = _store(tmp_path)
    s, raw = _story(F.story(BASE, "14", "poszt", TS))
    st.upsert_post(URL, s, raw)
    col = X.Collector()
    col.add_all([F.comment(BASE, "14", "x1", "szia", F.actor(BASE, "100000000000555", "Kovács Béla", "kb"), TS),
                 F.comment(BASE, "14", "x2", "részletek: https://example.hu", F.actor(BASE), TS)])
    comments = [X.extract_comment(col, cid) for cid in col.comment_frags]
    st.save_comments("14", comments, {}, page_ids={F.PAGE_ID}, top_n=3, keep_names=False)
    rows = {r["comment_key"]: r for r in st.db.execute("SELECT * FROM comments")}
    assert rows["x1"]["author_name"] is None and rows["x1"]["text"] == "szia"
    assert rows["x2"]["author_name"] == F.PAGE_NAME


def test_posts_needing_comments(tmp_path):
    st = _store(tmp_path)
    now = time.time()
    for pid, age in (("21", 3600), ("22", 3 * 86400)):
        s, raw = _story(F.story(BASE, pid, "x", int(now - age)))
        st.upsert_post(URL, s, raw, page_ids={F.PAGE_ID})
    st.commit()
    todo = [r["post_key"] for r in st.posts_needing_comments(URL, now, 86400, 10)]
    assert todo == ["21", "22"]
    st.mark_comments_fetched("21")
    st.mark_comments_fetched("22")
    # 21 was read when 1h old: re-read once it is a day old. 22 was already old.
    assert [r["post_key"] for r in st.posts_needing_comments(URL, now, 86400, 10)] == []
    later = now + 86400
    assert [r["post_key"] for r in st.posts_needing_comments(URL, later, 86400, 10)] == ["21"]
    # logged out, each read is a post page load: no day-old re-read
    assert st.posts_needing_comments(URL, later, 86400, 10, reread=False) == []
    st.mark_comments_fetched("21")
    assert st.posts_needing_comments(URL, later + 86400 * 5, 86400, 10) == []


def test_page_viewed_at_is_backfilled_from_the_snapshots(tmp_path):
    """An archive from before the column: every crawl opened the page itself, so
    its latest snapshot is when it was last viewed; never-snapshotted pages stay
    NULL (due at once)."""
    st = _store(tmp_path)
    st.add_page_snapshot(URL, {"name": "A"})
    st.db.execute("UPDATE page_snapshots SET fetched_at='2026-11-20T10:00:00+00:00'")
    st.add_page_snapshot(URL, {"name": "A"})
    st.db.execute("UPDATE page_snapshots SET fetched_at='2026-11-27T10:00:00+00:00' "
                  "WHERE id=(SELECT max(id) FROM page_snapshots)")
    st.commit()
    st.db.execute("ALTER TABLE pages DROP COLUMN page_viewed_at")
    st.commit()
    st.close()
    st = Store(tmp_path / "a.db")
    assert st.page(URL)["page_viewed_at"] == "2026-11-27T10:00:00+00:00"
    st.close()


def test_sync_pages_deactivates(tmp_path):
    st = _store(tmp_path)
    st.sync_pages([PageEntry(url=f"{BASE}/masik", rep_id="v9", rep_name="Másik")])
    rows = {r["page_url"]: r["active"] for r in st.db.execute("SELECT page_url, active FROM pages")}
    assert rows == {URL: 0, f"{BASE}/masik": 1}
    assert [r["page_url"] for r in st.active_pages()] == [f"{BASE}/masik"]


URL2 = f"{BASE}/{F.VANITY2}"


def test_collaborative_post_belongs_to_every_coauthor_page(tmp_path):
    st = Store(tmp_path / "a.db")
    st.sync_pages([PageEntry(url=URL, rep_id="v123", rep_name=F.PAGE_NAME),
                   PageEntry(url=URL2, rep_id="v456", rep_name=F.PAGE_NAME2)])
    a1, a2 = F.actor(BASE), F.actor(BASE, F.PAGE_ID2, F.PAGE_NAME2, F.VANITY2)
    s1, raw1 = _story(F.story(BASE, "71", "Közös poszt", TS, actors=[a2, a1]))
    assert st.upsert_post(URL, s1, raw1, page_ids={F.PAGE_ID}) == "new"
    # the same post on the co-author's timeline: one post, two pages
    s2, raw2 = _story(F.story(BASE, "71", "Közös poszt", TS, actors=[a2, a1], owner=F.PAGE_ID2,
                              vanity=F.VANITY2, reactions=200))
    assert st.upsert_post(URL2, s2, raw2, page_ids={F.PAGE_ID2}) == "unchanged"
    st.commit()
    assert st.db.execute("SELECT count(*) FROM posts").fetchone()[0] == 1
    row = st.post("71")
    assert row["author_count"] == 2 and row["is_page_author"] == 1 and row["version_count"] == 1
    assert row["reactions"] == 200
    pages = {r["page_url"]: r["is_author"] for r in st.db.execute("SELECT * FROM post_pages")}
    assert pages == {URL: 1, URL2: 1}
    # each page knows it (the "caught up" check), and either may fetch its comments
    assert "71" in st.known_posts(URL) and "71" in st.known_posts(URL2)
    assert [r["post_key"] for r in st.posts_needing_comments(URL2, TS + 3600, 86400, 10)] == ["71"]
    st.mark_comments_fetched("71")
    assert st.posts_needing_comments(URL, TS + 3600, 86400, 10) == []     # read once, not per page
    # a comment by the *other* co-author is an author comment too
    col = X.Collector()
    col.add_all([F.comment(BASE, "71", "k1", "Részletek: https://example.hu/kozos", a2, TS + 9),
                 F.comment(BASE, "71", "k2", "Hajrá!", F.actor(BASE, "100000000000555", "Kovács Béla", "kb"), TS)])
    comments = [X.extract_comment(col, cid) for cid in col.comment_frags]
    st.save_comments("71", comments, {}, page_ids={F.PAGE_ID}, top_n=0)
    kept = {r["comment_key"]: r["keep_reason"] for r in st.db.execute("SELECT * FROM comments")}
    assert kept == {"k1": "page_author"}


def test_someone_elses_post_on_a_timeline(tmp_path):
    """A post by another profile shown on a representative's timeline (e.g. one
    they are tagged in) is archived, but not counted as theirs."""
    st = _store(tmp_path)
    other = F.actor(BASE, "100000000000777", "Más Valaki", "masvalaki")
    s, raw = _story(F.story(BASE, "72", "Megjelöltelek", TS, actors=[other]))
    st.upsert_post(URL, s, raw, page_ids={F.PAGE_ID})
    st.commit()
    assert st.post("72")["is_page_author"] == 0
    assert st.db.execute("SELECT is_author FROM post_pages WHERE post_key='72'").fetchone()[0] == 0
    assert st.posts_needing_comments(URL, TS + 60, 86400, 10) == []       # not its post: no comment visits


def test_video_thumbnails_are_downloaded_but_not_the_videos(tmp_path):
    st = _store(tmp_path)
    s, raw = _story(F.story(BASE, "31", "Videós poszt", TS))
    st.upsert_post(URL, s, raw, page_ids={F.PAGE_ID})
    rows = [  # (media_key, kind, source_url, meta_json)
        ("p", "photo", f"{BASE}/img/p.jpg", None),
        ("thumb", "video", f"{BASE}/img/thumb.jpg", json.dumps({"video_url": f"{BASE}/v/1.mp4"})),
        ("thumb2", "video", f"{BASE}/img/thumb2.jpg", None),
        ("file", "video", f"{BASE}/v/2", json.dumps({"video_url": f"{BASE}/v/2"})),
        ("mp4", "video", f"{BASE}/v/3.mp4?sig=x", None),
    ]
    for key, kind, src, meta in rows:
        st.db.execute("INSERT INTO media(post_key, page_url, media_key, kind, source_url, meta_json, "
                      "first_seen_at) VALUES ('31', ?, ?, ?, ?, ?, 'now')", (URL, key, kind, src, meta))
    st.commit()
    assert sorted(r["media_key"] for r in st.pending_media()) == ["p", "thumb", "thumb2"]


def test_comment_reads_wait_when_there_is_nothing_to_read_yet(tmp_path):
    """A young post is read early only if its comments might hold something the
    timeline did not show; every post is read once it is a day old; posts older
    than the age limit are history, not read at all."""
    st = _store(tmp_path)
    now = time.time()
    a = F.actor(BASE)
    stories = {"31": dict(age=3600, comment_count=0),        # no comments yet
               "32": dict(age=3500),                         # own comment already archived
               "33": dict(age=3400),                         # comments, none of them the page's
               "34": dict(age=2 * 86400),                    # a day old: always read
               "35": dict(age=10 * 86400)}                   # older than the limit
    for pid, kw in stories.items():
        s, raw = _story(F.story(BASE, pid, "x", int(now - kw["age"]),
                                comment_count=kw.get("comment_count", 15)))
        st.upsert_post(URL, s, raw, page_ids={F.PAGE_ID})
    col = X.Collector()
    col.add(F.comment(BASE, "32", "c1", "A link: https://example.hu/x", a, int(now - 3000)))
    st.save_comments("32", [X.extract_comment(col, cid) for cid in col.comment_frags], {},
                     page_ids={F.PAGE_ID}, top_n=0)
    st.commit()
    assert st.post("31")["comments_count"] == 0
    todo = lambda t, **kw: sorted(r["post_key"] for r in st.posts_needing_comments(URL, t, 86400, 10, **kw))
    assert todo(now, max_age_s=7 * 86400) == ["33", "34"]
    assert todo(now) == ["33", "34", "35"]                   # no limit: history too
    st.mark_comments_fetched("33")
    st.mark_comments_fetched("34")
    # a day later: the two that waited are read, 33 is re-read once, 34 is done
    assert todo(now + 86400, max_age_s=7 * 86400) == ["31", "32", "33"]


def test_timeline_floor(tmp_path):
    """Where `--before auto` resumes: the oldest post a crawl reached, recorded in
    timeline order; for pages crawled before that, the oldest archived post that
    is not isolated (a pinned post can be far older than the rest)."""
    st = _store(tmp_path)
    for pid, days in (("41", 400), ("42", 10), ("43", 9), ("44", 8)):
        s, raw = _story(F.story(BASE, pid, "x", TS - days * 86400))
        st.upsert_post(URL, s, raw, page_ids={F.PAGE_ID})
    st.commit()
    assert st.timeline_floor(URL) == TS - 10 * 86400
    st.update_page(URL, oldest_reached_ts=TS - 30 * 86400)   # what a crawl recorded wins
    assert st.timeline_floor(URL) == TS - 30 * 86400
    assert st.timeline_floor(f"{BASE}/senki") is None


def test_pages_with_feed_are_the_ones_a_logged_out_crawl_read_a_feed_of(tmp_path):
    """Logged out, a crawl's scrolls are the plugin feed pages it read; logged in,
    the timeline's, which a page without a plugin feed has too."""
    st = _store(tmp_path)
    other = f"{BASE}/{F.VANITY2}"
    st.sync_pages([PageEntry(url=URL, rep_id="v123", rep_name="Teszt Képviselő"),
                   PageEntry(url=other, rep_id="v456", rep_name="Második Képviselő")])
    logged_in = st.start_run("run", 2, "100001")
    st.finish_crawl(st.start_crawl(logged_in, other, "direct"), status="ok",
                    stop_reason="caught_up", scrolls=4)
    logged_out = st.start_run("run", 2, None)
    st.finish_crawl(st.start_crawl(logged_out, URL, "direct"), status="ok",
                    stop_reason="caught_up", scrolls=2)
    st.finish_crawl(st.start_crawl(logged_out, other, "direct"), status="ok",
                    stop_reason="no_plugin", scrolls=0)
    # the feed went missing on a later crawl: it still had one
    st.finish_crawl(st.start_crawl(logged_out, URL, "direct"), status="ok",
                    stop_reason="no_plugin", scrolls=0)
    assert st.pages_with_feed() == {URL}
    assert st.feed_read(URL) and not st.feed_read(other)
    st.close()
