"""A small read-only web UI over the archive: ``python -m fbarchive serve``.

Standard library only (``http.server`` + ``sqlite3``), so it runs in the
archiver's own image with nothing to install. It never writes the archive's
database: it reads it through a read-only attachment, and keeps its own search
index in ``<data>/ui-index.db`` (see :mod:`.index`).

Routes:

    /                    the single-page UI (static/index.html)
    /static/<file>       its JS / CSS
    /api/meta            representatives, parties, pages, totals, last run, index state
    /api/posts           filtered / searched posts (see :mod:`.queries` for the filters)
    /api/facets          per-day counts, per-party / per-rep counts for the same filters
    /api/post?key=…      one post with its versions, stats history and kept comments
    /api/pages           the per-page crawl overview
    /files/media/…       archived images (and /files/videos/… videos), nothing else of
                         the data dir — the browser profile there is a live login

The archive holds personal data (commenters' names, if kept): the server binds to
127.0.0.1 unless told otherwise, and ``--auth user:password`` (or
``FBARCHIVE_UI_AUTH``) puts it behind HTTP basic auth.
"""

from __future__ import annotations

import base64
import gzip
import hmac
import json
import logging
import mimetypes
import sqlite3
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from ..config import Paths
from ..store import Store
from . import queries
from .index import SearchIndex

logger = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
SERVED_DIRS = ("media", "videos")           # under the data dir; never browser-profile/
# inline style *attributes* are allowed (party colours); scripts only from /static
CSP = ("default-src 'self'; img-src 'self' data:; media-src 'self'; "
       "style-src 'self' 'unsafe-inline'; "
       "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
       "form-action 'self'")


class App:
    def __init__(self, paths: Paths, *, auth: str | None = None, refresh_s: float = 60):
        self.paths = paths
        self.auth = auth
        if not paths.db.exists():
            Store(paths.db).close()         # no archive yet: an empty one (schema only)
        self.index = SearchIndex(paths.root / "ui-index.db", paths.db)
        self.refresh_s = refresh_s
        self._stop = threading.Event()

    def start_indexer(self) -> threading.Thread:
        t = threading.Thread(target=self.index.run_forever, args=(self.refresh_s, self._stop),
                             name="fbarchive-ui-index", daemon=True)
        t.start()
        return t

    def stop(self) -> None:
        self._stop.set()


class Handler(BaseHTTPRequestHandler):
    server_version = "fbarchive-ui"
    app: App                                 # set on the subclass made by make_server()

    def log_message(self, fmt, *args):       # through logging, not stderr
        logger.debug("%s %s", self.address_string(), fmt % args)

    # -- plumbing --------------------------------------------------------------

    def _headers(self, status: int, ctype: str, length: int, *, extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def _send(self, status: int, body: bytes, ctype: str, *, cache: str = "no-store") -> None:
        extra = {"Cache-Control": cache}
        if len(body) > 1024 and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            body = gzip.compress(body, 5)
            extra["Content-Encoding"] = "gzip"
            extra["Vary"] = "Accept-Encoding"
        self._headers(status, ctype, len(body), extra=extra)
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str).encode()
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message}, status)

    def _authorized(self) -> bool:
        if not self.app.auth:
            return True
        header = self.headers.get("Authorization") or ""
        if header.startswith("Basic "):
            try:
                given = base64.b64decode(header[6:]).decode("utf-8")
            except ValueError:
                given = ""
            if hmac.compare_digest(given.encode(), self.app.auth.encode()):
                return True
        body = b"authentication required"
        self._headers(401, "text/plain", len(body),
                      extra={"WWW-Authenticate": 'Basic realm="fbarchive", charset="UTF-8"'})
        self.wfile.write(body)
        return False

    def _file(self, path: Path, *, cache: str) -> None:
        if not path.is_file():
            self._error(404, "not found")
            return
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        body = path.read_bytes()
        if ctype.startswith(("image/", "video/")):
            self._headers(200, ctype, len(body), extra={"Cache-Control": cache})
            if self.command != "HEAD":
                self.wfile.write(body)
        else:
            self._send(200, body, ctype, cache=cache)

    # -- routes ----------------------------------------------------------------

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self._authorized():
            return
        url = urlparse(self.path)
        route = url.path
        params = parse_qs(url.query)
        try:
            if route in ("/", "/index.html"):
                self._file(STATIC / "index.html", cache="no-cache")
            elif route.startswith("/static/"):
                name = unquote(route[len("/static/"):])
                target = (STATIC / name).resolve()
                if STATIC.resolve() not in target.parents:
                    return self._error(404, "not found")
                self._file(target, cache="no-cache")
            elif route.startswith("/files/"):
                self._serve_data_file(unquote(route[len("/files/"):]))
            elif route.startswith("/api/"):
                self._api(route[len("/api/"):], params)
            else:
                self._error(404, "not found")
        except queries.BadRequest as e:
            self._error(400, str(e))
        except sqlite3.OperationalError as e:
            logger.warning("query failed: %s", e)
            self._error(503, f"database busy or query failed: {e}")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _serve_data_file(self, rel: str) -> None:
        root = self.app.paths.root.resolve()
        target = (root / rel).resolve()
        allowed = any((root / d) in target.parents for d in SERVED_DIRS)
        if not allowed:
            return self._error(404, "not found")
        # content-addressed (media/ab/<sha256>.jpg): never changes
        self._file(target, cache="private, max-age=31536000, immutable")

    def _api(self, name: str, params: dict) -> None:
        conn = self.app.index.connect()
        try:
            if name == "meta":
                return self._json(queries.meta(conn, dict(self.app.index.status)))
            if name == "posts":
                f = queries.Filters.from_params(params)
                try:
                    offset = max(0, int(queries._one(params, "offset", "0")))
                    limit = min(100, max(1, int(queries._one(params, "limit", "30"))))
                except ValueError:
                    raise queries.BadRequest("offset/limit must be integers") from None
                return self._json(queries.posts(conn, f, offset=offset, limit=limit))
            if name == "facets":
                return self._json(queries.facets(conn, queries.Filters.from_params(params)))
            if name == "post":
                key = queries._one(params, "key")
                post = queries.post_detail(conn, key) if key else None
                return self._json(post) if post else self._error(404, "no such post")
            if name == "pages":
                return self._json(queries.pages(conn))
            self._error(404, "no such endpoint")
        finally:
            conn.close()


def make_server(app: App, host: str, port: int) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": app})
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    return httpd


def serve(paths: Paths, host: str = "127.0.0.1", port: int = 8090, *, auth: str | None = None,
          refresh_s: float = 60) -> None:
    app = App(paths, auth=auth, refresh_s=refresh_s)
    app.start_indexer()
    httpd = make_server(app, host, port)
    shown = "localhost" if host in ("127.0.0.1", "0.0.0.0", "") else host
    logger.info("fbarchive UI on http://%s:%d/ (archive %s)%s", shown, httpd.server_address[1],
                paths.db, "" if auth else "; no password set (--auth)")
    if host not in ("127.0.0.1", "localhost", "::1") and not auth:
        logger.warning("listening on %s without --auth: fine behind a loopback-only port "
                       "mapping or an authenticating proxy, otherwise anyone who can reach it "
                       "can read the archive", host)
    try:
        httpd.serve_forever()
    finally:
        app.stop()
        httpd.server_close()
