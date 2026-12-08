"""A tiny stand-in for facebook.com, for driving the real browser pipeline in tests.

Serves a page whose HTML embeds the profile header and the first timeline
stories as ``<script type="application/json">``, whose JavaScript fetches more
stories from ``POST /api/graphql/`` (ndjson, streamed edges + a deferred patch)
when scrolled to the bottom — the way the real timeline does — plus permalink
pages with comments, images, a "content isn't available" page and a login
redirect; and the Page Plugin a logged-out crawl reads: ``/plugins/page.php``,
whose script fetches the feed from ``/platform/plugin/tab/renderer/``, five posts
at a time, paged by cursor."""

from __future__ import annotations

import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import fbfake as F

JPEG = (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        + b"\x00" * 64 + b"\xff\xd9")

# The timeline's own JavaScript: fetches more stories when scrolled to the
# bottom, as a Relay request carrying the session fields the real site sends
# (fb_dtsg, lsd, __req…), and the module registry the site exposes as
# ``window.require`` — enough for the archiver's in-page queries (relay.py).
SESSION = {"fb_dtsg": "DTSG-TOKEN", "lsd": "LSD-TOKEN"}
TIMELINE_DOC_ID = "7001"
DIALOG_DOC_ID = "8001"
PROVIDED = "__relay_internal__pv__TestProviderrelayprovider"

SCROLL_JS = """
let cursor = 0, loading = false, done = false, req = 0;
window.require = (name) => name === 'CometSinglePostDialogContentQuery$Parameters'
  ? {params: {id: '%(dialog)s', name: 'CometSinglePostDialogContentQuery',
              providedVariables: {%(pv)s: {get: () => true}}}}
  : undefined;
async function more() {
  if (loading || done) return;
  if (window.innerHeight + window.scrollY < document.body.scrollHeight - 1500) return;
  loading = true;
  try {
    const page = location.pathname.split('/').join('');
    const variables = {afterTime: null, beforeTime: null, count: 3,
                       cursor: cursor ? String(cursor) : null, id: page, %(pv)s: true};
    const r = await fetch('/api/graphql/', {method: 'POST',
      headers: {'Content-Type': 'application/x-www-form-urlencoded', 'x-fb-lsd': '%(lsd)s',
                'x-fb-friendly-name': 'ProfileCometTimelineFeedRefetchQuery'},
      body: 'av=100001&__user=100001&__a=1&__req=' + (++req).toString(36) +
            '&fb_dtsg=%(dtsg)s&lsd=%(lsd)s&fb_api_caller_class=RelayModern' +
            '&fb_api_req_friendly_name=ProfileCometTimelineFeedRefetchQuery&doc_id=%(doc)s' +
            '&server_timestamps=true&variables=' + encodeURIComponent(JSON.stringify(variables)) +
            '&cursor=' + cursor + '&page=' + page});
    const t = await r.text();
    cursor++;
    if (t.indexOf('"has_next_page": false') >= 0) done = true;
    const d = document.createElement('div');
    d.style.height = '3000px';
    d.textContent = 'page ' + cursor;
    document.body.appendChild(d);
  } finally { loading = false; }
}
window.addEventListener('scroll', more, {passive: true});
""" % {"dialog": DIALOG_DOC_ID, "doc": TIMELINE_DOC_ID, "pv": PROVIDED,
       "dtsg": SESSION["fb_dtsg"], "lsd": SESSION["lsd"]}


# A GraphQL request whose response starts but never ends (facebook.com keeps
# some streaming open; reading such a body blocks until the connection closes).
PLUGIN_LSD = "LSD-PLUGIN"
PLUGIN_PAGE_SIZE = 5

# The Page Plugin's own script: asks for the timeline tab, as the real one does
PLUGIN_JS = """
const config = {app_id: '776730922422337', href: %s, width: 500, height: 1500, tabs: 'timeline'};
fetch('/platform/plugin/tab/renderer/?key=timeline&config_json=' +
      encodeURIComponent(JSON.stringify(config)), {headers: {'x-fb-lsd': '%s'}})
  .then(r => r.text()).then(t => { document.getElementById('feed').textContent = t.length; });
"""

# The plugin page of an IP Facebook walls off (seen from datacenter IPs on
# 2026-12-03): the plugin asks for its feed, then sends the visitor to the login
# page as soon as the answer starts — the answer's body goes with the page
PLUGIN_WALL_JS = """
const config = {app_id: '776730922422337', href: %s, width: 500, height: 1500, tabs: 'timeline'};
fetch('/platform/plugin/tab/renderer/?key=timeline&config_json=' +
      encodeURIComponent(JSON.stringify(config)), {headers: {'x-fb-lsd': '%s'}})
  .then(r => { location.href = '/login/?next=%%2Fplugins'; });
"""

# … or the feed's answer comes whole, with an empty timeline, and the plugin page
# goes to the login page a moment later (2026-12-04, from a walled home IP)
PLUGIN_LATE_WALL_JS = """
const config = {app_id: '776730922422337', href: %s, width: 500, height: 1500, tabs: 'timeline'};
fetch('/platform/plugin/tab/renderer/?key=timeline&config_json=' +
      encodeURIComponent(JSON.stringify(config)), {headers: {'x-fb-lsd': '%s'}})
  .then(r => r.text())
  .then(() => setTimeout(() => { location.href = '/login/?next=%%2Fplugins'; }, 1000));
"""

# What every facebook.com page does: load the site's (long-cached) scripts, and
# send GraphQL requests of its own as soon as it runs
STATIC_SCRIPT = '<script src="/static/app.js"></script>'
GRAPHQL_ON_LOAD_JS = ("<script>fetch('/api/graphql/', {method: 'POST', headers: "
                      "{'Content-Type': 'application/x-www-form-urlencoded'}, "
                      "body: 'fb_api_req_friendly_name=CometOnLoadQuery'}).catch(() => {});</script>")

HANGING_JS = """
fetch('/api/graphql/', {method: 'POST',
  headers: {'Content-Type': 'application/x-www-form-urlencoded'},
  body: 'fb_api_req_friendly_name=CometLiveSubscription&hang=1'}).catch(() => {});
"""


class MockFacebook:
    def __init__(self, n_posts: int = 10, initial: int = 2, page_size: int = 3):
        # post pages open a never-ending GraphQL stream: True, or a set of vanities
        self.hang_permalinks: bool | set = False
        self.hangs = 0                      # how many such streams were opened
        # a dead session: pages render logged out (login form, no redirect) and
        # facebook.com expires the c_user cookie
        self.logged_out = False
        self._stop = threading.Event()
        self.initial = initial
        self.page_size = page_size
        self.requests: list[str] = []
        # Relay queries received: (friendly name, variables, form, headers)
        self.queries: list[tuple[str, dict, dict, dict]] = []
        self.dialog_broken = False          # answer the dialog query "document not found"
        self.dialog_missing: set[str] = set()   # post ids the dialog query answers with no node
        self.deleted: set[str] = set()
        self.edits: dict[str, str] = {}
        # logged out: the Page Plugin's feed requests (cursor, headers), the pages that
        # have no plugin (personal profiles), and a login wall for every page and post
        # page — or for the pages' own views only, or for the plugin page too
        self.plugin_requests: list[tuple[str | None, dict]] = []
        self.no_plugin: set[str] = set()
        self.login_wall = False
        self.page_wall = False
        self.plugin_wall = False
        self.plugin_js_wall = False         # the plugin page's script goes to /login (PLUGIN_WALL_JS)
        # every plugin feed answers with an empty timeline, and the plugin page's script
        # then goes to /login (PLUGIN_LATE_WALL_JS); the pages whose feed answers with an
        # empty timeline, without a wall
        self.plugin_late_wall = False
        self.empty_feed: set[str] = set()
        # the login wall for one IP only, as Facebook's is: every request from these
        # client addresses (an exit's tunnel connecting from 127.0.0.2, say), and the
        # client address of every GET
        self.walled_clients: set[str] = set()
        self.clients: list[str] = []
        # every HTML page loads /static/app.js (cacheable for a year) / sends a GraphQL
        # request when it loads, as facebook.com's pages do
        self.static_js = False
        self.graphql_on_load = False
        # the newer plugin page (posts embedded as JSON, no renderer request of its
        # own), and pages that show logged-out visitors "content isn't available"
        self.embedded_plugin: set[str] = set()
        self.hidden_pages: set[str] = set()
        # pages whose feed request is refused unless it comes from their own plugin page
        # (the Referer names another page): what a shared plugin tab would meet if
        # Facebook ever checked that
        self.refuse_foreign: set[str] = set()
        self.ts_override: dict[str, int] = {}
        # posts whose like button the feed's answer does not tie to an id
        self.feed_without_ids: set[str] = set()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.base = f"http://127.0.0.1:{self._server.server_address[1]}"
        self.now = int(time.time())
        self.post_ids = [str(1001 + i) for i in range(n_posts)]
        # the second representative's timeline: two own posts around the
        # collaborative post 1005, which is also on the first one's timeline
        self.post_ids2 = ["2001", "1005", "2002"]

    COLLAB = "1005"

    def page(self, vanity: str) -> dict:
        if vanity == F.VANITY2:
            return {"id": F.PAGE_ID2, "name": F.PAGE_NAME2, "vanity": F.VANITY2,
                    "delegate": "998877", "posts": self.post_ids2}
        return {"id": F.PAGE_ID, "name": F.PAGE_NAME, "vanity": F.VANITY,
                "delegate": F.DELEGATE_ID, "posts": self.post_ids}

    # --- content ------------------------------------------------------------

    def add_post_on_top(self, post_id: str, ts: int | None = None) -> None:
        self.post_ids.insert(0, post_id)
        if ts is not None:
            self.ts_override[post_id] = ts

    def ts(self, post_id: str) -> int:
        """Newest first, ten hours apart."""
        if post_id in self.ts_override:
            return self.ts_override[post_id]
        return self.now - (int(post_id) % 1000) * 36000

    def feed_text(self, post_id: str) -> str:
        """A post's text as the plugin feed shows it (the post page's own, see fbfake)."""
        return f"Poszt {post_id} szövege a feedben\nmásodik sor"

    def page_by_id(self, page_id: str) -> dict:
        return self.page(F.VANITY2 if page_id == F.PAGE_ID2 else F.VANITY)

    def story(self, post_id: str, vanity: str = F.VANITY, *, comments: list | None = None) -> dict:
        b = self.base
        pg = self.page(vanity)
        text = self.edits.get(post_id, f"Poszt {post_id} szövege #parlament")
        kw: dict = {"owner": pg["id"], "vanity": pg["vanity"]}
        if post_id.startswith("2"):
            kw["actors"] = [F.actor(b, F.PAGE_ID2, F.PAGE_NAME2, F.VANITY2)]
        if post_id == self.COLLAB:
            text = "Közös poszt a két képviselőtől"
            kw["actors"] = [F.actor(b, F.PAGE_ID2, F.PAGE_NAME2, F.VANITY2), F.actor(b)]
        if post_id == "1001":
            text = "Ma benyújtottuk a módosítót. Részletek a kommentben 👇 #költségvetés"
            kw["photos"] = [F.photo(b, "5001")]
            kw["comments"] = [
                F.comment(b, post_id, "7001", "Valaki: ez mikor lesz szavazva?",
                          F.actor(b, "100000000000555", "Kovács Béla", "kb"), self.ts(post_id) + 60),
            ]
        elif post_id == "1002":
            kw["photos"] = [F.photo(b, "5002"), F.photo(b, "5003"), F.photo(b, "5004")]
        elif post_id == "1003":
            kw["shared"] = F.shared_story(b, "9003", "Megosztott eredeti", self.ts(post_id) - 9999)
        elif post_id == "1004":
            kw["link"] = {"url": "https://example.hu/cikk/1004", "title": "Cikk", "source": "example.hu"}
        elif post_id == "1000":
            text = "Friss poszt"
        if comments is not None:
            kw["comments"] = comments
        return F.story(b, post_id, text, self.ts(post_id), **kw)

    def permalink_comments(self, post_id: str) -> list[dict]:
        b = self.base
        ts = self.ts(post_id)
        other = lambda n: F.actor(b, f"10000000000{n:04d}", f"Kommentelő {n}", f"k{n}")
        out = []
        if post_id == "1001":
            q = F.comment(b, post_id, "7001", "Valaki: ez mikor lesz szavazva?", other(555), ts + 60,
                          replies=[F.comment(b, post_id, "7002", "Jövő kedden.", F.actor(b), ts + 120,
                                             op=True, depth=1)])
            out.append(q)
            out.append(F.comment(b, post_id, "7003", "A teljes szöveg: https://example.hu/modosito.pdf",
                                 F.actor(b), ts + 30, op=True))
        if post_id == self.COLLAB:
            # the co-author (not the page being crawled first) adds the link
            out.append(F.comment(b, post_id, "7501", "Az előterjesztés: https://example.hu/kozos.pdf",
                                 F.actor(b, F.PAGE_ID2, F.PAGE_NAME2, F.VANITY2), ts + 40))
        out += [F.comment(b, post_id, f"{post_id}8{i}", f"Hozzászólás {i}", other(i), ts + 200 + i)
                for i in range(5)]
        return out

    # --- server ---------------------------------------------------------------

    def _handler(self):
        mock = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code: int, body: bytes | str, ctype: str = "text/html; charset=utf-8",
                      headers: dict | None = None):
                if isinstance(body, str):
                    body = body.encode("utf-8")
                if code == 200 and ctype.startswith("text/html") and b"</body>" in body:
                    extra = ((STATIC_SCRIPT if mock.static_js else "")
                             + (GRAPHQL_ON_LOAD_JS if mock.graphql_on_load else ""))
                    body = body.replace(b"</body>", extra.encode() + b"</body>", 1)
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _plugin_page(self):
                q = parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                href = (q.get("href") or [""])[0]
                vanity = href.rstrip("/").rsplit("/", 1)[-1]
                pg = mock.page(vanity)
                if vanity in mock.embedded_plugin:
                    # the newer plugin: five posts as JSON, no links, no request of its own
                    posts = [{"message": f"Poszt {p}", "createdTime": mock.ts(p), "attachmentType": "none",
                              "reactionCount": 120, "commentCount": 15, "shareCount": 7}
                             for p in pg["posts"][:PLUGIN_PAGE_SIZE]]
                    props = json.dumps({"pageName": pg["name"], "pageURL": href,
                                        "timelinePosts": posts}, ensure_ascii=False)
                    html = (f"<!DOCTYPE html><html><body><div id='feed'></div><script>"
                            f'requireLazy(["PagePlugin"], f => f({props}));'
                            f'["LSD",[],{{"token":"{PLUGIN_LSD}"}}]</script></body></html>')
                    return self._send(200, html)
                script = ("" if vanity in mock.no_plugin else
                          (PLUGIN_WALL_JS if mock.plugin_js_wall else
                           PLUGIN_LATE_WALL_JS if mock.plugin_late_wall else PLUGIN_JS)
                          % (json.dumps(href), PLUGIN_LSD))
                html = (f"<!DOCTYPE html><html><body><div>{pg['name']} · Oldal követése · "
                        f"12 E követő</div><div id='feed'></div><script>{script}</script>"
                        f"</body></html>")
                return self._send(200, html)

            def _plugin_feed(self):
                q = parse_qs(self.path.split("?", 1)[1])
                config = json.loads(q["config_json"][0])
                vanity = config["href"].rstrip("/").rsplit("/", 1)[-1]
                cursor = (q.get("cursor") or [None])[0]
                mock.plugin_requests.append((cursor, dict(self.headers.items())))
                if mock.plugin_wall or self.client_address[0] in mock.walled_clients:
                    return self._send(302, "", headers={"Location": "/login/?next=%2Fplugins"})
                referer = urlparse(self.headers.get("Referer") or "")
                from_href = (parse_qs(referer.query).get("href") or [""])[0]
                if (vanity in mock.refuse_foreign
                        and from_href.rstrip("/").rsplit("/", 1)[-1] != vanity):
                    return self._send(200, "for (;;);" + json.dumps({
                        "__ar": 1, "error": 1357004, "errorSummary": "Sajnáljuk, hiba történt"}),
                        "application/x-javascript; charset=utf-8")
                if not config.get("app_id") or not config.get("tabs"):
                    return self._send(500, "<!DOCTYPE html><html><head><title>Error</title></head></html>")
                if vanity in mock.no_plugin:
                    return self._send(200, "for (;;);" + json.dumps({
                        "__ar": 1, "error": 1357031, "errorSummary": "A tartalom nem érhető el"}),
                        "application/x-javascript; charset=utf-8")
                if mock.plugin_late_wall or vanity in mock.empty_feed:
                    return self._send(200, F.plugin_renderer_body([], no_more=True),
                                      "application/x-javascript; charset=utf-8")
                pg = mock.page(vanity)
                try:
                    n = int(cursor[3:]) if cursor else 0      # "AQH<n>"
                except ValueError:                            # a cursor it never gave
                    return self._send(200, "for (;;);" + json.dumps({
                        "__ar": 1, "error": 1357004, "errorSummary": "Sajnáljuk, hiba történt"}),
                        "application/x-javascript; charset=utf-8")
                ids = [p for p in pg["posts"] if p not in mock.deleted]
                chunk = ids[n * PLUGIN_PAGE_SIZE:(n + 1) * PLUGIN_PAGE_SIZE]
                page_href = f"{mock.base}/{pg['vanity']}"
                items, likes = [], []
                for pid in chunk:
                    # a photo-less post links its permalink; the shared post 1003 also
                    # carries the original's link and time inside it; the even ones
                    # have a photo, 1004 a link preview; each its like button's id
                    shared = ((f"{mock.base}/masikoldal/posts/pfbid09003", mock.ts(pid) - 9999)
                              if pid == "1003" else None)
                    dom = f"u_1_{pid}_lk"
                    if pid not in mock.feed_without_ids:
                        likes.append((dom, pg["id"], pid))
                    items.append(F.plugin_feed_item(
                        f"/{pg['vanity']}/posts/pfbid0{pid}?ref=embed_page", mock.ts(pid),
                        name=pg["name"], page_href=page_href, shared=shared, like_dom=dom,
                        text=mock.feed_text(pid),
                        photo=f"5{pid}" if int(pid) % 2 == 0 and pid != "1004" else None,
                        photo_src=f"{mock.base}/img/feed-{pid}.jpg",
                        card=("https://pelda.hu/cikk", "Egy cikk") if pid == "1004" else None,
                        likes=100 + int(pid) % 100, comments=int(pid) % 3, shares=None))
                more = (n + 1) * PLUGIN_PAGE_SIZE < len(ids)
                body = F.plugin_renderer_body(
                    items, cursor=f"AQH{n + 1}" if more else None, no_more=not more,
                    module="PluginTabLoadMore" if n == 0 else "PluginTabLoadMore@70d78c439bf3",
                    likes=likes, hashed=n > 0)
                if mock.plugin_js_wall:
                    # the headers now, the body only after the plugin page has gone to /login
                    data = body.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-javascript; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    try:
                        self.wfile.write(data[:20])
                        self.wfile.flush()
                        mock._stop.wait(1.5)
                        self.wfile.write(data[20:])
                    except OSError:
                        pass
                    return
                return self._send(200, body, "application/x-javascript; charset=utf-8")

            def do_GET(self):
                mock.requests.append("GET " + self.path)
                mock.clients.append(self.client_address[0])
                walled = self.client_address[0] in mock.walled_clients
                path = self.path.split("?")[0].rstrip("/")
                if path == "/plugins/page.php":
                    if mock.plugin_wall or walled:
                        return self._send(302, "", headers={"Location": "/login/?next=%2Fplugins"})
                    return self._plugin_page()
                if path == "/platform/plugin/tab/renderer":
                    return self._plugin_feed()
                page_view = path in (f"/{F.VANITY}", f"/{F.VANITY2}")
                if ((mock.login_wall or mock.page_wall or walled) and page_view
                        or (mock.login_wall or walled) and "/posts/" in path):
                    return self._send(302, "", headers={"Location": f"/login/?next={path}"})
                if path[1:] in mock.hidden_pages:
                    return self._send(200, "<html><body><h2>Ez a tartalom jelenleg nem érhető el</h2>"
                                           "</body></html>")
                if path in (f"/{F.VANITY}", f"/{F.VANITY2}"):
                    pg = mock.page(path[1:])
                    first = [mock.story(p, pg["vanity"]) for p in pg["posts"][:mock.initial]
                             if p not in mock.deleted]
                    header = F.header_payload(mock.base, page_id=pg["id"], name=pg["name"],
                                              vanity=pg["vanity"], delegate=pg["delegate"])
                    if mock.logged_out:
                        html = F.html_page([header, F.timeline_html_payload(first, pg["id"])],
                                           body="<form><input name='email'><input name='pass' "
                                                "type='password'></form>", script=SCROLL_JS)
                        return self._send(200, html, headers={
                            "Set-Cookie": "c_user=deleted; Domain=127.0.0.1; Path=/; "
                                          "Expires=Thu, 01 Jan 1970 00:00:01 GMT"})
                    html = F.html_page([header, F.timeline_html_payload(first, pg["id"])],
                                       script=SCROLL_JS)
                    return self._send(200, html)
                if "/posts/pfbid0" in path:
                    vanity, pid = path[1:].split("/posts/pfbid0", 1)
                    pg = mock.page(vanity)
                    if pid in mock.deleted or pid not in pg["posts"]:
                        return self._send(200, "<html><body><h2>This content isn't available "
                                               "right now</h2></body></html>")
                    html = F.html_page(F.permalink_html_payloads(mock.story(pid, vanity),
                                                                 mock.permalink_comments(pid)),
                                       script=HANGING_JS if mock.hang_permalinks is True
                                       or vanity in (mock.hang_permalinks or ()) else "")
                    return self._send(200, html)
                if path == "/static/app.js":
                    return self._send(200, "window.appLoaded = true;", "application/javascript",
                                      headers={"Cache-Control": "public, max-age=31536000, immutable"})
                if path.startswith("/img/"):
                    return self._send(200, JPEG + path.encode(), "image/jpeg")
                if path == "/blocked":
                    return self._send(302, "", headers={"Location": "/login/?next=%2Fblocked"})
                if path == "/login":
                    return self._send(200, "<html><body><form><input name='email'></form></body></html>")
                return self._send(404, "<html><body>This page isn't available</body></html>")

            def _timeline(self, form: dict, variables: dict):
                pg = mock.page(variables.get("id") or (form.get("page") or [F.VANITY])[0])
                ids = [p for p in pg["posts"] if p not in mock.deleted]
                if variables.get("beforeTime"):
                    # a jump: the posts before that time, paged by our own cursor
                    ids = [p for p in ids if mock.ts(p) < int(variables["beforeTime"])]
                    cursor = int(variables.get("cursor") or 0)
                else:
                    ids = ids[mock.initial:]
                    cursor = int((form.get("cursor") or ["0"])[0])
                chunk = ids[cursor * mock.page_size:(cursor + 1) * mock.page_size]
                has_next = (cursor + 1) * mock.page_size < len(ids)
                if not chunk:
                    body = json.dumps({"data": {"node": {"__typename": "User", "id": pg["id"],
                                                         "timeline_list_feed_units": {
                                                             "edges": [],
                                                             "page_info": {"has_next_page": False}}}}})
                    return self._send(200, body)
                stories = [mock.story(p, pg["vanity"]) for p in chunk]
                deferred = []
                if len(stories) > 1:
                    # second edge's feedback arrives as a separate @defer patch
                    stories[1]["comet_sections"].pop("feedback", None)
                    deferred.append((1, F.deferred_feedback(mock.base, chunk[1], 42, 2, 5)))
                return self._send(200, F.timeline_graphql_body(
                    stories, deferred=deferred, has_next=has_next, page_id=pg["id"],
                    end_cursor=str(cursor + 1)))

            def _dialog(self, one: dict, variables: dict):
                if mock.dialog_broken or one.get("doc_id") != DIALOG_DOC_ID:
                    return self._send(200, json.dumps({"errors": [{
                        "message": f"GraphQL document with ID {one.get('doc_id')} was not found",
                        "severity": "CRITICAL"}]}))
                decoded = base64.b64decode(variables.get("storyID") or "").decode()  # S:_I<owner>:<post>:<post>
                owner, pid = decoded[4:].split(":")[:2]
                pg = mock.page_by_id(owner)
                if pid in mock.deleted or pid in mock.dialog_missing or pid not in pg["posts"]:
                    return self._send(200, json.dumps({"data": {"node": None},
                                                       "extensions": {"is_final": True}}))
                node = mock.story(pid, pg["vanity"], comments=mock.permalink_comments(pid))
                return self._send(200, json.dumps({"data": {"node": node},
                                                   "extensions": {"is_final": True}},
                                                  ensure_ascii=False))

            def do_POST(self):
                mock.requests.append("POST " + self.path)
                length = int(self.headers.get("Content-Length") or 0)
                form = parse_qs(self.rfile.read(length).decode())
                if self.path.startswith("/api/graphql") and form.get("hang"):
                    # HTTP/1.0, no Content-Length: the body ends only when the connection does
                    mock.hangs += 1
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(b'{"data": {"live": true}}\r\n')
                    self.wfile.flush()
                    mock._stop.wait(300)
                    return
                if self.path.startswith("/api/graphql"):
                    one = {k: v[0] for k, v in form.items()}
                    name = one.get("fb_api_req_friendly_name", "")
                    try:
                        variables = json.loads(one.get("variables") or "{}")
                    except ValueError:
                        variables = {}
                    if one.get("doc_id"):
                        mock.queries.append((name, variables, one, dict(self.headers.items())))
                    if name == "CometSinglePostDialogContentQuery":
                        return self._dialog(one, variables)
                    return self._timeline(form, variables)
                return self._send(404, "")

        return H

    def __enter__(self) -> "MockFacebook":
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._server.shutdown()
        self._server.server_close()
