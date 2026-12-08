"""The page's timeline as Facebook's Page Plugin shows it: the logged-out way to
find a page's posts.

A logged-out visitor of a page on facebook.com gets one or two posts in the
HTML, then a login dialog, and the timeline's own GraphQL query is rate limited
for anonymous visitors after a handful of page loads ("Rate limit exceeded",
measured from a residential Hungarian IP on 2026-11-28). The **Page Plugin** —
the embeddable timeline (``/plugins/page.php?href=…&tabs=timeline``) that news
sites put in their sidebars — is built to be shown to logged-out visitors on
other sites, and it pages: its ``/platform/plugin/tab/renderer/`` response holds
five posts as server-rendered HTML plus a cursor for the next five, back as far
as the page goes (130 posts / a month of a busy page in 26 requests, no limit
met). No GraphQL is involved.

The plugin's markup is Facebook's old "classic" HTML, not the Relay JSON
:mod:`fbarchive.extract` reads, so it is used only to *find* posts: each entry
is a post's permalink and creation time. The crawler then opens the permalink of
each post it does not have yet; logged out, that page's server-rendered HTML
carries the full post in the same Relay JSON as the logged-in timeline (same
post ids, text, attachments, reactions by type) and its first comments, which is
where the page's own comment is.

Facebook serves two variants of the plugin page. The classic one sends the
renderer request itself. The newer one (seen on about half of the MP pages on
2026-11-28) embeds its five newest posts in the page as JSON (``timelinePosts``)
— without links to the posts, and without a way to page further. For those the
renderer request is sent the way the classic plugin sends it (its
``config_json`` shape), and it answers for them just the same: links, cursor
and all.

That request does not have to come from the page's own plugin: sent from the
plugin page of *another* page (same session token), it answers for the page in
its ``config_json`` all the same (checked live 2026-12-02, both variants, cursor
paging included). So a run keeps one tab on a plugin page for the whole browser
session (:class:`PluginTab`) and asks it for every page's feed — one load per
page instead of two (the plugin page + its feed request). A page whose request
fails there gets its own plugin page opened, the old way, which also renews
the tab's session.

Personal profiles (as opposed to Pages, and profiles with a professional Page
behind them) have no plugin; for those the crawler keeps only what the
timeline's HTML shows.

When Facebook walls this IP's logged-out page views off (they redirect to the
login page), the crawl goes on through the plugin; so the plugin checks for the
same redirect itself — on its page, its own renderer request and the ones sent
for it, and the plugin page's own script sending the tab to the login page once
its feed request is answered (what datacenter IPs got on 2026-12-03) — and
raises :class:`~fbarchive.browser.TemporarilyBlocked` when it is walled too.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlparse

from .browser import LOGIN_PATHS, TemporarilyBlocked

logger = logging.getLogger(__name__)

RENDERER_PATH = "/platform/plugin/tab/renderer/"
# how long a plugin page gets to send its own renderer request (the classic one sends
# it within a few seconds) before the request is sent for it
RENDERER_WAIT_S = 15.0
# how long a plugin page that gave nothing readable gets to show it is a login wall:
# the plugin's own script sends a walled-off visitor to the login page once its feed
# request is answered, sometimes with an empty timeline first (2026-12-03/04)
LOGIN_REDIRECT_WAIT_S = 5.0
# The config the classic plugin sends with its renderer request (captured
# 2026-11-28). The renderer wants all of it: an ``href`` + ``tabs`` alone is an
# HTTP 500. ``app_id`` is the plugin's own default app, the same for every page.
CLASSIC_CONFIG = {"app_id": "776730922422337", "width": 500, "height": 1500, "has_cta": False,
                  "has_small_header": True, "has_adapt_container_width": True, "has_cover": False,
                  "has_posts": False, "tabs": "timeline", "can_personalize": False,
                  "is_xfbml": False, "referer_uri": ""}
_LSD_RE = re.compile(r'"LSD",\[\],\{"token":"([^"]+)"')
# headers of the plugin's own renderer request worth repeating on the next pages
SESSION_HEADERS = ("x-fb-lsd", "x-asbd-id")
# query parameters that identify a post in a URL (the rest is tracking: ref=embed_page…)
_ID_PARAMS = ("story_fbid", "id", "fbid", "v")

FETCH_JS = r"""async ({url, headers, timeoutMs}) => {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const r = await fetch(url, {credentials: 'include', signal: ctrl.signal, headers});
    return {status: r.status, url: r.url, text: await r.text()};
  } catch (e) {
    return {status: 0, error: String((e && e.message) || e)};
  } finally { clearTimeout(timer); }
}"""


class PluginUnavailable(RuntimeError):
    """The page has no plugin timeline (a personal profile), or the plugin's
    answer could not be read."""


def _walled(url: str | None) -> bool:
    """``url`` is Facebook's login page (or a checkpoint): where a walled-off
    logged-out visitor is sent."""
    if not url:
        return False
    path = urlparse(url).path or "/"
    return any(path.startswith(p) for p in LOGIN_PATHS)


@dataclass(frozen=True)
class FeedEntry:
    url: str            # absolute permalink, tracking parameters removed
    ts: int             # creation time (unix)


@dataclass
class FeedPage:
    entries: list[FeedEntry] = field(default_factory=list)
    cursor: str | None = None
    no_more: bool = False


def plugin_url(page_url: str) -> str:
    """The Page Plugin showing ``page_url``'s timeline, on the same host (so the
    tests' stand-in for facebook.com serves it too)."""
    u = urlparse(page_url)
    params = {"href": page_url, "tabs": "timeline", "width": "500", "height": "1500",
              "small_header": "true", "adapt_container_width": "true", "hide_cover": "true",
              "show_facepile": "false"}
    return f"{u.scheme}://{u.netloc}/plugins/page.php?" + urlencode(params, quote_via=quote)


def renderer_url(page_url: str) -> str:
    """The classic plugin's renderer request for ``page_url``'s timeline."""
    u = urlparse(page_url)
    config = dict(CLASSIC_CONFIG, href=page_url)
    return (f"{u.scheme}://{u.netloc}{RENDERER_PATH}?key=timeline&config_json="
            + quote(json.dumps(config, separators=(",", ":")), safe="") + "&__a=1")


def norm_post_url(url: str | None, base: str = "https://www.facebook.com/") -> str | None:
    """A permalink in a form two sightings of one post agree on: absolute, any
    facebook.com host as www, no trailing slash, only the parameters that name
    the post. ``pfbid`` ids are case-sensitive, so the path is kept as it is."""
    if not url:
        return None
    u = urlparse(urljoin(base, url))
    host = u.netloc.lower()
    if host == "facebook.com" or host.endswith(".facebook.com"):
        host = "www.facebook.com"
    q = parse_qs(u.query)
    keep = sorted((k, q[k][0]) for k in _ID_PARAMS if q.get(k))
    path = u.path.rstrip("/") or "/"
    return host + path + ("?" + urlencode(keep) if keep else "")


def _absolute(url: str, base: str) -> str:
    """The permalink as a link to open: absolute, without the plugin's tracking."""
    u = urlparse(urljoin(base, url))
    q = parse_qs(u.query)
    keep = [(k, q[k][0]) for k in _ID_PARAMS if q.get(k)]
    if u.path.endswith(".php") or keep:       # photo.php?fbid=…, permalink.php?story_fbid=…&id=…
        return u._replace(query=urlencode(keep), fragment="").geturl()
    return u._replace(query="", fragment="").geturl()


class _FeedParser(HTMLParser):
    """The posts of the plugin's feed markup: each direct child of the
    ``role="feed"`` element is one post; its first timestamp (``data-utime``)
    and the link around it are the post's time and permalink. Anything deeper
    — the timestamp of a post it shares — belongs to that post, not a new one."""

    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
            "param", "source", "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, str | None]] = []    # (tag, href)
        self.feed_depth: int | None = None
        self.items: list[tuple[str | None, int]] = []
        self._current = False                            # inside a post, its time not yet found
        self.loose: list[tuple[str | None, int]] = []    # timestamps outside any feed

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        depth = len(self.stack)
        if self.feed_depth is not None and depth == self.feed_depth + 1:
            self._current = True                         # a new post begins
        utime = a.get("data-utime")
        if utime and utime.isdigit():
            href = next((h for t, h in reversed(self.stack) if t == "a" and h), None)
            if tag == "a" and a.get("href"):
                href = a["href"]
            if self.feed_depth is None:
                self.loose.append((href, int(utime)))
            elif self._current and depth > self.feed_depth + 1:
                self.items.append((href, int(utime)))
                self._current = False
        if tag in self.VOID:
            return
        if self.feed_depth is None and a.get("role") == "feed":
            self.feed_depth = depth
        self.stack.append((tag, a.get("href") if tag == "a" else None))

    def handle_endtag(self, tag):
        if tag in self.VOID:
            return
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break
        if self.feed_depth is not None and len(self.stack) <= self.feed_depth:
            self.feed_depth, self._current = None, False      # the feed element closed


def _json(text: str) -> dict:
    """The renderer answers ``for (;;);{…}`` (Facebook's anti-JSON-hijacking prefix)."""
    if not text.strip():
        raise PluginUnavailable("the plugin feed is empty (no such page, or not public)")
    start = text.find("{")
    if start < 0:
        raise PluginUnavailable(f"not a plugin response: {text[:80]!r}")
    try:
        return json.loads(text[start:])
    except ValueError as e:
        raise PluginUnavailable(f"unreadable plugin response ({e}): {text[:80]!r}") from None


def parse_renderer(text: str, base: str = "https://www.facebook.com/") -> FeedPage:
    """One renderer response → its posts (newest first) and the cursor of the next five."""
    j = _json(text)
    if j.get("error"):
        raise PluginUnavailable(f"error {j.get('error')}: {j.get('errorSummary') or ''} "
                                f"{j.get('errorDescription') or ''}".strip())
    markup = ((((j.get("payload") or {}).get("content") or {}).get("markup") or {})
              .get("__html") or "")
    p = _FeedParser()
    p.feed(markup)
    p.close()
    raw = p.items or p.loose
    out, seen = FeedPage(), set()
    for href, ts in raw:
        if not href or href.startswith(("#", "javascript:")):
            continue
        url = _absolute(href, base)
        key = norm_post_url(url, base)
        if key in seen:
            continue
        seen.add(key)
        out.entries.append(FeedEntry(url=url, ts=ts))
    for req in ((j.get("jsmods") or {}).get("require") or []):
        # ["PluginTabLoadMore@<hash>", "setCursor", [], ["<cursor>"]] — the hash
        # suffix appears on later pages only
        if not (isinstance(req, list) and len(req) >= 2):
            continue
        if str(req[0]).split("@")[0] != "PluginTabLoadMore":
            continue
        if req[1] == "setCursor" and len(req) > 3 and req[3] and isinstance(req[3][0], str):
            out.cursor = req[3][0]
        elif req[1] == "noMoreContent":
            out.no_more = True
    if out.no_more:
        out.cursor = None
    return out


def with_cursor(renderer_url: str, cursor: str) -> str:
    """The renderer request for the page after ``cursor``: the same URL (its
    ``config_json`` byte for byte) with the cursor appended."""
    url = re.sub(r"([?&])cursor=[^&]*&?", r"\1", renderer_url).rstrip("&?")
    return url + ("&" if "?" in url else "?") + "cursor=" + quote(cursor, safe="")


class PluginFeed:
    """Pages through one page's plugin timeline in a browser tab: the plugin page
    is opened as an embed would open it, its own first renderer request is read
    (or, from the newer plugin, sent for it), and the next pages are fetched from
    inside it with that request's URL and session headers plus the cursor (what
    the plugin's "load more" asks for)."""

    def __init__(self, page, page_url: str, *, timeout_s: float = 20.0, pacer=None):
        self.page = page
        self.page_url = page_url
        self.timeout_s = timeout_s
        self.pacer = pacer                  # a browser.LoadPacer: spaces + counts the loads
        self.base = f"{urlparse(page_url).scheme}://{urlparse(page_url).netloc}/"
        self._renderer_url: str | None = None
        self._headers: dict[str, str] = {}
        self.requests = 0
        self.variant: str | None = None     # classic / embedded / none / shared / resumed
        self.last_text = ""                 # the raw answer of the last feed request

    def first(self) -> tuple[FeedPage, str]:
        """Open the plugin; its first five posts (and the raw response). The
        classic plugin page asks for them itself; for the newer one, whose posts
        come embedded without links, the request is sent for it."""
        seen: list = []

        def on_response(resp) -> None:
            if RENDERER_PATH in resp.url:
                seen.append(resp)

        self.page.on("response", on_response)
        try:
            if self.pacer is not None:
                self.pacer.wait(self.page)
            doc = self.page.goto(plugin_url(self.page_url), wait_until="domcontentloaded")
            if _walled(self.page.url):
                raise TemporarilyBlocked(f"login wall for logged-out visitors: redirected to "
                                         f"{self.page.url} while opening the plugin of "
                                         f"{self.page_url}")
            html = ""
            try:
                html = doc.text() if doc is not None else ""
            except Exception:                   # noqa: BLE001
                pass
            m = _LSD_RE.search(html)
            embedded = '"timelinePosts"' in html
            self.variant = "embedded" if embedded else "classic"
            deadline = time.monotonic() + (0 if embedded else RENDERER_WAIT_S)
            while not seen and time.monotonic() < deadline and not _walled(self.page.url):
                self.page.wait_for_timeout(250)
        finally:
            try:
                self.page.remove_listener("response", on_response)
            except Exception:                   # noqa: BLE001
                pass
        if seen:
            resp = seen[0]
            self.requests += 1
            if self.pacer is not None:
                self.pacer.note()               # the plugin page sent it by itself
            req = resp.request
            self._renderer_url = req.url
            try:
                self._headers = {k: v for k, v in (req.headers or {}).items()
                                 if k.lower() in SESSION_HEADERS}
            except Exception:                   # noqa: BLE001
                self._headers = {}
            if resp.status != 200:
                location = ""
                try:
                    location = urljoin(resp.url, (resp.headers or {}).get("location") or "")
                except Exception:               # noqa: BLE001
                    pass
                if _walled(location):
                    raise TemporarilyBlocked(f"login wall for logged-out visitors: the plugin "
                                             f"feed of {self.page_url} redirected to {location}")
                raise PluginUnavailable(f"plugin timeline: HTTP {resp.status}")
            try:
                text = resp.text()
            except Exception as e:              # noqa: BLE001
                # its answer went with the page: the plugin's own script sends a walled-off
                # visitor to the login page as soon as the feed request is answered
                # (seen 2026-12-03 from datacenter IPs), and the body is gone with it
                if self._went_to_login(wait_s=LOGIN_REDIRECT_WAIT_S):
                    raise TemporarilyBlocked(
                        f"login wall for logged-out visitors: the plugin page of "
                        f"{self.page_url} went on to {self.page.url} after its feed "
                        f"request") from e
                raise PluginUnavailable(f"plugin timeline: the answer could not be read "
                                        f"({e})") from e
            fp = parse_renderer(text, self.base)
            self.last_text = text
        else:
            if not embedded:
                self.variant = "none"           # no feed of its own: a personal profile, or new
            self._renderer_url = renderer_url(self.page_url)
            self._headers = {"x-fb-lsd": m.group(1)} if m else {}
            fp, text = self._get(self._renderer_url)
        if not fp.entries and not fp.cursor:
            # a walled-off visitor's plugin can answer with an empty timeline and only
            # then go on to the login page (2026-12-04): not a page without a feed
            if self._went_to_login(wait_s=LOGIN_REDIRECT_WAIT_S):
                raise TemporarilyBlocked(f"login wall for logged-out visitors: the plugin page "
                                         f"of {self.page_url} showed no timeline and went on "
                                         f"to {self.page.url}")
            raise PluginUnavailable("the plugin showed no timeline (a personal profile?)")
        return fp, text

    def next(self, cursor: str) -> tuple[FeedPage, str]:
        """The five posts after ``cursor``."""
        if not self._renderer_url:
            raise PluginUnavailable("the plugin has not been opened")
        return self._get(with_cursor(self._renderer_url, cursor))

    def _went_to_login(self, wait_s: float = 0.0) -> bool:
        """The tab is on the login page — or gets there within ``wait_s``."""
        if _walled(self.page.url):
            return True
        if wait_s <= 0:
            return False
        try:
            self.page.wait_for_url(_walled, wait_until="commit", timeout=wait_s * 1000)
            return True
        except Exception:                       # noqa: BLE001 — a timeout: it stayed
            return False

    def _get(self, url: str) -> tuple[FeedPage, str]:
        if self._went_to_login():
            # the plugin page sent itself there (see first()) — after its answer had been
            # read, or while this tab was shared with other pages' requests
            raise TemporarilyBlocked(f"login wall for logged-out visitors: the plugin tab "
                                     f"is on {self.page.url} (asked for {self.page_url}'s "
                                     f"feed)")
        if self.pacer is not None:
            self.pacer.wait(self.page)
        res = self.page.evaluate(FETCH_JS, {"url": url, "headers": self._headers,
                                            "timeoutMs": int(self.timeout_s * 1000)})
        self.requests += 1
        if not isinstance(res, dict) or res.get("error"):
            raise PluginUnavailable(f"plugin timeline: {(res or {}).get('error') or 'no response'}")
        if _walled(res.get("url")):
            raise TemporarilyBlocked(f"login wall for logged-out visitors: the plugin feed of "
                                     f"{self.page_url} redirected to {res.get('url')}")
        if res.get("status") != 200:
            raise PluginUnavailable(f"plugin timeline: HTTP {res.get('status')}")
        text = res.get("text") or ""
        self.last_text = text
        return parse_renderer(text, self.base), text

    def resume(self, headers: dict[str, str] | None, cursor: str) -> tuple[FeedPage, str]:
        """The five posts after ``cursor``, a position saved from an earlier read
        of this feed: sent from the tab as it is (on any page's plugin) with that
        plugin's session ``headers``. A cursor is not tied to the browser session
        it came from: from a fresh profile, through another page's plugin, it
        answered with the same posts (checked live 2026-12-08). One that answers
        nothing is taken for stale."""
        self.variant = "resumed"
        if not self._renderer_url:
            self._renderer_url = renderer_url(self.page_url)
            self._headers = dict(headers or {})
        fp, text = self._get(with_cursor(self._renderer_url, cursor))
        if not fp.entries:
            raise PluginUnavailable("the feed answered nothing after the saved position")
        return fp, text

    def first_shared(self, headers: dict[str, str]) -> tuple[FeedPage, str]:
        """Like :meth:`first`, but without opening this page's plugin: the
        renderer request is sent from the tab as it is (on another page's plugin),
        with that plugin's session ``headers``."""
        self.variant = "shared"
        self._renderer_url = renderer_url(self.page_url)
        self._headers = dict(headers)
        fp, text = self._get(self._renderer_url)
        if not fp.entries and not fp.cursor:
            raise PluginUnavailable("the plugin showed no timeline")
        return fp, text


# the shared request failed, and the page's own plugin then worked, this many pages in a
# row: Facebook no longer answers it from another page's plugin — stop sharing the tab
SHARED_MISS_LIMIT = 3


class PluginTab:
    """One tab that stays on a Page Plugin for a whole browser session, from which
    every page's feed is read: the first page's plugin is opened in it, and every
    later page's renderer request is sent from there with that plugin's session
    headers (:meth:`PluginFeed.first_shared`), one load. A page whose request
    fails there — a page without a plugin, a session token gone stale, an answer
    without posts — gets its own plugin page opened in the tab, as before; when
    that works, its session is the one shared from then on. A login wall is never
    retried: it raises, as anywhere else."""

    def __init__(self, session, *, pacer=None, timeout_s: float = 20.0):
        self.session = session              # a browser.BrowserSession (its new_page)
        self.pacer = pacer
        self.timeout_s = timeout_s
        self.page = None
        self._headers: dict[str, str] | None = None
        self.shared = True
        self._misses = 0

    def resume(self, page_url: str, cursor: str) -> tuple[PluginFeed, FeedPage]:
        """``page_url``'s feed from a saved ``cursor`` on: the feed object to page
        on with, and the five posts after the cursor (with the raw response in
        :attr:`PluginFeed.last_text`). The request goes out from the shared tab;
        a tab without a plugin session yet (the browser session's first page),
        or a request refused there, opens the page's own plugin first. Raises
        :class:`PluginUnavailable` when the cursor does not answer even from
        there — stale — and :class:`TemporarilyBlocked` on a login wall."""
        if self.page is None:
            self.page = self.session.new_page()
        if self.shared and self._headers:
            feed = PluginFeed(self.page, page_url, timeout_s=self.timeout_s, pacer=self.pacer)
            try:
                return feed, feed.resume(self._headers, cursor)[0]
            except PluginUnavailable as e:
                logger.info("%s: the saved feed position did not answer from the shared tab "
                            "(%s); opening the page's own plugin", page_url, e)
        feed = PluginFeed(self.page, page_url, timeout_s=self.timeout_s, pacer=self.pacer)
        try:
            feed.first()                    # its session (its first five posts are not wanted)
        finally:
            if feed._headers.get("x-fb-lsd"):
                self._headers = dict(feed._headers)
        return feed, feed.resume(None, cursor)[0]

    def open(self, page_url: str) -> tuple[PluginFeed, FeedPage, str]:
        """``page_url``'s feed: the feed object to page on with, its first five
        posts and the raw response. Raises :class:`PluginUnavailable` when the
        page has no feed, :class:`TemporarilyBlocked` when the plugin is walled."""
        if self.page is None:
            self.page = self.session.new_page()
        shared_failed = None
        if self.shared and self._headers:
            feed = PluginFeed(self.page, page_url, timeout_s=self.timeout_s, pacer=self.pacer)
            try:
                fp, text = feed.first_shared(self._headers)
                self._misses = 0
                return feed, fp, text
            except PluginUnavailable as e:
                shared_failed = e
                logger.info("%s: plugin feed request from the shared tab failed (%s); "
                            "opening the page's own plugin", page_url, e)
        feed = PluginFeed(self.page, page_url, timeout_s=self.timeout_s, pacer=self.pacer)
        try:
            fp, text = feed.first()
        finally:
            if feed._headers.get("x-fb-lsd"):
                self._headers = dict(feed._headers)     # the tab's session from now on
        if shared_failed is not None:
            self._misses += 1
            if self._misses >= SHARED_MISS_LIMIT:
                self.shared = False
                logger.warning("the plugin feed request from a shared tab failed on %d pages "
                               "in a row whose own plugin worked (last: %s); every page's own "
                               "plugin is opened from now on (2 loads a page instead of 1)",
                               self._misses, shared_failed)
        return feed, fp, text
