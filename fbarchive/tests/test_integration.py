"""End to end: a real headless Chromium against the mock facebook.com.

Covers what the unit tests cannot: capturing the HTML and the scroll-triggered
GraphQL responses through Playwright, the scroll/stop loop, permalink visits,
media downloads through the browser, incremental re-runs, edit and deletion
detection, and stopping a run on a login redirect."""

from __future__ import annotations

import glob
import json
import os
from pathlib import Path

import pytest

pytest.importorskip("playwright")

from fbarchive.config import BrowserConfig, CrawlConfig, Paths  # noqa: E402
from fbarchive.export import export  # noqa: E402
from fbarchive.runner import RunOptions, run_once  # noqa: E402
from fbarchive.store import Store  # noqa: E402

from . import fbfake as F  # noqa: E402
from fbarchive.relay import DIALOG_QUERY, TIMELINE_QUERY  # noqa: E402

from .mockfb import PROVIDED, SESSION, MockFacebook  # noqa: E402


def _chromium() -> str | None:
    if os.environ.get("FBARCHIVE_CHROMIUM"):
        return os.environ["FBARCHIVE_CHROMIUM"]
    found = sorted(glob.glob("/opt/pw-browsers/chromium-*/chrome-linux64/chrome"))
    return found[-1] if found else None


def _fast(**kw) -> CrawlConfig:
    base = dict(page_delay=(0, 0), scroll_delay=(0.3, 0.5), permalink_delay=(0, 0),
                dialog_delay=(0, 0), settle_delay=(0.3, 0.5), max_idle_scrolls=2,
                max_scrolls=15, max_posts=50, max_permalinks=50, loads_per_hour=0)
    base.update(kw)
    return CrawlConfig(**base)


@pytest.fixture
def env(tmp_path):
    with MockFacebook() as fb:
        pages = tmp_path / "pages.csv"
        pages.write_text(f"név;id;facebook\nTeszt Képviselő;v123;{fb.base}/{F.VANITY}\n")
        cookies = tmp_path / "cookies.txt"
        cookies.write_text(".facebook.com\tTRUE\t/\tTRUE\t1999999999\tc_user\t100001\n"
                           ".facebook.com\tTRUE\t/\tTRUE\t1999999999\txs\tabc\n")
        bcfg = BrowserConfig(headless=True, chromium=_chromium())
        yield fb, Paths(tmp_path / "data"), RunOptions(pages_csv=pages, cookies=cookies), bcfg


def test_full_pipeline(env, tmp_path):
    fb, paths, opts, bcfg = env

    # --- first run: whole timeline ------------------------------------------
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "ok", res
    store = Store(paths.db)
    db = store.db
    page = db.execute("SELECT * FROM pages").fetchone()
    assert page["fb_id"] == F.PAGE_ID and page["name"] == F.PAGE_NAME and page["status"] == "ok"
    assert page["delegate_page_id"] == F.DELEGATE_ID
    snap = db.execute("SELECT * FROM page_snapshots").fetchone()
    assert snap["followers"] == 12000 and snap["likes"] == 8100 and snap["verified"] == 1

    posts = {r["post_key"]: r for r in db.execute("SELECT * FROM posts")}
    assert sorted(posts) == [str(1001 + i) for i in range(10)]
    crawl = db.execute("SELECT * FROM crawls ORDER BY id DESC").fetchone()
    assert crawl["stop_reason"] == "end_of_timeline" and crawl["posts_new"] == 10
    p1 = posts["1001"]
    assert p1["text"].startswith("Ma benyújtottuk") and json.loads(p1["hashtags_json"]) == ["költségvetés"]
    assert p1["is_page_author"] == 1 and p1["reactions"] == 120
    assert posts["1003"]["shared_json"] and json.loads(posts["1003"]["shared_json"])["post_id"] == "9003"
    assert json.loads(posts["1004"]["links_json"]) == ["https://example.hu/cikk/1004"]
    # the deferred feedback patch landed on the right post (the timeline's sighting is
    # the first snapshot; the permalink visit — which the mock serves with other
    # numbers — is the latest)
    hist = db.execute("SELECT reactions, shares FROM post_stats WHERE post_key='1004' ORDER BY id").fetchall()
    assert tuple(hist[0]) == (42, 2) and tuple(hist[-1]) == (120, 7)
    assert posts["1004"]["reactions"] == 120
    assert posts["1002"]["media_count"] == 6     # album of 3 shown, 6 in total

    # comments (default policy): only the page's own top-level comment — not its
    # reply in someone's thread (7002), not that thread (7001), no one else's
    comments = {r["comment_key"]: r for r in db.execute("SELECT * FROM comments WHERE post_key='1001'")}
    assert {k: r["keep_reason"] for k, r in comments.items()} == {"7003": "page_author"}
    assert json.loads(comments["7003"]["links_json"]) == ["https://example.hu/modosito.pdf"]
    assert db.execute("SELECT comments_fetch_count FROM posts WHERE post_key='1001'").fetchone()[0] == 1

    # media: downloaded through the browser, content-addressed
    files = db.execute("SELECT kind, local_path, sha256 FROM media WHERE downloaded_at IS NOT NULL").fetchall()
    kinds = {r["kind"] for r in files}
    assert {"photo", "link_image", "profile_pic", "cover_photo"} <= kinds
    for r in files:
        assert (paths.root / r["local_path"]).exists()
    # raw JSON: timeline + first permalink visit
    assert db.execute("SELECT count(DISTINCT source) FROM post_raw WHERE post_key='1001'").fetchone()[0] == 2
    store.close()

    # --- second run: incremental, notices a new post and an edit --------------
    fb.add_post_on_top("1000")
    fb.edits["1004"] = "Poszt 1004 szövege, utólag javítva"
    graphql_before = sum(1 for r in fb.requests if r.startswith("POST"))
    res = run_once(paths, opts, bcfg, _fast(refresh_window_s=60, stop_after_known=4))
    assert res["status"] == "ok" and res["posts_new"] == 1 and res["posts_changed"] == 1
    store = Store(paths.db)
    db = store.db
    crawl = db.execute("SELECT * FROM crawls ORDER BY id DESC").fetchone()
    assert crawl["stop_reason"] == "caught_up"
    graphql_after = sum(1 for r in fb.requests if r.startswith("POST"))
    assert graphql_after - graphql_before < 4      # did not scroll the whole timeline again
    row = store.post("1004")
    assert row["version_count"] == 2
    versions = [r[0] for r in db.execute("SELECT text FROM post_versions WHERE post_key='1004' ORDER BY version")]
    assert versions == ["Poszt 1004 szövege #parlament", "Poszt 1004 szövege, utólag javítva"]
    assert store.post("1000")["text"] == "Friss poszt"
    store.close()

    # --- verify: a deleted post is flagged -----------------------------------
    fb.deleted.add("1002")
    opts.mode, opts.verify_days, opts.verify_limit = "verify", 30, 20
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "ok"
    store = Store(paths.db)
    assert store.post("1002")["unavailable_at"] is not None
    assert store.post("1001")["unavailable_at"] is None and store.post("1001")["verified_at"]

    # --- export --------------------------------------------------------------
    out = tmp_path / "posts.jsonl"
    assert export(store, "jsonl", out) == 11
    first = json.loads(out.read_text().splitlines()[0])
    assert first["rep_ids"] == ["v123"] and first["rep_names"] == ["Teszt Képviselő"]
    by_key = {json.loads(l)["post_key"]: json.loads(l) for l in out.read_text().splitlines()}
    assert any(c["is_page_author"] for c in by_key["1001"]["comments"])
    assert export(store, "csv", tmp_path / "posts.csv") == 11
    store.close()


def test_login_redirect_stops_the_run(env, tmp_path):
    fb, paths, opts, bcfg = env
    pages = tmp_path / "blocked.csv"
    pages.write_text(f"name,id,url\nA,1,{fb.base}/blocked\nB,2,{fb.base}/{F.VANITY}\n")
    opts.pages_csv = pages
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "login_required"
    store = Store(paths.db)
    run = store.db.execute("SELECT * FROM runs").fetchone()
    assert run["status"] == "login_required"
    # the second page was never opened
    assert store.db.execute("SELECT count(*) FROM crawls").fetchone()[0] == 1
    assert not any(f"/{F.VANITY}" in r for r in fb.requests)
    store.close()


def test_collaborative_post_on_two_representatives_pages(env, tmp_path):
    """Two representatives co-author a post: it is on both timelines. It must be
    archived once, belong to both pages (and so both representatives), count as
    already known on both, have its comments read once, and treat the co-author's
    comment as an author comment."""
    fb, paths, opts, bcfg = env
    pages = tmp_path / "two.csv"
    pages.write_text(f"név;id;facebook\n{F.PAGE_NAME};v123;{fb.base}/{F.VANITY}\n"
                     f"{F.PAGE_NAME2};v456;{fb.base}/{F.VANITY2}\n")
    opts.pages_csv = pages
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "ok" and res["pages_ok"] == 2
    assert res["posts_new"] == 12              # 10 + 2; the shared one only once
    store = Store(paths.db)
    db = store.db
    assert db.execute("SELECT count(*) FROM posts WHERE post_key='1005'").fetchone()[0] == 1
    row = store.post("1005")
    assert row["author_count"] == 2 and row["is_page_author"] == 1
    assert row["title"] == f"{F.PAGE_NAME2} and 1 other"
    links = {r["page_url"].rsplit("/", 1)[1]: r["is_author"]
             for r in db.execute("SELECT * FROM post_pages WHERE post_key='1005'")}
    assert links == {F.VANITY: 1, F.VANITY2: 1}
    url1, url2 = f"{fb.base}/{F.VANITY}", f"{fb.base}/{F.VANITY2}"
    assert set(store.known_posts(url2)) == {"2001", "1005", "2002"}
    assert "1005" in store.known_posts(url1)
    # comments read once for the post, whichever page got there first
    assert row["comments_fetch_count"] == 1
    assert sum(1 for r in fb.requests if "/posts/pfbid01005" in r) == 1
    kept = {r["comment_key"]: r["keep_reason"] for r in
            db.execute("SELECT * FROM comments WHERE post_key='1005'")}
    assert kept["7501"] == "page_author"       # the co-author's comment with the link
    # the export names both representatives
    out = tmp_path / "posts.jsonl"
    export(store, "jsonl", out)
    post = next(json.loads(l) for l in out.read_text().splitlines() if json.loads(l)["post_key"] == "1005")
    assert sorted(post["rep_ids"]) == ["v123", "v456"]
    assert post["collaborative"] is True
    assert [a["name"] for a in post["authors"]] == [F.PAGE_NAME2, F.PAGE_NAME]
    assert {p["page_url"].rsplit("/", 1)[1] for p in post["pages"]} == {F.VANITY, F.VANITY2}
    # export filtered to the second page includes the shared post
    n = export(store, "jsonl", tmp_path / "p2.jsonl", page_url=url2)
    assert n == 3
    store.close()

    # an incremental re-run: both pages are caught up / at their end, nothing new
    res = run_once(paths, opts, bcfg, _fast(refresh_window_s=60, stop_after_known=2))
    assert res["status"] == "ok" and res["posts_new"] == 0 and res["posts_changed"] == 0


def test_a_never_ending_graphql_stream_does_not_hang_the_run(env):
    """facebook.com keeps some GraphQL responses streaming open; reading such a
    body used to block forever (a real run sat on its first permalink for an hour)."""
    import threading
    import time
    fb, paths, opts, bcfg = env
    fb.hang_permalinks = True
    result: dict = {}
    t = threading.Thread(target=lambda: result.update(run_once(paths, opts, bcfg, _fast())),
                         daemon=True)
    started = time.monotonic()
    t.start()
    t.join(150)
    assert not t.is_alive(), "the run hung on a streaming response"
    assert result["status"] == "ok", result
    assert time.monotonic() - started < 150
    store = Store(paths.db)
    kept = {r["comment_key"] for r in store.db.execute("SELECT * FROM comments WHERE post_key='1001'")}
    assert kept == {"7003"}                    # the permalink was still read
    assert fb.hangs >= 1                       # the stream really was open meanwhile


def test_watchdog_restarts_a_stuck_browser_and_moves_on(env, tmp_path, monkeypatch):
    """Whatever a browser call hangs on, the page gets a deadline: the browser is
    killed, the page is marked timed out, and the run continues with a new one."""
    import threading
    import time
    from fbarchive import browser
    fb, paths, opts, bcfg = env
    pages = tmp_path / "two.csv"
    pages.write_text(f"név;id;facebook\nTeszt Képviselő;v123;{fb.base}/{F.VANITY}\n"
                     f"Második Képviselő;v456;{fb.base}/{F.VANITY2}\n")
    opts = RunOptions(pages_csv=pages, cookies=opts.cookies)
    fb.hang_permalinks = {F.VANITY}
    # read bodies the old way, blocking until they end: the stream on the first
    # page's post pages then hangs the crawl for real
    monkeypatch.setattr(browser.Capture, "_finished", lambda self, resp: True)
    result: dict = {}
    t = threading.Thread(target=lambda: result.update(
        run_once(paths, opts, bcfg, _fast(page_timeout_s=25))), daemon=True)
    started = time.monotonic()
    t.start()
    t.join(240)
    assert not t.is_alive(), "the watchdog did not unstick the run"
    assert result["status"] == "ok", result
    assert (result["pages_ok"], result["pages_failed"]) == (1, 1)
    assert time.monotonic() - started < 240
    store = Store(paths.db)
    p1 = store.page(f"{fb.base}/{F.VANITY}")
    p2 = store.page(f"{fb.base}/{F.VANITY2}")
    assert p1["status"] == "error" and "timed out" in p1["last_error"]
    assert p1["last_crawled_at"]                 # goes to the back of the queue next time
    assert p2["status"] == "ok"                  # crawled by the fresh browser
    assert {"2001", "2002"} <= set(store.known_posts(f"{fb.base}/{F.VANITY2}"))
    # the posts the stuck page saved before it hung are kept
    assert len(store.known_posts(f"{fb.base}/{F.VANITY}")) >= 2


def test_a_logged_out_session_stops_the_run(env):
    """A dead session is not always a redirect: facebook.com may render the page
    logged out (a few posts, then a login dialog). That must stop the run, not be
    archived as a timeline that ends after a dozen posts."""
    fb, paths, opts, bcfg = env
    fb.logged_out = True
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "login_required", res
    assert "logged out" in res["error"]
    store = Store(paths.db)
    assert store.db.execute("SELECT count(*) FROM posts").fetchone()[0] == 0


def test_comments_by_the_post_dialog_query(env):
    """--comments dialog: each post's comments come from one in-page query, sent
    with the session the page's own requests carried; no post page is opened
    unless the query has no answer for that post."""
    fb, paths, opts, bcfg = env
    fb.dialog_missing = {"1003"}
    res = run_once(paths, opts, bcfg, _fast(comments="dialog"))
    assert res["status"] == "ok", res
    store = Store(paths.db)
    db = store.db
    dialogs = [q for q in fb.queries if q[0] == DIALOG_QUERY]
    assert len(dialogs) == 10                  # every post, by query
    name, variables, form, headers = dialogs[0]
    assert form["fb_dtsg"] == SESSION["fb_dtsg"] and form["lsd"] == SESSION["lsd"]
    assert headers.get("x-fb-lsd") == SESSION["lsd"]
    assert form["doc_id"] == "8001" and variables[PROVIDED] is True
    assert variables["storyID"] == F.story_id("1001") and variables["feedLocation"] == "POST_PERMALINK_DIALOG"
    # the one the query did not answer was read from its page; no other page opened
    opened = [r for r in fb.requests if "/posts/pfbid0" in r]
    assert opened == [f"GET /{F.VANITY}/posts/pfbid01003"]
    # the same comments as with the post pages: only the page's own top-level one
    kept = {r["comment_key"]: r["keep_reason"] for r in
            db.execute("SELECT * FROM comments WHERE post_key='1001'")}
    assert kept == {"7003": "page_author"}
    assert db.execute("SELECT comments_fetch_count FROM posts WHERE post_key='1001'").fetchone()[0] == 1
    sources = {r[0] for r in db.execute("SELECT source FROM post_raw WHERE post_key='1001'")}
    assert sources == {"timeline", "dialog"}
    crawl = db.execute("SELECT * FROM crawls ORDER BY id DESC").fetchone()
    assert crawl["permalinks"] == 10
    store.close()


def test_a_rejected_dialog_query_falls_back_to_the_post_pages(env):
    """When Facebook no longer accepts the query (its doc_id rotated, say), the
    run reads the comments the old way instead of losing them."""
    fb, paths, opts, bcfg = env
    fb.dialog_broken = True
    res = run_once(paths, opts, bcfg, _fast(comments="dialog"))
    assert res["status"] == "ok", res
    assert sum(1 for q in fb.queries if q[0] == DIALOG_QUERY) == 1   # tried once, then browsed
    assert sum(1 for r in fb.requests if "/posts/pfbid0" in r) == 10
    store = Store(paths.db)
    kept = {r["comment_key"] for r in store.db.execute("SELECT * FROM comments WHERE post_key='1001'")}
    assert kept == {"7003"}
    store.close()


def test_before_auto_resumes_the_timeline_by_query(env):
    """--before auto: a later run continues the timeline below the oldest post
    archived so far, paging it with the timeline's own query (beforeTime +
    cursor) instead of scrolling past everything it already has."""
    fb, paths, opts, bcfg = env
    res = run_once(paths, opts, bcfg, _fast(max_posts=4, comments="off"))
    assert res["status"] == "ok" and res["posts_new"] == 4
    store = Store(paths.db)
    url = f"{fb.base}/{F.VANITY}"
    assert sorted(store.known_posts(url)) == ["1001", "1002", "1003", "1004"]
    assert store.page(url)["oldest_reached_ts"] == fb.ts("1004")
    store.close()

    n = len(fb.queries)
    res = run_once(paths, opts, bcfg, _fast(before_auto=True, comments="off"))
    assert res["status"] == "ok" and res["posts_new"] == 6, res
    ours = [q[1] for q in fb.queries[n:] if q[0] == TIMELINE_QUERY and q[1].get("beforeTime")]
    assert [v["cursor"] for v in ours] == [None, "1"]
    assert all(v["beforeTime"] == fb.ts("1004") and v[PROVIDED] is True for v in ours)
    assert all(q[2]["fb_dtsg"] == SESSION["fb_dtsg"] for q in fb.queries[n:])
    store = Store(paths.db)
    assert len(store.known_posts(url)) == 10
    crawl = store.db.execute("SELECT * FROM crawls ORDER BY id DESC").fetchone()
    assert crawl["stop_reason"] == "end_of_timeline" and crawl["posts_new"] == 6
    assert store.page(url)["oldest_reached_ts"] == fb.ts("1010")
    # the posts paged in are as complete as scrolled ones (1004 was scrolled, 1006 paged)
    assert store.post("1006")["text"] == "Poszt 1006 szövege #parlament"
    assert store.post("1006")["reactions"] == 42                # its deferred feedback patch
    store.close()


def test_a_run_through_the_ssh_tunnel(env, monkeypatch):
    """With PARLAMONITOR_SSH_* set, everything the run fetches — pages, GraphQL,
    media — goes through the tunnel: a real Chromium and the tunnel's real local
    proxy, over a stand-in SSH transport that connects wherever each
    ``direct-tcpip`` channel asks, as the SSH host would (loopback only: Chromium's
    own background calls to Google get refused rather than leave the machine)."""
    import socket
    from dataclasses import replace

    from fbarchive.ssh_proxy import SSHProxy

    from .test_ssh_proxy import _SockChannel

    fb, paths, opts, bcfg = env
    channels = []

    class _Direct:
        def is_active(self):
            return True

        def close(self):
            pass

        def open_channel(self, kind, dest, src):
            channels.append(dest)
            if dest[0] != "127.0.0.1":
                raise OSError(f"test: no network ({dest[0]})")
            return _SockChannel(socket.create_connection(dest, timeout=10))

    def connect(self):
        self._transport = self._client = _Direct()

    accepted = []
    get_request = fb._server.get_request

    def counting_get_request():
        conn = get_request()
        accepted.append(conn[1])
        return conn

    monkeypatch.setattr(fb._server, "get_request", counting_get_request)
    monkeypatch.setattr(SSHProxy, "_connect_transport", connect)
    bcfg = replace(bcfg, ssh_host="tunnel.example", ssh_user="u", ssh_key="/k")
    res = run_once(paths, opts, bcfg, _fast(comments="dialog"))
    assert res["status"] == "ok", res
    assert res["posts_new"] == 10 and res["media_downloaded"] > 0
    port = int(fb.base.rsplit(":", 1)[1])
    to_mock = [d for d in channels if d[0] == "127.0.0.1"]
    assert to_mock and {d[1] for d in to_mock} == {port}
    # every connection the mock accepted was one of the tunnel's channels: the
    # browser, its GraphQL queries and the media downloads all went through it
    assert len(accepted) == len(to_mock)


def _two_tunnels(monkeypatch, fb, sources: dict[str, str], gates: dict | None = None):
    """Stand-in SSH transports for several tunnels: each connects wherever its
    ``direct-tcpip`` channels ask, from a loopback address of its own (``sources``:
    SSH host → address), so the mock can tell the exits apart by IP, as Facebook
    does. ``gates``: SSH host → a condition its connection waits for. Returns
    (host, dest) of every channel opened."""
    import socket
    import time

    from fbarchive.ssh_proxy import SSHProxy

    from .test_ssh_proxy import _SockChannel

    channels = []

    class _Direct:
        def __init__(self, host):
            self.host = host

        def is_active(self):
            return True

        def close(self):
            pass

        def open_channel(self, kind, dest, src):
            channels.append((self.host, dest))
            if dest[0] != "127.0.0.1":
                raise OSError(f"test: no network ({dest[0]})")
            return _SockChannel(socket.create_connection(
                dest, timeout=10, source_address=(sources[self.host], 0)))

    def connect(self):
        gate = (gates or {}).get(self.host)
        deadline = time.monotonic() + 60
        while gate is not None and not gate() and time.monotonic() < deadline:
            time.sleep(0.05)
        self._transport = self._client = _Direct(self.host)

    monkeypatch.setattr(SSHProxy, "_connect_transport", connect)
    return channels


def _two_pages(fb, tmp_path) -> Path:
    pages = tmp_path / "two.csv"
    pages.write_text(f"név;id;facebook\nTeszt Képviselő;v123;{fb.base}/{F.VANITY}\n"
                     f"Második Képviselő;v456;{fb.base}/{F.VANITY2}\n")
    return pages


def test_logged_out_two_exits_crawl_at_once(env, tmp_path, monkeypatch):
    """FBARCHIVE_EXTRA_SSH_HOSTS: a browser per exit, each with a profile of its
    own, taking pages from one queue; every request leaves through a tunnel, and
    each crawl records the exit it went through."""
    from dataclasses import replace
    fb, paths, opts, bcfg = env
    opts = RunOptions(pages_csv=_two_pages(fb, tmp_path), cookies=None)
    channels = _two_tunnels(monkeypatch, fb, {"a.example": "127.0.0.1", "b.example": "127.0.0.2"})
    bcfg = replace(bcfg, ssh_host="a.example", ssh_user="u", ssh_key="/k", ssh_extra="b.example")
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "ok" and res["error"] is None, res
    assert (res["pages_ok"], res["pages_failed"]) == (2, 0)
    assert set(res["exits"]) == {"a.example:22", "b.example:22"}
    assert res["loads"] == sum(e["loads"] for e in res["exits"].values())
    assert sum(e["pages_ok"] for e in res["exits"].values()) == 2
    assert paths.anon_profile.is_dir() and paths.anon_profile_for("b.example_22").is_dir()
    assert {h for h, _ in channels} == {"a.example", "b.example"}       # both tunnels were used
    assert set(fb.clients) <= {"127.0.0.1", "127.0.0.2"}
    assert _no_graphql(fb)
    store = Store(paths.db)
    vias = {r["page_url"]: r["via"] for r in store.db.execute("SELECT * FROM crawls")}
    assert len(vias) == 2 and set(vias.values()) <= {"a.example:22", "b.example:22"}
    assert {r["status"] for r in store.db.execute("SELECT status FROM pages")} == {"ok"}
    assert {"2001", "2002"} <= set(store.known_posts(f"{fb.base}/{F.VANITY2}"))
    assert len(store.known_posts(f"{fb.base}/{F.VANITY}")) == 10
    store.close()


def test_logged_out_a_walled_exit_hands_its_page_to_the_others(env, tmp_path, monkeypatch):
    """Facebook walls one exit's IP: that exit drops out of the run, the page it
    was on goes back to the queue, and the other exit crawls it. Every page got
    crawled, so the run is ok — and says which exit was walled."""
    from dataclasses import replace
    fb, paths, opts, bcfg = env
    opts = RunOptions(pages_csv=_two_pages(fb, tmp_path), cookies=None)
    fb.walled_clients = {"127.0.0.2"}
    # a.example connects only once b.example, the walled one, has taken the first page
    _two_tunnels(monkeypatch, fb, {"a.example": "127.0.0.1", "b.example": "127.0.0.2"},
                 gates={"a.example": lambda: "127.0.0.2" in fb.clients})
    bcfg = replace(bcfg, ssh_host="a.example", ssh_user="u", ssh_key="/k", ssh_extra="b.example")
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "ok", res
    assert (res["pages_ok"], res["pages_failed"]) == (2, 0)
    assert res["exits"]["b.example:22"]["status"] == "blocked"
    assert res["exits"]["a.example:22"] == dict(res["exits"]["a.example:22"], status="ok", pages_ok=2)
    assert res["error"].startswith("b.example:22 stopped (blocked): login wall")
    assert "127.0.0.2" in fb.clients
    store = Store(paths.db)
    crawls = [(r["page_url"], r["via"], r["status"])
              for r in store.db.execute("SELECT * FROM crawls ORDER BY id")]
    first, second = f"{fb.base}/{F.VANITY2}", f"{fb.base}/{F.VANITY}"   # never crawled: by URL
    assert crawls[0] == (first, "b.example:22", "blocked")
    assert sorted(crawls[1:]) == sorted([(first, "a.example:22", "ok"),
                                         (second, "a.example:22", "ok")])
    assert {"2001", "2002"} <= set(store.known_posts(first))
    assert len(store.known_posts(second)) == 10
    assert store.db.execute("SELECT status FROM runs").fetchone()[0] == "ok"
    store.close()


def test_logged_out_every_exit_walled_is_a_blocked_run(env, tmp_path, monkeypatch):
    from dataclasses import replace
    fb, paths, opts, bcfg = env
    opts = RunOptions(pages_csv=_two_pages(fb, tmp_path), cookies=None)
    fb.walled_clients = {"127.0.0.1", "127.0.0.2"}
    _two_tunnels(monkeypatch, fb, {"a.example": "127.0.0.1", "b.example": "127.0.0.2"})
    bcfg = replace(bcfg, ssh_host="a.example", ssh_user="u", ssh_key="/k", ssh_extra="b.example")
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "blocked", res
    assert {e["status"] for e in res["exits"].values()} == {"blocked"}
    store = Store(paths.db)
    # neither page was crawled: both stay first in line
    assert [r[0] for r in store.db.execute("SELECT last_crawled_at FROM pages")] == [None, None]
    store.close()


def test_logged_out_an_extra_exit_whose_tunnel_is_down_leaves_the_rest(env, tmp_path, monkeypatch):
    """An extra SSH host that will not come up (here: its key is missing) fails
    that exit alone; the main route crawls every page."""
    from dataclasses import replace

    from fbarchive.ssh_proxy import SSHProxy
    fb, paths, opts, bcfg = env
    opts = RunOptions(pages_csv=_two_pages(fb, tmp_path), cookies=None)
    real = SSHProxy._connect_transport
    _two_tunnels(monkeypatch, fb, {"a.example": "127.0.0.1"})
    stand_in = SSHProxy._connect_transport
    monkeypatch.setattr(SSHProxy, "_connect_transport",
                        lambda self: stand_in(self) if self.host == "a.example" else real(self))
    bcfg = replace(bcfg, ssh_host="a.example", ssh_user="u", ssh_key="/k",
                   ssh_extra=f"b.example={tmp_path / 'missing-key'}")
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "ok" and (res["pages_ok"], res["pages_failed"]) == (2, 0), res
    assert res["exits"]["b.example:22"] == dict(status="tunnel_down", loads=0, pages_ok=0,
                                                pages_failed=0)
    assert res["error"].startswith("b.example:22 stopped (tunnel_down): Could not load SSH key")


def test_a_browser_kill_takes_only_its_own_browser(env, tmp_path):
    """The watchdog of one exit kills its own Chromium, not the other exits' —
    found by its profile, whose name may begin like another's."""
    import threading

    from fbarchive.browser import BrowserSession
    _fb, _paths, _opts, bcfg = env
    ready, killed, out = threading.Event(), threading.Event(), {}

    def other():
        with BrowserSession(bcfg, tmp_path / "profile-anon-b", None) as s:
            page = s.new_page()
            page.set_content("<p>still here</p>")
            ready.set()
            killed.wait(60)
            out["text"] = page.inner_text("p")

    t = threading.Thread(target=other)
    t.start()
    assert ready.wait(60)
    s = BrowserSession(bcfg, tmp_path / "profile-anon", None).__enter__()
    try:
        page = s.new_page()
        assert s.kill()
        with pytest.raises(Exception):
            page.evaluate("1")
    finally:
        s.close_quietly()
        killed.set()
        t.join(60)
    assert out["text"] == "still here"


# --- logged out: the Page Plugin feed + the posts' own pages ---------------------

def _no_graphql(fb) -> bool:
    return not any(r.startswith("POST /api/graphql") for r in fb.requests)


def test_logged_out_crawl_through_the_page_plugin(env):
    """Without cookies: the posts in the page's HTML, then the page's Page Plugin
    feed, paged by cursor, and each post not archived yet opened once from its
    own page. Not one GraphQL request, and a browser profile of its own."""
    fb, paths, opts, bcfg = env
    opts.cookies = None
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "ok", res
    assert res["posts_new"] == 10 and res["pages_failed"] == 0
    assert _no_graphql(fb)
    assert paths.anon_profile.is_dir() and not paths.profile.exists()

    store = Store(paths.db)
    db = store.db
    assert sorted(store.known_posts(f"{fb.base}/{F.VANITY}")) == [str(1001 + i) for i in range(10)]
    page = db.execute("SELECT * FROM pages").fetchone()
    assert page["fb_id"] == F.PAGE_ID and page["name"] == F.PAGE_NAME and page["status"] == "ok"
    assert db.execute("SELECT followers FROM page_snapshots").fetchone()[0] == 12000
    crawl = db.execute("SELECT * FROM crawls ORDER BY id DESC").fetchone()
    assert crawl["stop_reason"] == "end_of_timeline" and crawl["scrolls"] == 2   # 2 feed pages
    # the feed was paged with the plugin's own session header and the cursor it gave
    assert [c for c, _ in fb.plugin_requests] == [None, "AQH1"]
    assert all(h.get("x-fb-lsd") == "LSD-PLUGIN" for _, h in fb.plugin_requests)
    # the 2 posts in the HTML were stored from it, the other 8 opened from the feed;
    # the shared original inside 1003 was not taken for a post of the page
    opened = [r for r in fb.requests if "/posts/pfbid0" in r]
    assert {r.split("pfbid0")[1].split("?")[0] for r in opened} == {str(1001 + i) for i in range(10)}
    assert not any("9003" in r for r in fb.requests)
    # every Facebook load was counted (the page, the plugin, its feed requests, the posts)
    assert crawl["loads"] == res["loads"] == 2 + len(fb.plugin_requests) + len(opened)
    assert db.execute("SELECT loads FROM runs").fetchone()[0] == res["loads"]
    p = store.post("1006")
    assert p["text"] == "Poszt 1006 szövege #parlament" and p["reactions"] == 120
    assert {r[0] for r in db.execute("SELECT source FROM post_raw WHERE post_key='1006'")} == {"permalink"}
    # comments as logged in: only the page's own top-level one; each read once
    kept = {r["comment_key"]: r["keep_reason"] for r in
            db.execute("SELECT * FROM comments WHERE post_key='1001'")}
    assert kept == {"7003": "page_author"}
    counts = {r[0]: r[1] for r in db.execute("SELECT post_key, comments_fetch_count FROM posts")}
    assert set(counts.values()) == {1}
    assert db.execute("SELECT count(*) FROM media WHERE downloaded_at IS NOT NULL").fetchone()[0] > 0
    store.close()

    # --- next run: one new post on top; caught up on the first feed page ---------
    # (the posts are 10 h apart, so most are inside the 3-day refresh window: archived
    # posts count toward "caught up" whatever their age — the feed refreshes nothing)
    fb.add_post_on_top("1000")
    n_req, n_feed = len(fb.requests), len(fb.plugin_requests)
    res = run_once(paths, opts, bcfg, _fast(stop_after_known=4))
    assert res["status"] == "ok" and res["posts_new"] == 1, res
    assert len(fb.plugin_requests) - n_feed == 1
    opened = [r for r in fb.requests[n_req:] if "/posts/pfbid0" in r]
    assert opened == [f"GET /{F.VANITY}/posts/pfbid01000"]
    store = Store(paths.db)
    assert store.post("1000")["text"] == "Friss poszt"
    crawl = store.db.execute("SELECT * FROM crawls ORDER BY id DESC").fetchone()
    assert crawl["stop_reason"] == "caught_up"
    store.close()
    assert _no_graphql(fb)


def test_logged_out_a_login_wall_is_a_block_not_a_dead_session(env):
    """Logged out there is no session to renew: a redirect to the login page is
    Facebook turning this IP's anonymous visitors away — wait it out (the daemon's
    "blocked" backoff), don't ask for cookies. A walled page view alone does not
    stop the run (the plugin feed is read); the walled post page does."""
    fb, paths, opts, bcfg = env
    opts.cookies = None
    fb.login_wall = True
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "blocked", res
    assert "login wall" in res["error"] and "/posts/" in res["error"]
    assert any("/plugins/page.php" in r for r in fb.requests)
    store = Store(paths.db)
    page = store.db.execute("SELECT * FROM pages").fetchone()
    # it was not crawled: still first in line for the next run
    assert page["last_crawled_at"] is None and "login wall" in page["last_error"]
    crawl = store.db.execute("SELECT * FROM crawls").fetchone()
    # the page view, the plugin page, its two feed requests, the first post page
    assert crawl["status"] == "blocked" and crawl["loads"] == res["loads"] == 5
    assert store.db.execute("SELECT count(*) FROM posts").fetchone()[0] == 0
    store.close()


def _two_pages(fb, tmp_path):
    pages = tmp_path / "two.csv"
    pages.write_text(f"név;id;facebook\n{F.PAGE_NAME};v123;{fb.base}/{F.VANITY}\n"
                     f"{F.PAGE_NAME2};v456;{fb.base}/{F.VANITY2}\n")
    return pages


def _page_views(fb) -> list[str]:
    return [r for r in fb.requests if r.split("?")[0] in (f"GET /{F.VANITY}", f"GET /{F.VANITY2}")]


def test_logged_out_a_wall_on_page_views_only_reads_every_page_through_its_feed(env, tmp_path):
    """Facebook walls logged-out page views off first (both walls of 2026-11-28/29 met
    a page's own view, never a post page). Nothing but the page facts depends on
    it: the run notes the wall, stops asking for page views, and archives every
    page from its plugin feed and its posts' own pages."""
    fb, paths, _opts, bcfg = env
    fb.page_wall = True
    res = run_once(paths, RunOptions(pages_csv=_two_pages(fb, tmp_path), cookies=None), bcfg,
                   _fast())
    assert res["status"] == "ok" and (res["pages_ok"], res["pages_failed"]) == (2, 0), res
    assert len(_page_views(fb)) == 1           # met once, then not asked for again
    store = Store(paths.db)
    assert len(store.known_posts(f"{fb.base}/{F.VANITY}")) == 10
    assert set(store.known_posts(f"{fb.base}/{F.VANITY2}")) == {"2001", "1005", "2002"}
    p = store.post("1006")
    assert p["text"] == "Poszt 1006 szövege #parlament" and p["reactions"] == 120
    kept = {r["comment_key"]: r["keep_reason"] for r in
            store.db.execute("SELECT * FROM comments WHERE post_key='1001'")}
    assert kept == {"7003": "page_author"}      # the page's own comment, still recognised
    # no page facts without a page view
    assert store.db.execute("SELECT count(*) FROM page_snapshots").fetchone()[0] == 0
    run = store.db.execute("SELECT * FROM runs").fetchone()
    assert run["status"] == "ok" and "page views behind a login wall" in run["error"]
    assert all(r["status"] == "ok" and r["last_crawled_at"] for r in
               store.db.execute("SELECT * FROM pages"))
    store.close()
    assert _no_graphql(fb)


def test_logged_out_page_views_are_weekly_and_comments_read_once(env):
    """Logged out every load counts toward the wall: a page's own view (its facts)
    is opened once a week, its posts are read every run, and a post's comments are
    read when it is found — not again at a day old."""
    fb, paths, opts, bcfg = env
    opts.cookies = None
    assert run_once(paths, opts, bcfg, _fast())["status"] == "ok"
    assert len(_page_views(fb)) == 1
    store = Store(paths.db)
    assert store.page(f"{fb.base}/{F.VANITY}")["page_viewed_at"]
    # as if each post had been read an hour old: logged in, all due for the day-old read
    store.db.execute("UPDATE posts SET comments_fetched_at = "
                     "strftime('%Y-%m-%dT%H:%M:%S+00:00', created_ts + 3600, 'unixepoch')")
    store.commit()
    store.close()

    fb.add_post_on_top("1000")
    n_req = len(fb.requests)
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "ok" and res["posts_new"] == 1 and res["error"] is None, res
    assert len(_page_views(fb)) == 1            # not due again for a week
    opened = [r for r in fb.requests[n_req:] if "/posts/" in r]
    assert opened == [f"GET /{F.VANITY}/posts/pfbid01000"]      # the new post, no re-reads
    store = Store(paths.db)
    assert store.post("1000")["text"] == "Friss poszt"
    assert store.db.execute("SELECT count(*) FROM page_snapshots").fetchone()[0] == 1
    store.close()

    # 0: the page view on every run
    run_once(paths, opts, bcfg, _fast(page_view_every_s=0))
    assert len(_page_views(fb)) == 2


def test_logged_out_a_walled_plugin_stops_the_run(env):
    """Page views and the plugin page both redirect to the login page: nothing
    left to read the page through — a block, as before."""
    fb, paths, opts, bcfg = env
    opts.cookies = None
    fb.page_wall = fb.plugin_wall = True
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "blocked", res
    assert "login wall" in res["error"] and "plugin" in res["error"]
    assert res["loads"] == 2                    # the page view, the plugin page
    store = Store(paths.db)
    assert store.db.execute("SELECT last_crawled_at FROM pages").fetchone()[0] is None
    store.close()


def test_logged_out_a_plugin_that_sends_itself_to_the_login_page_stops_the_run(env):
    """The plugin page's own script goes to the login page as soon as its feed
    request is answered (what datacenter IPs got, 2026-12-03): the answer's body
    goes with the page. A login wall — not a page error to carry on after."""
    fb, paths, opts, bcfg = env
    opts.cookies = None
    fb.plugin_js_wall = True
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "blocked", res
    assert "login wall" in res["error"] and "plugin page" in res["error"], res["error"]
    assert res["loads"] == 3                    # the page view, the plugin page, its feed request
    store = Store(paths.db)
    assert store.db.execute("SELECT last_crawled_at FROM pages").fetchone()[0] is None
    store.close()


def test_logged_out_a_plugin_that_shows_no_timeline_then_goes_to_the_login_page_stops_the_run(env):
    """The plugin of a walled-off IP can answer with an empty timeline, and go to
    the login page only a moment later (a home IP, 2026-12-04). A login wall — not
    a page without a feed, which later runs would crawl once a week only."""
    fb, paths, opts, bcfg = env
    opts.cookies = None
    fb.plugin_late_wall = True
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "blocked", res
    assert "login wall" in res["error"] and "showed no timeline" in res["error"], res["error"]
    assert res["loads"] == 3                    # the page view, the plugin page, its feed request
    store = Store(paths.db)
    assert store.db.execute("SELECT last_crawled_at FROM pages").fetchone()[0] is None
    assert [tuple(r) for r in store.db.execute("SELECT status, stop_reason FROM crawls")] \
        == [("blocked", "")]
    store.close()


def test_logged_out_a_page_that_had_a_feed_is_not_made_quiet_by_one_crawl_without_it(
        env, tmp_path, monkeypatch):
    """A page whose plugin feed was read before, and whose plugin then shows no
    timeline without any sign of a wall, is still crawled every run; a page whose
    plugin never had a feed is crawled once a week."""
    from fbarchive import plugin, runner
    monkeypatch.setattr(plugin, "LOGIN_REDIRECT_WAIT_S", 0.5)
    fb, paths, _opts, bcfg = env
    opts = RunOptions(pages_csv=_two_pages(fb, tmp_path), cookies=None)
    fb.no_plugin = {F.VANITY2}
    assert run_once(paths, opts, bcfg, _fast())["status"] == "ok"
    fb.empty_feed = {F.VANITY}
    assert run_once(paths, opts, bcfg, _fast(quiet_every_s=0))["status"] == "ok"
    store = Store(paths.db)
    first, second = f"{fb.base}/{F.VANITY}", f"{fb.base}/{F.VANITY2}"
    assert {r["page_url"]: (r["status"], r["stop_reason"]) for r in store.db.execute(
        "SELECT page_url, status, stop_reason FROM crawls WHERE run_id=2")} \
        == {first: ("ok", "no_plugin"), second: ("ok", "no_plugin")}
    assert store.pages_with_feed() == {first}
    monkeypatch.setattr(runner, "page_view_due", lambda *a: False)   # not their weekly turn
    quiet = runner._not_due(store, store.active_pages(), opts, _fast(quiet_after_s=10**10),
                            logged_out=True)
    assert quiet == {second: "no plugin feed"}
    store.close()


def _graphql_posts(fb) -> int:
    return sum(r.startswith("POST /api/graphql") for r in fb.requests)


def test_logged_out_graphql_is_refused_and_the_http_cache_kept(env, caplog):
    """Logged out, the pages' own GraphQL requests never reach Facebook — refused
    by Chromium's request blocking, which (unlike a Playwright route) keeps the
    HTTP cache: the site's scripts are downloaded once, not on every load."""
    fb, paths, opts, bcfg = env
    opts.cookies = None
    fb.static_js = fb.graphql_on_load = True
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "ok" and res["posts_new"] == 10, res
    assert _no_graphql(fb)
    html = [r for r in fb.requests if "/posts/pfbid0" in r or "/plugins/page.php" in r]
    assert len(html) >= 9
    assert fb.requests.count("GET /static/app.js") == 1
    assert "Playwright route" not in caplog.text


def test_logged_out_without_chromiums_blocking_graphql_is_routed_away(env, caplog, monkeypatch):
    """A Chromium that refuses the blocking call: the old route takes over (no
    GraphQL; the cache is off, so the scripts come again on every load)."""
    from fbarchive import browser
    monkeypatch.setattr(browser, "GRAPHQL_BLOCKED_URLS", "not a list")
    fb, paths, opts, bcfg = env
    opts.cookies = None
    fb.static_js = fb.graphql_on_load = True
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "ok" and res["posts_new"] == 10, res
    assert _no_graphql(fb)
    assert fb.requests.count("GET /static/app.js") > 1
    assert "request blocking could not be set" in caplog.text


def test_logged_out_a_graphql_request_that_gets_through_brings_the_route_back(env, caplog,
                                                                               monkeypatch):
    """Blocking accepted but not working (here: a pattern that matches nothing):
    the first GraphQL answer is noticed, and the route stops every later one."""
    from fbarchive import browser
    monkeypatch.setattr(browser, "GRAPHQL_BLOCKED_URLS", ["*/matches-nothing*"])
    fb, paths, opts, bcfg = env
    opts.cookies = None
    fb.graphql_on_load = True
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "ok" and res["posts_new"] == 10, res
    html = [r for r in fb.requests if "/posts/pfbid0" in r or "/plugins/page.php" in r]
    assert 1 <= _graphql_posts(fb) <= 2 < len(html)
    assert "a GraphQL request got through" in caplog.text


def test_logged_out_feeds_that_keep_failing_behind_a_page_wall_stop_the_run(env, tmp_path,
                                                                            monkeypatch):
    """With page views walled, pages that had a plugin feed and now give none, one
    after the other, mean the plugin is walled too without saying so: stop, rather
    than mark every page crawled with nothing read."""
    from fbarchive import crawler, plugin
    monkeypatch.setattr(plugin, "RENDERER_WAIT_S", 1.0)
    monkeypatch.setattr(crawler, "FEEDLESS_LIMIT", 2)
    fb, paths, _opts, bcfg = env
    opts = RunOptions(pages_csv=_two_pages(fb, tmp_path), cookies=None)
    assert run_once(paths, opts, bcfg, _fast())["status"] == "ok"
    fb.page_wall = True
    fb.no_plugin = {F.VANITY, F.VANITY2}
    res = run_once(paths, opts, bcfg, _fast(page_view_every_s=0))     # views due again
    assert res["status"] == "blocked", res
    assert "plugin feed failed on 2 pages in a row" in res["error"]
    store = Store(paths.db)
    crawls = store.db.execute("SELECT status, stop_reason FROM crawls WHERE run_id=2 "
                              "ORDER BY id").fetchall()
    assert [tuple(c) for c in crawls] == [("ok", "no_plugin"), ("blocked", "")]
    store.close()


def test_logged_out_a_profile_without_plugin_keeps_what_its_html_shows(env, tmp_path, monkeypatch):
    """Personal profiles have no Page Plugin: the crawl keeps the posts the
    timeline's HTML carries and moves on."""
    from fbarchive import plugin
    monkeypatch.setattr(plugin, "RENDERER_WAIT_S", 1.0)
    fb, paths, opts, bcfg = env
    pages = tmp_path / "two.csv"
    pages.write_text(f"név;id;facebook\n{F.PAGE_NAME};v123;{fb.base}/{F.VANITY}\n"
                     f"{F.PAGE_NAME2};v456;{fb.base}/{F.VANITY2}\n")
    fb.no_plugin = {F.VANITY2}
    res = run_once(paths, RunOptions(pages_csv=pages, cookies=None), bcfg,
                   _fast(comments="dialog"))           # dialog: read from the pages instead
    assert res["status"] == "ok" and res["pages_ok"] == 2, res
    store = Store(paths.db)
    assert set(store.known_posts(f"{fb.base}/{F.VANITY2}")) == {"2001", "1005"}   # initial=2
    crawl = store.db.execute("SELECT c.* FROM crawls c WHERE c.page_url LIKE ?",
                             (f"%{F.VANITY2}",)).fetchone()
    assert crawl["stop_reason"] == "no_plugin" and crawl["status"] == "ok"
    # the collaborative post was archived once, under both pages
    assert len(store.known_posts(f"{fb.base}/{F.VANITY}")) == 10
    assert store.db.execute("SELECT count(*) FROM post_pages WHERE post_key='1005'").fetchone()[0] == 2
    store.close()
    assert _no_graphql(fb)


def test_logged_out_the_newer_plugin_is_paged_by_the_classic_request(env):
    """The newer plugin page embeds five posts as JSON, without links and without
    paging. The crawl sends the classic plugin's renderer request for it instead
    (its config, the page's LSD token), and pages that as usual."""
    fb, paths, opts, bcfg = env
    opts.cookies = None
    fb.embedded_plugin = {F.VANITY}
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "ok" and res["posts_new"] == 10, res
    assert [c for c, _ in fb.plugin_requests] == [None, "AQH1"]
    assert all(h.get("x-fb-lsd") == "LSD-PLUGIN" for _, h in fb.plugin_requests)
    first = next(r for r in fb.requests if "/platform/plugin/tab/renderer" in r)
    from urllib.parse import parse_qs, urlparse
    config = json.loads(parse_qs(urlparse(first.split(" ", 1)[1]).query)["config_json"][0])
    assert config["href"] == f"{fb.base}/{F.VANITY}" and config["app_id"] and config["tabs"] == "timeline"
    assert _no_graphql(fb)


def test_logged_out_a_page_hidden_from_logged_out_visitors_is_read_through_its_feed(env, tmp_path):
    """Some pages show logged-out visitors "this content isn't available" while
    their plugin feed and their posts' pages work: archived from those. A hidden
    page without a feed is recorded as unavailable."""
    fb, paths, opts, bcfg = env
    pages = tmp_path / "two.csv"
    pages.write_text(f"név;id;facebook\n{F.PAGE_NAME};v123;{fb.base}/{F.VANITY}\n"
                     f"{F.PAGE_NAME2};v456;{fb.base}/{F.VANITY2}\n")
    fb.hidden_pages = {F.VANITY, F.VANITY2}
    fb.embedded_plugin = {F.VANITY2}           # a feed request is sent for it, and refused:
    fb.no_plugin = {F.VANITY2}
    res = run_once(paths, RunOptions(pages_csv=pages, cookies=None), bcfg, _fast())
    assert res["status"] == "ok" and (res["pages_ok"], res["pages_failed"]) == (1, 1), res
    store = Store(paths.db)
    assert len(store.known_posts(f"{fb.base}/{F.VANITY}")) == 10
    assert store.page(f"{fb.base}/{F.VANITY}")["status"] == "ok"
    p2 = store.page(f"{fb.base}/{F.VANITY2}")
    assert p2["status"] == "unavailable" and "no plugin feed" in p2["last_error"]
    # no snapshot of a page that showed nothing
    assert store.db.execute("SELECT count(*) FROM page_snapshots").fetchone()[0] == 0
    store.close()


def _feed_requests(fb, vanity: str | None = None) -> list[str]:
    """The plugin feed requests, by the page their config names."""
    from urllib.parse import parse_qs, urlparse
    out = []
    for r in fb.requests:
        if "/platform/plugin/tab/renderer" in r:
            q = parse_qs(urlparse(r.split(" ", 1)[1]).query)
            href = json.loads(q["config_json"][0])["href"].rstrip("/").rsplit("/", 1)[-1]
            if vanity is None or href == vanity:
                out.append(href)
    return out


def test_logged_out_one_plugin_page_serves_every_pages_feed(env, tmp_path):
    """The plugin page is opened once a browser session; every later page's feed
    request goes out from it, naming that page: one load a page instead of two."""
    fb, paths, _opts, bcfg = env
    res = run_once(paths, RunOptions(pages_csv=_two_pages(fb, tmp_path), cookies=None), bcfg,
                   _fast())
    assert res["status"] == "ok" and (res["pages_ok"], res["pages_failed"]) == (2, 0), res
    plugin_pages = [r for r in fb.requests if "/plugins/page.php" in r]
    store = Store(paths.db)
    first, second = store.db.execute("SELECT * FROM crawls ORDER BY id").fetchall()
    v1, v2 = (c["page_url"].rsplit("/", 1)[-1] for c in (first, second))
    assert len(plugin_pages) == 1 and v1 in plugin_pages[0]
    # the second page's feed, both feed pages of it, came from the first one's plugin
    assert _feed_requests(fb, v2) == [v2] * second["scrolls"] and second["scrolls"] == 2
    assert all(h.get("x-fb-lsd") == "LSD-PLUGIN" for _, h in fb.plugin_requests)
    assert len(store.known_posts(f"{fb.base}/{F.VANITY}")) == 10
    assert set(store.known_posts(f"{fb.base}/{F.VANITY2}")) == {"2001", "1005", "2002"}
    opened = [r for r in fb.requests if f"/{v2}/posts/" in r]
    # its page view, its feed requests, its posts' pages — no plugin page
    assert second["loads"] == 1 + second["scrolls"] + len(opened)
    assert first["loads"] + second["loads"] == res["loads"]
    store.close()


def test_logged_out_a_feed_refused_from_the_shared_tab_opens_its_own_plugin(env, tmp_path):
    fb, paths, _opts, bcfg = env
    fb.refuse_foreign = {F.VANITY, F.VANITY2}
    res = run_once(paths, RunOptions(pages_csv=_two_pages(fb, tmp_path), cookies=None), bcfg,
                   _fast())
    assert res["status"] == "ok" and (res["pages_ok"], res["pages_failed"]) == (2, 0), res
    assert len([r for r in fb.requests if "/plugins/page.php" in r]) == 2
    store = Store(paths.db)
    second = store.db.execute("SELECT * FROM crawls ORDER BY id DESC").fetchone()
    v2 = second["page_url"].rsplit("/", 1)[-1]
    # refused from the other page's plugin, then read through its own: one load more
    assert len(_feed_requests(fb, v2)) == 1 + second["scrolls"]
    assert len(store.known_posts(f"{fb.base}/{F.VANITY}")) == 10
    assert set(store.known_posts(f"{fb.base}/{F.VANITY2}")) == {"2001", "1005", "2002"}
    store.close()


def test_logged_out_caught_up_after_two_archived_posts(env):
    """The plugin feed is newest first: two archived posts in a row mean caught up
    (logged in it takes four). Two new posts + two archived ones fit one feed page."""
    fb, paths, opts, bcfg = env
    opts.cookies = None
    assert run_once(paths, opts, bcfg, _fast())["status"] == "ok"
    fb.add_post_on_top("3000", ts=fb.now + 60)
    fb.add_post_on_top("3001", ts=fb.now + 120)
    n_feed = len(fb.plugin_requests)
    res = run_once(paths, opts, bcfg, _fast())
    assert res["status"] == "ok" and res["posts_new"] == 2, res
    assert len(fb.plugin_requests) - n_feed == 1
    store = Store(paths.db)
    crawl = store.db.execute("SELECT * FROM crawls ORDER BY id DESC").fetchone()
    assert crawl["stop_reason"] == "caught_up"
    store.close()


def test_logged_out_quiet_pages_are_crawled_weekly(env, tmp_path):
    """A page that has posted nothing for two weeks is crawled on its weekly turn
    only; the run still counts as a complete pass (the daemon's catch-up check)."""
    fb, paths, _opts, bcfg = env
    opts = RunOptions(pages_csv=_two_pages(fb, tmp_path), cookies=None)
    assert run_once(paths, opts, bcfg, _fast())["status"] == "ok"
    quiet = f"{fb.base}/{F.VANITY2}"
    store = Store(paths.db)
    store.db.execute("""UPDATE posts SET created_ts = created_ts - 30 * 86400 WHERE page_url = ?
                          OR post_key IN (SELECT post_key FROM post_pages WHERE page_url = ?)""",
                     (quiet, quiet))
    store.commit()
    store.close()

    res = run_once(paths, opts, bcfg, _fast())         # crawled just now: not its turn
    assert res["status"] == "ok" and (res["pages_ok"], res["pages_skipped"]) == (1, 1), res
    store = Store(paths.db)
    crawled = [r[0] for r in store.db.execute("SELECT page_url FROM crawls WHERE run_id = ?",
                                              (res["run_id"],))]
    assert crawled == [f"{fb.base}/{F.VANITY}"]
    run = store.db.execute("SELECT * FROM runs WHERE id = ?", (res["run_id"],)).fetchone()
    assert run["pages_total"] == 2 and run["pages_skipped"] == 1
    assert store.last_full_run()["id"] == res["run_id"]
    store.close()

    # 0: every page every run; and a page asked for by name is never skipped
    assert run_once(paths, opts, bcfg, _fast(quiet_every_s=0))["pages_skipped"] == 0
    only = RunOptions(pages_csv=opts.pages_csv, cookies=None, only=[F.VANITY2])
    res = run_once(paths, only, bcfg, _fast())
    assert (res["pages_ok"], res["pages_skipped"]) == (1, 0), res


# --- the history backfill ---------------------------------------------------------

def _backfill_cfg(**kw) -> CrawlConfig:
    from datetime import datetime, timedelta, timezone
    base = dict(backfill_until=datetime.now(timezone.utc) - timedelta(days=30),
                backfill_min_age_s=0, backfill_loads_per_hour=0, backfill_loads=100)
    base.update(kw)
    return _fast(**base)


def _backfill(paths, opts, bcfg, cfg):
    import time
    from fbarchive.backfill import backfill_once
    return backfill_once(paths, opts, bcfg, cfg, deadline=time.time() + 600)


def _pass_of_two(fb, paths, opts, bcfg) -> str:
    """A logged-out pass that archives only the page's newest two posts (its HTML's)."""
    opts.cookies = None
    assert run_once(paths, opts, bcfg, _fast(max_posts=2))["status"] == "ok"
    page = f"{fb.base}/{F.VANITY}"
    store = Store(paths.db)
    assert sorted(store.known_posts(page)) == ["1001", "1002"]
    store.close()
    return page


def test_backfill_reads_older_posts_from_the_feed_and_goes_on_where_it_stopped(env):
    """After the pass, the backfill reads the feed on below what the archive has and
    stores the posts from the feed's own markup — no post page opened — saving its
    place; a day's load budget ends a turn, and the next day, from a fresh browser,
    it goes on from the saved cursor until the feed ends. The page's own crawl
    state stays the daily crawl's."""
    fb, paths, opts, bcfg = env
    page = _pass_of_two(fb, paths, opts, bcfg)
    store = Store(paths.db)
    before = dict(store.page(page))
    store.close()
    n_req, n_feed = len(fb.requests), len(fb.plugin_requests)

    # the plugin page and its own feed request: 2 loads, today's whole budget
    res = _backfill(paths, opts, bcfg, _backfill_cfg(backfill_step=1, backfill_loads=2))
    assert res["status"] == "ok" and res["posts_new"] == 3 and res["loads"] == 2, res
    assert [c for c, _ in fb.plugin_requests[n_feed:]] == [None]
    assert not any("/posts/pfbid0100" in r for r in fb.requests[n_req:])
    assert _no_graphql(fb)
    store = Store(paths.db)
    assert sorted(store.known_posts(page)) == ["1001", "1002", "1003", "1004", "1005"]
    p = store.post("1004")
    assert p["text"] == fb.feed_text("1004") and p["is_page_author"] == 1
    assert json.loads(p["reactions_json"]) == {"like": 104} and p["reactions"] is None
    assert json.loads(p["link_cards_json"])[0]["url"] == "https://pelda.hu/cikk"
    assert json.loads(store.post("1003")["shared_json"])["text"] == "Megosztott eredeti"
    assert {r[0] for r in store.db.execute("SELECT source FROM post_raw WHERE post_key IN "
                                           "('1003', '1004', '1005')")} == {"plugin"}
    row = store.page(page)
    assert row["backfill_cursor"] == "AQH1" and not row["backfill_end"]
    assert row["backfill_ts"] == fb.ts("1005")
    for k in ("last_crawled_at", "last_success_at", "status", "page_viewed_at"):
        assert row[k] == before[k], k
    assert store.page_activity()[page][1] == "max_posts"      # the pass's, not the backfill's
    run = store.db.execute("SELECT * FROM runs ORDER BY id DESC").fetchone()
    assert run["mode"] == "backfill" and run["loads"] == 2 and run["status"] == "ok"
    store.close()

    # the day's budget is spent (counted since the pass began)
    res = _backfill(paths, opts, bcfg, _backfill_cfg(backfill_step=1, backfill_loads=2))
    assert res["status"] == "budget_spent", res

    # "the next day": more budget, a fresh browser — on from the saved cursor
    n_feed = len(fb.plugin_requests)
    res = _backfill(paths, opts, bcfg, _backfill_cfg(backfill_step=5, backfill_loads=10))
    assert res["status"] == "ok" and res["posts_new"] == 5 and res["left"] == 0, res
    # (a fresh browser's tab has no plugin session yet: the page's own plugin first)
    assert [c for c, _ in fb.plugin_requests[n_feed:]] == [None, "AQH1"]
    store = Store(paths.db)
    assert len(store.known_posts(page)) == 10
    p = store.post("1006")
    assert p["text"] == fb.feed_text("1006") and json.loads(p["reactions_json"]) == {"like": 106}
    media = store.db.execute("SELECT * FROM media WHERE post_key='1006'").fetchone()
    assert media["media_key"] == "51006" and media["downloaded_at"] is not None
    row = store.page(page)
    assert row["backfill_end"] == 1 and row["backfill_cursor"] is None
    store.close()
    assert not any("/posts/pfbid0100" in r or "/posts/pfbid01010" in r
                   for r in fb.requests[n_req:])
    assert _backfill(paths, opts, bcfg, _backfill_cfg())["status"] == "done"


def test_backfill_stops_at_its_date(env):
    """Two posts in a row older than the date: the page is done, nothing older stored."""
    from datetime import datetime, timezone
    fb, paths, opts, bcfg = env
    page = _pass_of_two(fb, paths, opts, bcfg)
    until = datetime.fromtimestamp(fb.ts("1006") - 60, timezone.utc)   # 1001–1006 are newer
    res = _backfill(paths, opts, bcfg, _backfill_cfg(backfill_until=until))
    assert res["status"] == "ok" and res["posts_new"] == 4 and res["left"] == 0, res
    store = Store(paths.db)
    assert sorted(store.known_posts(page)) == [str(1001 + i) for i in range(6)]
    assert not store.page(page)["backfill_end"]
    crawl = store.db.execute("SELECT * FROM crawls ORDER BY id DESC").fetchone()
    assert crawl["stop_reason"] == "until"
    store.close()


def test_backfill_a_stale_cursor_reads_the_feed_again_from_the_top(env):
    fb, paths, opts, bcfg = env
    page = _pass_of_two(fb, paths, opts, bcfg)
    store = Store(paths.db)
    store.update_page(page, backfill_cursor="AQHgone", backfill_cursor_at="2026-12-01T00:00:00")
    store.commit()
    store.close()
    n_feed = len(fb.plugin_requests)
    res = _backfill(paths, opts, bcfg, _backfill_cfg())
    assert res["status"] == "ok" and res["posts_new"] == 8, res
    # refused from the shared tab and from the page's own plugin, then from the top
    cursors = [c for c, _ in fb.plugin_requests[n_feed:]]
    assert cursors.count("AQHgone") == 1 and cursors[-1] == "AQH1"
    store = Store(paths.db)
    assert len(store.known_posts(page)) == 10 and store.page(page)["backfill_end"] == 1
    store.close()


def test_backfill_opens_the_page_of_a_post_the_feed_gives_no_id_for(env):
    fb, paths, opts, bcfg = env
    page = _pass_of_two(fb, paths, opts, bcfg)
    fb.feed_without_ids = {"1007"}
    n_req = len(fb.requests)
    res = _backfill(paths, opts, bcfg, _backfill_cfg())
    assert res["status"] == "ok" and res["posts_new"] == 8, res
    opened = [r for r in fb.requests[n_req:] if "/posts/pfbid0" in r]
    assert opened == [f"GET /{F.VANITY}/posts/pfbid01007"]
    store = Store(paths.db)
    assert {r[0] for r in store.db.execute(
        "SELECT source FROM post_raw WHERE post_key='1007'")} == {"permalink"}
    assert len(store.known_posts(page)) == 10
    store.close()


def test_backfill_a_login_wall_stops_it_and_keeps_the_page_where_it_was(env):
    fb, paths, opts, bcfg = env
    page = _pass_of_two(fb, paths, opts, bcfg)
    fb.plugin_wall = True
    res = _backfill(paths, opts, bcfg, _backfill_cfg())
    assert res["status"] == "blocked" and "login" in res["error"], res
    store = Store(paths.db)
    row = store.page(page)
    assert row["backfill_cursor"] is None and row["backfill_ts"] is None
    assert store.page_activity()[page][1] == "max_posts"
    store.close()
