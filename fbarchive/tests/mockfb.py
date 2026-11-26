"""A tiny stand-in for facebook.com, for driving the real browser pipeline in tests.

Serves a page whose HTML embeds the profile header and the first timeline
stories as ``<script type="application/json">``, whose JavaScript fetches more
stories from ``POST /api/graphql/`` (ndjson, streamed edges + a deferred patch)
when scrolled to the bottom — the way the real timeline does — plus permalink
pages with comments, images, a "content isn't available" page and a login
redirect."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from . import fbfake as F

JPEG = (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        + b"\x00" * 64 + b"\xff\xd9")

SCROLL_JS = """
let cursor = 0, loading = false, done = false;
async function more() {
  if (loading || done) return;
  if (window.innerHeight + window.scrollY < document.body.scrollHeight - 1500) return;
  loading = true;
  try {
    const r = await fetch('/api/graphql/', {method: 'POST',
      headers: {'Content-Type': 'application/x-www-form-urlencoded'},
      body: 'fb_api_req_friendly_name=ProfileCometTimelineFeedRefetchQuery&cursor=' + cursor});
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
"""


class MockFacebook:
    def __init__(self, n_posts: int = 10, initial: int = 2, page_size: int = 3):
        self.initial = initial
        self.page_size = page_size
        self.requests: list[str] = []
        self.deleted: set[str] = set()
        self.edits: dict[str, str] = {}
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.base = f"http://127.0.0.1:{self._server.server_address[1]}"
        self.now = int(time.time())
        self.post_ids = [str(1001 + i) for i in range(n_posts)]

    # --- content ------------------------------------------------------------

    def add_post_on_top(self, post_id: str) -> None:
        self.post_ids.insert(0, post_id)

    def ts(self, post_id: str) -> int:
        """Newest first, ten hours apart."""
        return self.now - (int(post_id) - 1000) * 36000

    def story(self, post_id: str) -> dict:
        b = self.base
        text = self.edits.get(post_id, f"Poszt {post_id} szövege #parlament")
        kw: dict = {}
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
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                mock.requests.append("GET " + self.path)
                path = self.path.split("?")[0].rstrip("/")
                if path == f"/{F.VANITY}":
                    first = [mock.story(p) for p in mock.post_ids[:mock.initial]
                             if p not in mock.deleted]
                    html = F.html_page([F.header_payload(mock.base), F.timeline_html_payload(first)],
                                       script=SCROLL_JS)
                    return self._send(200, html)
                if path.startswith(f"/{F.VANITY}/posts/pfbid0"):
                    pid = path.rsplit("pfbid0", 1)[1]
                    if pid in mock.deleted or pid not in mock.post_ids:
                        return self._send(200, "<html><body><h2>This content isn't available "
                                               "right now</h2></body></html>")
                    html = F.html_page(F.permalink_html_payloads(mock.story(pid),
                                                                 mock.permalink_comments(pid)))
                    return self._send(200, html)
                if path.startswith("/img/"):
                    return self._send(200, JPEG + path.encode(), "image/jpeg")
                if path == "/blocked":
                    return self._send(302, "", headers={"Location": "/login/?next=%2Fblocked"})
                if path == "/login":
                    return self._send(200, "<html><body><form><input name='email'></form></body></html>")
                return self._send(404, "<html><body>This page isn't available</body></html>")

            def do_POST(self):
                mock.requests.append("POST " + self.path)
                length = int(self.headers.get("Content-Length") or 0)
                form = parse_qs(self.rfile.read(length).decode())
                if self.path.startswith("/api/graphql"):
                    cursor = int((form.get("cursor") or ["0"])[0])
                    ids = [p for p in mock.post_ids if p not in mock.deleted][mock.initial:]
                    chunk = ids[cursor * mock.page_size:(cursor + 1) * mock.page_size]
                    has_next = (cursor + 1) * mock.page_size < len(ids)
                    if not chunk:
                        body = json.dumps({"data": {"node": {"__typename": "User", "id": F.PAGE_ID,
                                                             "timeline_list_feed_units": {
                                                                 "edges": [],
                                                                 "page_info": {"has_next_page": False}}}}})
                        return self._send(200, body)
                    stories = [mock.story(p) for p in chunk]
                    deferred = []
                    if len(stories) > 1:
                        # second edge's feedback arrives as a separate @defer patch
                        stories[1]["comet_sections"].pop("feedback", None)
                        deferred.append((1, F.deferred_feedback(mock.base, chunk[1], 42, 2, 5)))
                    return self._send(200, F.timeline_graphql_body(stories, deferred=deferred,
                                                                   has_next=has_next))
                return self._send(404, "")

        return H

    def __enter__(self) -> "MockFacebook":
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()
