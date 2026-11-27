"""Facebook's own GraphQL queries, sent from inside the page: two opt-in shortcuts.

Everywhere else the archiver only *listens* to what facebook.com's JavaScript
fetches (see :mod:`fbarchive.browser`). Two options send a query themselves,
because browsing for the same data costs many times as long:

* ``--comments dialog`` reads a post's comments with one
  ``CometSinglePostDialogContentQuery`` — what the site asks for when a post is
  opened in its dialog — instead of opening the post's own page (~1 s instead
  of ~20 s per post);
* ``--before`` starts the timeline at a date and pages it with the timeline's
  own ``ProfileCometTimelineFeedRefetchQuery`` (``beforeTime`` + cursor) instead
  of scrolling down from the newest post. Measured against scrolled copies, the
  posts come back identical.

They are sent the least conspicuous way available: by ``fetch()`` from inside
the facebook.com tab (the browser's own TLS, cookies and headers), with the
session fields (``fb_dtsg``, ``lsd``, ``__dyn``, ``__rev``…) copied from the last
GraphQL request the page itself made. A query's ``doc_id`` and Relay "provided
variables" come from the page's own request for that query, or from the site's
module registry (``require("<Query>$Parameters")``), so they follow Facebook's
rotations by themselves. Only the handful of variables in
:data:`DIALOG_VARIABLES` is written here. When Facebook rejects the shape (a
doc_id gone, a variable newly required), :class:`RelayUnavailable` tells the
caller to fall back to browsing.
"""

from __future__ import annotations

import json
import logging
import re
from urllib.parse import parse_qs, urlencode

from . import extract as X
from .browser import BLOCK_PATTERNS, LoginRequired, TemporarilyBlocked

logger = logging.getLogger(__name__)

DIALOG_QUERY = "CometSinglePostDialogContentQuery"
TIMELINE_QUERY = "ProfileCometTimelineFeedRefetchQuery"

# What the site sends for a post dialog opened from a timeline, apart from the
# story id and the provided variables (the same set other open-source clients of
# this query send; checked against facebook.com on 2026-11-27).
DIALOG_VARIABLES = {
    "feedbackSource": 2,
    "feedLocation": "POST_PERMALINK_DIALOG",
    "focusCommentID": None,
    "privacySelectorRenderLocation": "COMET_STREAM",
    "referringStoryRenderLocation": "timeline",
    "renderLocation": "permalink",
    "scale": 1,
    "shouldChangeNodeFieldName": True,
    "useDefaultActor": False,
}

# the query's shape no longer matches what the server expects
SHAPE_ERRORS = re.compile(r"(document with id|was not found|missing_required_variable|"
                          r"persisted query|unknown variable|invalid doc_?id)", re.I)
LOGIN_ERRORS = re.compile(r"(logged out|not logged in|please log in|login required|"
                          r"jelentkezz be)", re.I)
SESSION_HEADERS = ("x-fb-lsd", "x-asbd-id")

PARAMS_JS = r"""(name) => {
  try {
    if (typeof window.require !== 'function') return {error: 'no module registry on the page'};
    const P = window.require(name + '$Parameters');
    if (!P || !P.params || !P.params.id) return {error: name + '$Parameters is not loaded'};
    const provided = {};
    for (const [k, v] of Object.entries(P.params.providedVariables || {}))
      provided[k] = (v && typeof v.get === 'function') ? v.get() : v;
    return {doc_id: String(P.params.id), provided};
  } catch (e) { return {error: String((e && e.message) || e)} }
}"""

FETCH_JS = r"""async ({body, headers, timeoutMs}) => {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const r = await fetch('/api/graphql/', {method: 'POST', credentials: 'include',
        signal: ctrl.signal, body,
        headers: Object.assign({'content-type': 'application/x-www-form-urlencoded'}, headers)});
    return {status: r.status, text: await r.text()};
  } catch (e) {
    return {status: 0, error: String((e && e.message) || e)};
  } finally { clearTimeout(timer); }
}"""


class RelayUnavailable(RuntimeError):
    """The query cannot be sent or was not accepted (no session fields on the page
    yet, the module is not loaded, the doc_id rotated, a variable became required,
    a network error). The caller falls back to browsing."""


def _form(req) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(req.post_data or "", keep_blank_values=True).items()}


def _b36(n: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while True:
        n, r = divmod(n, 36)
        out = digits[r] + out
        if not n:
            return out


class Relay:
    """Sends Relay queries from one facebook.com tab. Create it *before* the page
    is opened: it learns the session fields from the page's own requests."""

    def __init__(self, page, timeout_s: float = 60.0):
        self.page = page
        self.timeout_s = timeout_s
        self._last = None                       # the page's latest Relay request
        self._own: dict[str, object] = {}       # query name → the page's latest request for it
        self._params: dict[str, tuple[str, dict]] = {}
        self._req = 0
        self.sent = 0
        page.on("request", self._on_request)

    def _on_request(self, req) -> None:
        try:
            if "/api/graphql" not in req.url or req.method != "POST":
                return
            data = req.post_data or ""
            if "fb_api_caller_class=RelayModern" not in data or "fb_dtsg=" not in data:
                return
            self._last = req
            name = (parse_qs(data).get("fb_api_req_friendly_name") or [""])[0]
            if name:
                self._own[name] = req
        except Exception:                       # noqa: BLE001 — never break the page
            pass

    def close(self) -> None:
        try:
            self.page.remove_listener("request", self._on_request)
        except Exception:                       # noqa: BLE001
            pass

    # --- what the page itself sent ---------------------------------------------

    def ready(self) -> bool:
        return self._last is not None

    def own_request(self, name: str) -> tuple[str, dict] | None:
        """``(doc_id, variables)`` of the page's own latest request for ``name``."""
        req = self._own.get(name)
        if req is None:
            return None
        form = _form(req)
        try:
            variables = json.loads(form.get("variables") or "{}")
        except ValueError:
            return None
        if not form.get("doc_id") or not isinstance(variables, dict):
            return None
        return form["doc_id"], variables

    def module_params(self, name: str) -> tuple[str, dict]:
        """``(doc_id, provided variables)`` of a query from the site's module
        registry — only for a query whose module the current page has loaded."""
        if name not in self._params:
            res = self.page.evaluate(PARAMS_JS, name)
            if not isinstance(res, dict) or res.get("error") or not res.get("doc_id"):
                raise RelayUnavailable(f"{name}: {(res or {}).get('error') or 'no parameters'}")
            self._params[name] = (res["doc_id"], res.get("provided") or {})
        return self._params[name]

    # --- sending ---------------------------------------------------------------

    def send(self, name: str, doc_id: str, variables: dict) -> tuple[list, str]:
        """Send one query; returns ``(parsed objects, body text)``. Raises
        :class:`TemporarilyBlocked` / :class:`LoginRequired` like a page visit
        would, and :class:`RelayUnavailable` when the query itself failed."""
        if self._last is None:
            raise RelayUnavailable("the page has not made a GraphQL request to copy the session from")
        form = _form(self._last)
        try:
            self._req = max(self._req, int(form.get("__req") or "0", 36)) + 1
            form["__req"] = _b36(self._req)
        except ValueError:
            pass
        form.update(doc_id=doc_id, fb_api_req_friendly_name=name,
                    variables=json.dumps(variables, separators=(",", ":"), ensure_ascii=False))
        headers = {k: v for k, v in (self._last.headers or {}).items() if k in SESSION_HEADERS}
        headers["x-fb-friendly-name"] = name
        res = self.page.evaluate(FETCH_JS, {"body": urlencode(form), "headers": headers,
                                            "timeoutMs": int(self.timeout_s * 1000)})
        self.sent += 1
        if not isinstance(res, dict) or res.get("error"):
            raise RelayUnavailable(f"{name}: {(res or {}).get('error') or 'no response'}")
        if res.get("status") != 200:
            raise RelayUnavailable(f"{name}: HTTP {res.get('status')}")
        text = res.get("text") or ""
        objs = X.parse_graphql_body(text)
        self._check(name, objs, text)
        return objs, text

    def _check(self, name: str, objs: list, text: str) -> None:
        errors = X.graphql_errors(objs)
        for msg in errors:
            if BLOCK_PATTERNS.search(msg) or "rate limit" in msg.lower():
                raise TemporarilyBlocked(msg)
        for msg in errors:
            if LOGIN_ERRORS.search(msg):
                raise LoginRequired(f"{name}: {msg}")
        if not objs:
            raise RelayUnavailable(f"{name}: unreadable response {text[:80]!r}")
        for msg in errors:
            if SHAPE_ERRORS.search(msg):
                self._params.pop(name, None)
                raise RelayUnavailable(f"{name}: {msg}")
        if errors:
            logger.debug("%s: errors alongside the data: %s", name, errors[:3])
