"""The web UI: the search-box parser, the index, and the JSON API end to end on a
small synthetic archive (a real HTTP server on a free port)."""

from __future__ import annotations

import base64
import http.client
import json
import sqlite3
import threading
from urllib.parse import urlencode

import pytest

from fbarchive import extract as X
from fbarchive.config import Paths
from fbarchive.pages import PageEntry
from fbarchive.store import Store
from fbarchive.ui.index import contains_exactly, fts_query, rep_fields
from fbarchive.ui.server import App, make_server

from . import fbfake as F

BASE = "https://www.facebook.com"
URL = f"{BASE}/{F.VANITY}"
URL2 = f"{BASE}/masikkepviselo"
TS = 1764000000                              # 2025-11-24 16:00 UTC


# --- the search box ---------------------------------------------------------------

@pytest.mark.parametrize("q,expected", [
    ("", None),
    ("   ", None),
    ("migráció", '"migráció"*'),
    ("alaptörvény módosítás", '"alaptörvény"* AND "módosítás"*'),
    ('"pontos kifejezés"', '"pontos kifejezés"'),
    ("adó -áfa", '("adó"*) NOT "áfa"*'),
    ('kegyelem -"Novák Katalin"', '("kegyelem"*) NOT "Novák Katalin"'),
    ("tisza OR fidesz", '("tisza"* OR "fidesz"*)'),
    ("budapest tisza VAGY fidesz", '"budapest"* AND ("tisza"* OR "fidesz"*)'),
    ("-csak -kizaras", None),                # nothing positive to match
    ("OR", None),
    ("*** ---", None),
    ('fél"idézet', '"fél""idézet"*'),        # a stray quote cannot break the syntax
    ('"nyitva marad', '"nyitva marad"'),
])
def test_fts_query(q, expected):
    assert fts_query(q) == expected


def test_fts_query_is_always_valid_fts5():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE VIRTUAL TABLE t USING fts5(x, tokenize='unicode61 remove_diacritics 2')")
    db.execute("INSERT INTO t VALUES ('A migrációs paktumról szavazott az Országgyűlés')")
    for q in ['NEAR(a b)', 'x:y', '^start', 'a AND', '(((', '"', 'col : "x"', "it's", "a+b-c",
              "covid-19", "#tisza", "1/2", "{x}", "Migracio", "orszaggyules"]:
        expr = fts_query(q)
        if expr:
            db.execute("SELECT count(*) FROM t WHERE t MATCH ?", (expr,)).fetchone()
    # diacritics folded, prefixes match the suffixed forms
    for q in ["migracio", "MIGRÁCIÓ", "orszaggyules", "paktum szavaz"]:
        assert db.execute("SELECT count(*) FROM t WHERE t MATCH ?", (fts_query(q),)).fetchone()[0] == 1


def test_fts_query_columns():
    assert fts_query("adó -áfa", ["text"]) == '{text} : (("adó"*) NOT "áfa"*)'
    assert fts_query("a b", ["extra"]) == '{extra} : ("a"* AND "b"*)'


def test_contains_exactly():
    assert contains_exactly("AZ ÁLLAMI vállalat", "állami") == 1      # case-blind, accents kept
    assert contains_exactly("allami vallalat", "állami") == 0
    assert contains_exactly("Migrációs paktum", "migráci") == 1
    assert contains_exactly(None, "x") == 0


@pytest.mark.parametrize("extra,party,resigned", [
    ({"group": "TISZA", "status": "sitting"}, "TISZA", False),
    ({"Frakció": "Fidesz"}, "Fidesz", False),
    ({"party": "KDNP", "status": "resigned 2026-07-15 (replaced by X)"}, "KDNP", True),
    ({"státusz": "lemondott"}, None, True),
    ({}, None, False),
])
def test_rep_fields(extra, party, resigned):
    f = rep_fields(json.dumps(extra))
    assert f["party"] == party and bool(f["resigned"]) is resigned


# --- the API ------------------------------------------------------------------------

def _story(node):
    col = X.Collector()
    col.add(node)
    sid = col.toplevel_stories()[0]
    return X.extract_story(col, sid), X.raw_fragments(col, sid)


@pytest.fixture
def archive(tmp_path):
    paths = Paths(tmp_path / "data").ensure()
    st = Store(paths.db)
    st.sync_pages([
        PageEntry(url=URL, rep_id="v123", rep_name="Teszt Képviselő",
                  extra={"group": "TISZA", "mandate": "Pest 01", "status": "sitting"}),
        PageEntry(url=URL2, rep_id="m456", rep_name="Másik Képviselő",
                  extra={"group": "Fidesz", "status": "resigned 2026-08-01"}),
    ])
    posts = [
        ("1", "A migrációs paktumról szavaztunk ma az Országgyűlésben.", TS, {}),
        ("2", "Családi pótlék: itt a részletes kimutatás", TS + 86400,
         {"link": {"url": "https://example.hu/potlek", "title": "Kimutatás a pótlékról"}}),
        ("3", "Fotók a mai lakossági fórumról", TS + 2 * 86400,
         {"photos": [F.photo(BASE, "901"), F.photo(BASE, "902")], "reactions": 999}),
    ]
    for pid, text, ts, kw in posts:
        s, raw = _story(F.story(BASE, pid, text, ts, **kw))
        st.upsert_post(URL, s, raw, page_ids={F.PAGE_ID})
    # an edited post
    s, raw = _story(F.story(BASE, "3", "Fotók a tegnapi lakossági fórumról",
                            TS + 2 * 86400, photos=[F.photo(BASE, "901"), F.photo(BASE, "902")],
                            reactions=999))
    st.upsert_post(URL, s, raw, page_ids={F.PAGE_ID})
    # a post on the other page (Fidesz), deleted later
    s, raw = _story(F.story(BASE, "4", "Pótlékemelés jön januártól", TS + 3 * 86400,
                            owner="200", vanity="masikkepviselo",
                            actors=[F.actor(BASE, "200", "Másik Képviselő", "masikkepviselo")]))
    st.upsert_post(URL2, s, raw, page_ids={"200"})
    st.mark_post_availability("4", available=False)
    # the page's own comment carries the link: searchable
    st.db.execute("""INSERT INTO comments(comment_key, post_key, author_name, is_page_author,
                       keep_reason, created_ts, text, first_seen_at, last_seen_at)
                     VALUES ('c1', '1', 'Teszt Képviselő', 1, 'page_author', ?,
                             'A jegyzőkönyv itt olvasható: https://parlament.hu/jkv', ?, ?)""",
                  (TS + 60, "2025-11-24T16:01:00+00:00", "2025-11-24T16:01:00+00:00"))
    st.db.execute("""INSERT INTO comments(comment_key, post_key, author_name, is_page_author,
                       keep_reason, created_ts, text, first_seen_at, last_seen_at)
                     VALUES ('c2', '1', 'Egy Polgár', 0, 'top', ?, 'Titkosnapló', ?, ?)""",
                  (TS + 90, "2025-11-24T16:01:30+00:00", "2025-11-24T16:01:30+00:00"))
    # a downloaded file, and the browser profile that must never be served
    (paths.root / "media" / "ab").mkdir(parents=True)
    (paths.root / "media" / "ab" / "x.jpg").write_bytes(b"\xff\xd8\xff jpeg")
    st.db.execute("UPDATE media SET local_path='media/ab/x.jpg' WHERE media_key='901'")
    (paths.root / "browser-profile" / "Default").mkdir(parents=True)
    (paths.root / "browser-profile" / "Default" / "Cookies").write_text("secret")
    st.commit()
    st.close()
    return paths


def _serve(paths, auth=None):
    app = App(paths, auth=auth)
    app.index.refresh()
    httpd = make_server(app, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return app, httpd


def _get(httpd, path, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
    conn.request("GET", path, headers=headers or {})
    r = conn.getresponse()
    body = r.read()
    conn.close()
    return r.status, r.getheader("Content-Type") or "", body


def _api(httpd, name, **params):
    status, _, body = _get(httpd, f"/api/{name}?" + urlencode(params, doseq=True))
    assert status == 200, body
    return json.loads(body)


@pytest.fixture
def server(archive):
    app, httpd = _serve(archive)
    yield httpd
    httpd.shutdown()
    app.stop()


def test_meta(server):
    m = _api(server, "meta")
    assert {r["id"]: (r["party"], r["resigned"], r["posts"]) for r in m["reps"]} == {
        "v123": ("TISZA", False, 3), "m456": ("Fidesz", True, 1)}
    assert {p["name"]: p["color"] for p in m["parties"]} == {"TISZA": "#00A6A6", "Fidesz": "#FF6A13"}
    assert m["totals"]["posts"] == 4 and m["index"]["indexed"] == 4


def test_listing_filters_and_sorting(server):
    ids = lambda **kw: [p["post_key"] for p in _api(server, "posts", **kw)["posts"]]  # noqa: E731
    assert ids() == ["4", "3", "2", "1"]                      # newest first
    assert ids(sort="old") == ["1", "2", "3", "4"]
    assert ids(sort="reactions")[0] == "3"
    assert ids(rep="v123") == ["3", "2", "1"]
    assert ids(party="Fidesz") == ["4"]
    assert ids(has="photo") == ["3"]
    assert ids(has="link") == ["2"]
    assert ids(has="pagecomment") == ["1"]
    assert ids(flag="edited") == ["3"]
    assert ids(flag="deleted") == ["4"]
    assert ids(**{"from": "2025-11-25", "to": "2025-11-26"}) == ["3", "2"]
    page = _api(server, "posts", limit=2, offset=2)
    assert page["total"] == 4 and [p["post_key"] for p in page["posts"]] == ["2", "1"]
    p3 = _api(server, "posts", has="photo")["posts"][0]
    assert p3["version_count"] == 2 and p3["reactions"] == 999
    assert p3["reaction_breakdown"]["like"] == 979
    assert [m["local_path"] for m in p3["media"]] == ["media/ab/x.jpg", None]
    assert p3["pages"] == [{"url": URL, "is_author": 1, "reps": ["v123"]}]
    p1 = _api(server, "posts", has="pagecomment")["posts"][0]
    assert [c["comment_key"] for c in p1["page_comments"]] == ["c1"]   # only the page's own


def test_search(server):
    def hits(q, **kw):
        return [p["post_key"] for p in _api(server, "posts", q=q, **kw)["posts"]]
    assert hits("migracio") == ["1"]                          # diacritics folded, prefix match
    assert hits("pótlék") == ["4", "2"] or hits("pótlék") == ["2", "4"]
    assert hits("pótlék", party="TISZA") == ["2"]
    assert hits("pótlék -januártól") == ["2"]
    assert hits('"lakossági fórumról"') == ["3"]
    assert hits("tegnapi") == ["3"]                           # the edited text is indexed
    assert hits("mai fórum") == []                            # …and the old wording is gone
    assert hits("kimutatás pótlékról") == ["2"]
    assert hits("jegyzőkönyv") == ["1"]                       # the page's own comment
    assert hits("titkosnapló") == []                          # other people's comments: not indexed
    r = _api(server, "posts", q="migráció")
    assert r["sort"] == "relevance"
    assert "\x02migrációs\x03" in r["posts"][0]["text_hl"]
    r = _api(server, "posts", q="jegyzőkönyv")
    assert r["posts"][0]["extra_hl"] and "\x02" in r["posts"][0]["extra_hl"]


def test_search_scope_and_accents(server):
    def hits(q, **kw):
        return sorted(p["post_key"] for p in _api(server, "posts", q=q, **kw)["posts"])
    assert hits("jegyzőkönyv", **{"in": "text"}) == []            # only in the page's comment
    assert hits("jegyzőkönyv", **{"in": "extra"}) == ["1"]
    assert hits("jegyzőkönyv", **{"in": ["text", "extra"]}) == ["1"]
    assert hits("migrációs", **{"in": "extra"}) == []
    assert hits("migracio") == ["1"]                              # accent-blind by default
    assert hits("migracio", exact="1") == []                      # …not when asked
    assert hits("migráci", exact="1") == ["1"]
    assert hits("MIGRÁCI", exact="1") == ["1"]                    # still case-blind
    assert hits("potlek OR migráció", exact="1", **{"in": "text"}) == ["1"]
    assert hits("potlek", exact="1") == ["2"]                     # …its link: example.hu/potlek
    assert hits("jegyzokonyv", exact="1") == []
    assert hits("jegyzőkönyv", exact="1") == ["1"]                # exact also looks in extra
    assert hits("jegyzőkönyv", exact="1", **{"in": "text"}) == []
    assert _get(server, "/api/posts?q=x&in=bogus")[0] == 400


def test_facets(server):
    f = _api(server, "facets")
    assert f["totals"]["posts"] == 4
    assert sum(d["n"] for d in f["days"]) == 4
    assert {p["party"]: p["n"] for p in f["parties"]} == {"TISZA": 3, "Fidesz": 1}
    assert {r["rep_id"]: r["n"] for r in _api(server, "facets", q="pótlék")["reps"]} == {"v123": 1, "m456": 1}


def test_post_detail_and_pages(server):
    p = _api(server, "post", key="3")
    assert [v["text"] for v in p["versions"]] == ["Fotók a mai lakossági fórumról",
                                                   "Fotók a tegnapi lakossági fórumról"]
    assert len(p["versions"]) == 2 and len(p["stats_history"]) == 1
    p1 = _api(server, "post", key="1")
    assert {c["comment_key"] for c in p1["comments"]} == {"c1", "c2"}   # the detail shows all kept
    assert _get(server, "/api/post?key=nope")[0] == 404
    pages = {p["page_url"]: p for p in _api(server, "pages")}
    assert pages[URL]["posts"] == 3 and pages[URL]["reps"] == ["v123"]


def test_bad_requests(server):
    assert _get(server, "/api/posts?has=bogus")[0] == 400
    assert _get(server, "/api/posts?sort=bogus")[0] == 400
    assert _get(server, "/api/posts?from=yesterday")[0] == 400
    assert _get(server, "/api/posts?limit=x")[0] == 400
    assert _get(server, "/api/nope")[0] == 404


def test_only_media_files_are_served(server):
    status, ctype, body = _get(server, "/files/media/ab/x.jpg")
    assert status == 200 and ctype == "image/jpeg" and body.startswith(b"\xff\xd8")
    for path in ["/files/browser-profile/Default/Cookies", "/files/fbarchive.db",
                 "/files/media/../fbarchive.db", "/files/media/%2e%2e/fbarchive.db",
                 "/files/media/..%2fbrowser-profile/Default/Cookies", "/files/../../etc/passwd",
                 "/static/../server.py", "/static/%2e%2e/server.py"]:
        assert _get(server, path)[0] == 404, path


def test_static_and_headers(server):
    status, ctype, body = _get(server, "/")
    assert status == 200 and ctype.startswith("text/html") and "FB-archívum".encode() in body
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
    conn.request("GET", "/static/app.js")
    r = conn.getresponse()
    r.read()
    assert r.status == 200 and "script-src 'self'" in r.getheader("Content-Security-Policy")
    assert r.getheader("Referrer-Policy") == "no-referrer"


def test_basic_auth(archive):
    app, httpd = _serve(archive, auth="kmonitor:titok")
    try:
        assert _get(httpd, "/api/meta")[0] == 401
        assert _get(httpd, "/files/media/ab/x.jpg")[0] == 401
        bad = base64.b64encode(b"kmonitor:rossz").decode()
        assert _get(httpd, "/api/meta", {"Authorization": f"Basic {bad}"})[0] == 401
        good = base64.b64encode(b"kmonitor:titok").decode()
        assert _get(httpd, "/api/meta", {"Authorization": f"Basic {good}"})[0] == 200
    finally:
        httpd.shutdown()
        app.stop()


def test_index_follows_the_archive(archive):
    app, httpd = _serve(archive)
    try:
        assert _api(httpd, "posts", q="szivárvány")["total"] == 0
        st = Store(archive.db)
        s, raw = _story(F.story(BASE, "5", "Szivárványos zászló a hivatalon", TS + 5 * 86400))
        st.upsert_post(URL, s, raw, page_ids={F.PAGE_ID})
        # the post is edited later: the index must forget the old wording
        s, raw = _story(F.story(BASE, "1", "Módosított szöveg a paktumról", TS))
        st.upsert_post(URL, s, raw, page_ids={F.PAGE_ID})
        st.commit()
        st.close()
        assert app.index.refresh() == 2
        assert [p["post_key"] for p in _api(httpd, "posts", q="szivárvány")["posts"]] == ["5"]
        assert _api(httpd, "posts", q="migrációs")["total"] == 0
        assert _api(httpd, "posts", q="módosított")["total"] == 1
        assert app.index.refresh() == 0                   # nothing changed since
        # the page adds "the link is in the first comment" under an old post
        st = Store(archive.db)
        st.db.execute("""INSERT INTO comments(comment_key, post_key, is_page_author, keep_reason,
                           text, first_seen_at, last_seen_at)
                         VALUES ('c9', '2', 1, 'page_author', 'Részletek: kozlony.hu', ?, ?)""",
                      ("2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"))
        st.commit()
        st.close()
        assert app.index.refresh() == 1
        assert [p["post_key"] for p in _api(httpd, "posts", q="kozlony")["posts"]] == ["2"]
    finally:
        httpd.shutdown()
        app.stop()


def test_empty_archive(tmp_path):
    paths = Paths(tmp_path / "fresh")
    app, httpd = _serve(paths)
    try:
        assert _api(httpd, "meta")["totals"]["posts"] == 0
        assert _api(httpd, "posts")["total"] == 0
        assert _api(httpd, "facets")["days"] == []
    finally:
        httpd.shutdown()
        app.stop()
