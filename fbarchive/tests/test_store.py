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
    new = st.save_comments("13", comments, raws, page_ids={F.PAGE_ID}, top_n=2)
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
    assert st.save_comments("13", c2, {}, page_ids={F.PAGE_ID}, top_n=2) == 0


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
    st.mark_comments_fetched("21")
    assert st.posts_needing_comments(URL, later + 86400 * 5, 86400, 10) == []


def test_sync_pages_deactivates(tmp_path):
    st = _store(tmp_path)
    st.sync_pages([PageEntry(url=f"{BASE}/masik", rep_id="v9", rep_name="Másik")])
    rows = {r["page_url"]: r["active"] for r in st.db.execute("SELECT page_url, active FROM pages")}
    assert rows == {URL: 0, f"{BASE}/masik": 1}
    assert [r["page_url"] for r in st.active_pages()] == [f"{BASE}/masik"]
