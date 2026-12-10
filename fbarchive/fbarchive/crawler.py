"""One crawl of one page, and a run over every page in the CSV.

Per page:

1. open the page, read the HTML's embedded JSON, then scroll; every
   ``/api/graphql/`` response the timeline fetches is parsed (with ``--before``,
   the timeline is paged from a date with its own query instead, see
   :mod:`fbarchive.relay`);
2. each timeline post is stored as soon as its response has settled (one scroll
   later, so ``@defer`` parts have arrived): new posts, new *versions* of edited
   posts, and a stats snapshot of posts still in the refresh window;
3. stop when caught up (``stop_after_known`` already-archived posts in a row
   that are older than the refresh window), at ``--since``, at ``--max-posts``,
   or when scrolling stops bringing anything new;
4. read the comments of new posts — once they are a day old, and early too
   unless there is nothing to wait for — by opening the post's own page, or with
   one query (``--comments dialog``), to collect the page's own comments;
5. download the images those posts show while their CDN links are still valid.

Logged out (no cookies), steps 1–4 work differently, because a logged-out
timeline stops after one or two posts and its GraphQL is rate limited for
anonymous visitors, and every load counts toward Facebook's login wall: the page
itself is opened only once a week (``--page-view-every``: its facts, and the
posts in its HTML are stored), then the page's
Page Plugin feed is read, newest first, until caught up (:mod:`fbarchive.plugin`),
and each post in it that is not archived yet is opened once — its page's HTML
carries the whole post and its first comments, which is its only comment read (no
day-old re-read). No GraphQL request is made at all.
The feed only *finds* posts (it carries no numbers to refresh), so any archived
post in it counts toward "caught up", however young.

A run walks the pages least-recently-crawled first, with a random pause between
them, and stops at once — leaving the remaining pages for next time — if
Facebook asks for a login, a checkpoint, or says the account is rate limited.
Logged out, a login wall on a page's own view does not stop it: the run goes on
without page views (no page facts; the posts come from the plugin feed and their
own pages) and stops only if the plugin or a post page is walled too — or if the
feeds of pages that have one keep failing, which would mean the same.
"""

from __future__ import annotations

import itertools
import json
import logging
import time
import zlib
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

from . import extract as X
from .browser import (BLOCK_PATTERNS, BrowserSession, Capture, LoadPacer, LoginRequired,
                      PageUnavailable, TemporarilyBlocked, check_landing, check_logged_in,
                      dismiss_overlays, is_payload, page_unavailable, scroll, tab)
from .config import CrawlConfig, Paths
from .media import download_pending, download_videos
from .pages import page_handle
from .plugin import FeedEntry, PluginTab, PluginUnavailable, norm_post_url
from .relay import DIALOG_QUERY, DIALOG_VARIABLES, TIMELINE_QUERY, Relay, RelayUnavailable
from .store import Store, now_iso, ts_iso

logger = logging.getLogger(__name__)

REBUILD_EVERY = 10          # scrolls between collector rebuilds (bounds memory on deep crawls)
# logged out, with page views walled: this many pages in a row whose plugin feed
# failed (pages that have had one) means the plugin is walled too — stop the run
FEEDLESS_LIMIT = 3
# "caught up" after this many already-archived posts in a row (--stop-after-known): the
# logged-in timeline is not strictly newest-first, so it gets some slack; the logged-out
# plugin feed is (only a pinned post sits on top, and that is one), so 2 do there —
# replaying the logged-out runs of 2026-11-28..12-01 against the archive, 2 would have
# found every new post that 4 found (981), 1 would have missed 60
TIMELINE_STOP_AFTER_KNOWN = 4
FEED_STOP_AFTER_KNOWN = 2


def page_view_due(url: str, viewed_at: str | None, now: float, every_s: float) -> bool:
    """Logged out: is it this page's turn for its own view (its facts)? (Also a
    quiet page's turn to be crawled at all, from its last crawl: the same day of
    the week as its page view.) Every run
    when ``every_s`` is 0 or the page was never viewed. Otherwise once per
    ``every_s`` (rounded to whole days), on a day picked by the page itself (a
    stable hash), so that the views are spread evenly over the period rather than
    all falling due on the same day; and on any run once it is half a period
    overdue (its day was missed: no run, or a blocked one)."""
    if not every_s or every_s <= 0 or not viewed_at:
        return True
    age = now - datetime.fromisoformat(viewed_at).timestamp()
    if age >= 1.5 * every_s:
        return True
    if age < 0.5 * every_s:
        return False
    days = max(1, round(every_s / 86400))
    return (int(now // 86400) + zlib.crc32(url.encode("utf-8"))) % days == 0


def quiet_reason(page_row, newest_ts: int | None, last_ok_stop: str | None, now: float,
                 quiet_after_s: float, *, had_feed: bool = False) -> str | None:
    """Logged out: why this page is crawled only once a week (``--quiet-every``), or
    None if it is crawled every run. Quiet: it was not available last time, or it
    has no plugin feed (only its weekly page view shows anything), or it has posted
    nothing for ``quiet_after_s``. A page never crawled, or whose last crawl failed
    (an error, a block), is not quiet: those are tried again next run. Nor is a page
    taken for one without a feed when a crawl has read its feed before (``had_feed``):
    a login wall can make the plugin answer with no timeline (2026-12-04)."""
    if not page_row["last_crawled_at"]:
        return None
    if page_row["status"] == "unavailable":
        return "not available"
    if page_row["status"] != "ok":
        return None
    if last_ok_stop == "no_plugin" and not had_feed:
        return "no plugin feed"
    if newest_ts is None:
        return "no post archived"
    if now - newest_ts > quiet_after_s:
        return f"no post for {(now - newest_ts) / 86400:.0f} days"
    return None


@dataclass
class RunState:
    """What a run learns that outlives one page (and a browser restart) — per exit,
    when it crawls through several: the login wall is Facebook's answer to one IP."""
    page_wall: str | None = None    # logged out: page views redirect to the login page (why)
    page_wall_at: str | None = None     # … since this page
    page_wall_after: str | None = None  # … after this many loads (LoadPacer.summary)
    feedless: int = 0               # pages in a row since then whose plugin feed failed


@dataclass
class PageResult:
    status: str = "ok"
    stop_reason: str = ""
    scrolls: int = 0
    posts_seen: int = 0
    posts_new: int = 0
    posts_changed: int = 0
    comments_new: int = 0
    permalinks: int = 0         # posts whose comments were read
    dialogs: int = 0            # … of which with the post dialog query (--comments dialog)
    loads: int = 0              # page / post page / plugin loads (what the LoadPacer counts)
    media_downloaded: int = 0
    error: str | None = None
    page_id: str | None = None
    page_name: str | None = None


@dataclass
class _StopState:
    backfill: bool = False      # ignore "caught up" (--backfill, --before)
    consecutive_known: int = 0
    older_streak: int = 0
    stored: int = 0
    last_ts: int | None = None  # creation time of the last post stored, in timeline order
    reason: str = ""


@dataclass
class _Visit:
    """Payloads of one page visit, with the bookkeeping to process them in order."""
    log: list = field(default_factory=list)          # [(scroll_idx, obj)]
    col: X.Collector = field(default_factory=X.Collector)
    processed: dict = field(default_factory=dict)    # story id -> collector seq when stored
    seen: set = field(default_factory=set)           # top-level story ids seen (survives rebuilds)
    fresh: set = field(default_factory=set)          # stored as new / new version in this visit
    errors: list = field(default_factory=list)
    seq: object = field(default_factory=lambda: itertools.count(1))
    html: str | None = None                          # the page's own HTML (timeline visits)

    def __post_init__(self):
        self.col = X.Collector(seq=self.seq)

    def updated_since_stored(self) -> list[str]:
        """Stored stories that received more fragments afterwards — Facebook
        lazy-loads parts of a post (e.g. a link preview's target) only when it
        scrolls into view, so they can arrive a response or two later."""
        return [s for s in self.col.toplevel_stories()
                if s in self.processed and self.col.story_updated.get(s, 0) > self.processed[s]]

    def newly_seen(self) -> int:
        new = set(self.col.toplevel_stories()) - self.seen
        self.seen |= new
        return len(new)

    def add(self, idx: int, objs: list) -> None:
        for o in objs:
            self.log.append((idx, o))
            self.col.add(o)
        self.errors.extend(X.graphql_errors(objs))

    def rebuild(self, keep_from: int) -> None:
        self.log = [(i, o) for i, o in self.log if i >= keep_from]
        self.col = X.Collector(seq=self.seq)
        for _, o in self.log:
            self.col.add(o)
        for sid in self.processed:            # re-adding is not an update
            if sid in self.col.story_updated:
                self.processed[sid] = self.col.story_updated[sid]


class _Locator:
    """Which archived post a plugin-feed entry is. The feed gives a link and a
    time, not an id: matched by creation time (to the second) first, as the
    URL of a reel differs between sightings (on a real page, 67 of 95 archived
    posts matched by URL, all 95 by time), then by permalink."""

    def __init__(self, rows):
        self.by_ts: dict[int, str] = {}
        self.by_url: dict[str, str] = {}
        for key, url, ts in rows:
            self.add(key, url, ts)

    def add(self, key: str, url: str | None, ts: int | None) -> None:
        if ts:
            self.by_ts.setdefault(int(ts), key)
        n = norm_post_url(url)
        if n:
            self.by_url.setdefault(n, key)

    def find(self, entry: FeedEntry) -> str | None:
        return self.by_ts.get(entry.ts) or self.by_url.get(norm_post_url(entry.url))


class Crawler:
    def __init__(self, session: BrowserSession, store: Store, paths: Paths, cfg: CrawlConfig,
                 pacer: LoadPacer | None = None, state: RunState | None = None,
                 via: str | None = None):
        self.session = session
        self.via = via                      # the exit this crawler's browser goes through
        self.store = store
        self.paths = paths
        self.anonymous = bool(getattr(session, "anonymous", False))
        # one for the whole run (it outlives a browser restart); the cap is for logged out
        self.pacer = pacer or LoadPacer(cfg.loads_per_hour if self.anonymous else 0)
        self.state = state or RunState()
        self._loads0 = 0
        if self.anonymous and cfg.comments == "dialog":
            # the dialog query is GraphQL, which a logged-out crawl does not use; the
            # post's own page has the same comments
            logger.info("logged out: comments are read from the posts' pages (not --comments dialog)")
            cfg = replace(cfg, comments="permalink")
        if cfg.stop_after_known is None:
            cfg = replace(cfg, stop_after_known=FEED_STOP_AFTER_KNOWN if self.anonymous
                          else TIMELINE_STOP_AFTER_KNOWN)
        self.cfg = cfg
        # logged out: one tab on a plugin page for the whole browser session, from which
        # every page's feed is requested (see plugin.PluginTab)
        self.plugin_tab = PluginTab(session, pacer=self.pacer) if self.anonymous else None

    # --- public -----------------------------------------------------------------

    def crawl_page(self, page_row, run_id: int | None = None) -> PageResult:
        url = page_row["page_url"]
        res = PageResult()
        crawl_id = self.store.start_crawl(run_id, url, self.via)
        started = datetime.now(timezone.utc).isoformat()
        self._loads0 = self.pacer.loads
        try:
            self._crawl(page_row, res)
        except (LoginRequired, TemporarilyBlocked) as e:
            res.status, res.error = "blocked", f"{type(e).__name__}: {e}"
            # not crawled: its turn stays where it was, first in line for the next run
            self.store.update_page(url, last_error=res.error)
            res.loads = self.pacer.loads - self._loads0
            self._finish(crawl_id, res)
            raise
        except PageUnavailable as e:
            res.status, res.error = "unavailable", str(e)
            logger.warning("%s", e)
        except Exception as e:                       # noqa: BLE001 — next page still runs
            logger.exception("%s: crawl failed", url)
            res.status, res.error = "error", f"{type(e).__name__}: {e}"
        fields = dict(last_crawled_at=started, status=res.status, last_error=res.error)
        if page_row["first_crawled_at"] is None:
            fields["first_crawled_at"] = started
        if res.status == "ok":
            fields["last_success_at"] = started
        self.store.update_page(url, **fields)
        res.loads = self.pacer.loads - self._loads0
        self._finish(crawl_id, res)
        return res

    # --- internals ---------------------------------------------------------------

    def _finish(self, crawl_id: int, res: PageResult) -> None:
        self.store.finish_crawl(
            crawl_id, status=res.status, stop_reason=res.stop_reason, scrolls=res.scrolls,
            posts_seen=res.posts_seen, posts_new=res.posts_new, posts_changed=res.posts_changed,
            comments_new=res.comments_new, permalinks=res.permalinks,
            media_downloaded=res.media_downloaded, loads=res.loads, error=res.error)

    def _debug_dir(self, url: str) -> Path | None:
        if not self.cfg.debug:
            return None
        d = self.paths.debug / page_handle(url) / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _open(self, page, url: str, cap: Capture, visit: _Visit, debug: Path | None, tag: str):
        self.pacer.wait(page)
        resp = page.goto(url, wait_until="domcontentloaded")
        check_landing(page, url, anonymous=self.anonymous)
        check_logged_in(self.session, page, url)
        html = ""
        try:
            html = resp.text() if resp is not None else page.content()
        except Exception:                            # noqa: BLE001
            html = page.content()
        visit.add(0, X.parse_html_payloads(html))
        self.session.pause(self.cfg.settle_delay, page)
        if not self.anonymous or tag == "timeline":
            dismiss_overlays(page)          # logged out, the post pages' HTML is all that is read
        if debug:
            (debug / f"{tag}.html").write_text(html)
            page.screenshot(path=str(debug / f"{tag}-0.png"))
        self._drain(cap, visit, 0, debug, tag)
        return html

    def _drain(self, cap: Capture, visit: _Visit, idx: int, debug: Path | None, tag: str) -> int:
        n = 0
        for i, (rurl, _rtype, body) in enumerate(cap.drain()):
            objs = X.parse_graphql_body(body)
            if debug:
                (debug / f"{tag}-graphql-{idx:03d}-{i:02d}.txt").write_text(body)
            visit.add(idx, objs)
            n += len(objs)
        for msg in visit.errors:
            if BLOCK_PATTERNS.search(msg) or "rate limit" in msg.lower():
                raise TemporarilyBlocked(msg)
        if visit.errors:
            logger.debug("graphql errors: %s", visit.errors[:3])
            visit.errors.clear()
        return n

    def _page_ids(self, page_row, visit: _Visit, url: str) -> tuple[str | None, set[str]]:
        actor_ids = []
        for sid in visit.col.toplevel_stories():
            actors = X.extract_story(visit.col, sid).get("actors") or []
            if actors and actors[0].get("id"):
                actor_ids.append(actors[0]["id"])
        pid = page_row["fb_id"] or X.resolve_page_id(visit.col, url, actor_ids)
        ids = {i for i in (pid, page_row["delegate_page_id"]) if i}
        return pid, ids

    def _start_before(self, url: str, floor: int | None) -> float | None:
        cfg = self.cfg
        if cfg.before is not None:
            return cfg.before.timestamp()
        if cfg.before_auto and floor is None:
            logger.info("%s: nothing archived yet; starting from the top", url)
        return floor if cfg.before_auto else None

    def _crawl(self, page_row, res: PageResult) -> None:
        url = page_row["page_url"]
        cfg = self.cfg
        known = self.store.known_posts(url)
        now = time.time()
        floor = self.store.timeline_floor(url)      # read before this crawl stores anything
        if self.anonymous:
            # no timeline query logged out: --before is a backfill through the plugin feed
            # from the top, skipping (not opening) what is newer than the date
            before = None
            before_ts = cfg.before.timestamp() if cfg.before else None
            backfill = cfg.backfill or cfg.before is not None or cfg.before_auto
        else:
            before = self._start_before(url, floor)
            before_ts = None
            backfill = cfg.backfill or before is not None
        stop = _StopState(backfill=backfill)
        debug = self._debug_dir(url)
        visit = _Visit()
        with tab(self.session) as page:
            cap = Capture(page, is_payload)
            # created before the page opens: it learns the session from the page's own requests
            relay = (Relay(page) if not self.anonymous and (cfg.comments == "dialog" or before is not None)
                     else None)
            try:
                if self.anonymous:
                    view = self._page_view(page_row, page, url, cap, visit, debug)
                else:
                    view = "viewed"
                    visit.html = self._open(page, url, cap, visit, debug, "timeline")
                page_id, page_ids = self._page_ids(page_row, visit, url)
                if view != "viewed":
                    # no page facts this time; the ids and name stay as last stored, and a
                    # page that was not available last time is taken to be still so
                    hidden = page_row["status"] == "unavailable"
                    res.page_id, res.page_name = page_id, page_row["name"]
                else:
                    info = X.extract_page(visit.col, page_id)
                    if not info.get("followers_text"):
                        m = X._FOLLOWERS_RE.search(visit.html or "")
                        if m:
                            info["followers_text"] = m.group(0)
                            info["followers"] = X.parse_count(m.group(1))
                    hidden = (not visit.col.story_frags and not info.get("name")
                              and page_unavailable(page))
                    if hidden and not self.anonymous:
                        raise PageUnavailable(f"{url}: page not available")
                    # logged out, a page can be hidden from logged-out visitors while its
                    # plugin feed and its posts' pages are not: the feed decides (below)
                    res.page_id, res.page_name = page_id, info.get("name")
                    if info.get("delegate_page_id"):
                        page_ids.add(info["delegate_page_id"])
                    if not hidden:
                        self.store.add_page_snapshot(url, info)
                    for kind in ("profile_pic", "cover_photo"):
                        if info.get(f"{kind}_url"):
                            self.store.add_profile_media(url, kind, info[f"{kind}_url"])
                    self.store.update_page(url, fb_id=page_id or page_row["fb_id"],
                                           delegate_page_id=info.get("delegate_page_id") or page_row["delegate_page_id"],
                                           name=info.get("name") or page_row["name"],
                                           page_viewed_at=now_iso())
                    self.store.commit()

                timeline = None
                if self.anonymous:
                    self._timeline_logged_out(page, visit, url, known, page_ids, now, stop, res,
                                              debug, before_ts, hidden=hidden,
                                              walled=view == "walled")
                    timeline = visit
                elif before is not None:
                    timeline = self._timeline_by_query(page, relay, url, known, page_ids, now,
                                                       stop, res, before, debug)
                if timeline is None:
                    self._timeline_by_scrolling(page, cap, visit, url, known, page_ids, now,
                                                stop, res, debug)
                    timeline = visit
                self._refresh(timeline, url, page_ids, res)
                res.stop_reason = stop.reason
                if stop.stored >= 2 and stop.last_ts:   # (a lone post may be a pinned one)
                    self.store.update_page(url, oldest_reached_ts=min(stop.last_ts, floor or stop.last_ts))
                self.store.commit()
                cap.close()

                if cfg.comments in ("permalink", "dialog"):
                    self._permalinks(page, url, page_ids, res, debug,
                                     relay if cfg.comments == "dialog" else None)
            finally:
                if relay is not None:
                    relay.close()

        if cfg.media != "off":
            res.media_downloaded += download_pending(self.store, self.session.fetch,
                                                     self.paths.media, page_url=url)
        if cfg.media == "all":
            res.media_downloaded += download_videos(
                self.store, self.session.current_cookies(), self.paths.videos, self.session.fetch,
                page_url=url, max_mb=cfg.video_max_mb, proxy=self.session.cfg.proxy)
        self.store.commit()
        logger.info("%s: %d posts seen, %d new, %d changed, %d comments, %d files, %d loads (%s)%s",
                    url, res.posts_seen, res.posts_new, res.posts_changed, res.comments_new,
                    res.media_downloaded, self.pacer.loads - self._loads0, res.stop_reason,
                    f"; comments read for {res.permalinks} posts ({res.dialogs} by query)"
                    if res.dialogs else "; no page view (walled)" if self.anonymous and
                    self.state.page_wall else "")

    def _page_view(self, page_row, page, url: str, cap: Capture, visit: _Visit,
                   debug: Path | None) -> str:
        """Logged out: open the page itself (its facts, and the post or two its HTML
        shows) when it is due (``--page-view-every``) and page views are not walled
        for this run. Returns ``viewed``, ``not_due`` or ``walled``. The first wall is
        noted for the rest of the run; nothing else depends on the page view, so
        the crawl goes on through the plugin feed."""
        if self.state.page_wall:
            return "walled"
        if not page_view_due(url, page_row["page_viewed_at"], time.time(),
                             self.cfg.page_view_every_s):
            return "not_due"
        try:
            visit.html = self._open(page, url, cap, visit, debug, "timeline")
            return "viewed"
        except TemporarilyBlocked as e:
            if "login wall" not in str(e):
                raise                       # a block notice in the page itself: stop
            st = self.state
            st.page_wall, st.page_wall_at, st.page_wall_after = str(e), url, self.pacer.summary()
            logger.warning("%s: page views are behind a login wall (%s), after %s — this run "
                           "goes on without them: no page facts, posts from the plugin feeds and "
                           "their own pages; it stops if those are walled too",
                           url, e, st.page_wall_after)
            return "walled"

    def _note_feedless(self, url: str, err: Exception) -> None:
        """Page views are walled and this page's plugin feed failed. If it had a
        feed before, count it; :data:`FEEDLESS_LIMIT` such pages in a row mean the
        plugin is walled too, without saying so — stop rather than skim every page
        for nothing."""
        if not self.store.feed_read(url):
            return                          # never read through a feed: proves nothing
        self.state.feedless += 1
        if self.state.feedless >= FEEDLESS_LIMIT:
            raise TemporarilyBlocked(
                f"login wall for logged-out visitors on page views, and the plugin feed failed "
                f"on {self.state.feedless} pages in a row that have one (last: {url}: {err})")

    def _timeline_by_scrolling(self, page, cap: Capture, visit: _Visit, url: str, known: dict,
                               page_ids: set[str], now: float, stop: _StopState,
                               res: PageResult, debug: Path | None) -> None:
        """Scroll down from the newest post, storing posts as their responses settle."""
        cfg = self.cfg
        visit.newly_seen()
        idle = 0
        for idx in range(1, cfg.max_scrolls + 1):
            settled = [s for s in visit.col.toplevel_stories() if s not in visit.processed]
            scroll(page)
            self.session.pause(cfg.scroll_delay, page)
            res.scrolls = idx
            self._drain(cap, visit, idx, debug, "timeline")
            if debug and idx % 5 == 0:
                page.screenshot(path=str(debug / f"timeline-{idx:03d}.png"))
            # "idle" = this scroll brought no timeline post we had not seen; other
            # GraphQL traffic (notifications, presence…) does not count
            idle = 0 if visit.newly_seen() else idle + 1
            self._process(visit, settled, url, known, page_ids, now, stop, res)
            self._refresh(visit, url, page_ids, res)
            if stop.reason:
                break
            if idle >= cfg.max_idle_scrolls:
                stop.reason = "end_of_timeline"
                break
            if idx % REBUILD_EVERY == 0:
                visit.rebuild(keep_from=idx - 1)
        else:
            stop.reason = "max_scrolls"
        # whatever is left once scrolling has stopped
        if not stop.reason or stop.reason in ("max_scrolls", "end_of_timeline"):
            self._drain(cap, visit, res.scrolls + 1, debug, "timeline")
            rest = [s for s in visit.col.toplevel_stories() if s not in visit.processed]
            self._process(visit, rest, url, known, page_ids, now, stop, res)

    def _timeline_by_query(self, page, relay: Relay, url: str, known: dict, page_ids: set[str],
                           now: float, stop: _StopState, res: PageResult, before: float,
                           debug: Path | None) -> _Visit | None:
        """``--before``: the timeline from a date, paged with the timeline's own
        query (``beforeTime`` + cursor) instead of scrolling past every newer post.
        Returns the visit, or None when the page offers no such query (then the
        caller scrolls from the top instead)."""
        cfg = self.cfg
        for _ in range(3):              # the page's own first timeline request is the template
            if relay.own_request(TIMELINE_QUERY):
                break
            scroll(page)
            self.session.pause(cfg.scroll_delay, page)
        own = relay.own_request(TIMELINE_QUERY)
        if own is None:
            logger.warning("%s: the page sent no %s to start from; scrolling from the top instead",
                           url, TIMELINE_QUERY)
            return None
        doc_id, variables = own
        logger.info("%s: timeline from %s on, by query", url, ts_iso(before))
        visit = _Visit()                # the newest posts the page showed first are not wanted here
        cursor = None
        idle = 0
        for idx in range(1, cfg.max_scrolls + 1):
            self.session.pause(cfg.scroll_delay, page)
            try:
                objs, text = relay.send(TIMELINE_QUERY, doc_id, dict(
                    variables, beforeTime=int(before), afterTime=None, cursor=cursor))
            except RelayUnavailable as e:
                if idx == 1:
                    logger.warning("%s: %s; scrolling from the top instead", url, e)
                    return None
                logger.warning("%s: %s; stopping the timeline here", url, e)
                stop.reason = "query_failed"
                break
            if debug:
                (debug / f"timeline-query-{idx:03d}.txt").write_text(text)
            visit.add(idx, objs)
            visit.errors.clear()        # blocks and logouts were raised by the relay
            res.scrolls = idx
            idle = 0 if visit.newly_seen() else idle + 1
            # a response is complete (its @defer parts included): store it at once
            todo = [s for s in visit.col.toplevel_stories() if s not in visit.processed]
            self._process(visit, todo, url, known, page_ids, now, stop, res)
            if stop.reason:
                break
            has_next, cursor = X.timeline_page_info(objs)
            if not has_next or idle >= cfg.max_idle_scrolls:
                stop.reason = "end_of_timeline"
                break
            if idx % REBUILD_EVERY == 0:
                visit.rebuild(keep_from=idx)
        else:
            stop.reason = "max_scrolls"
        return visit

    def _timeline_logged_out(self, page, visit: _Visit, url: str, known: dict, page_ids: set[str],
                             now: float, stop: _StopState, res: PageResult, debug: Path | None,
                             before_ts: float | None, *, hidden: bool = False,
                             walled: bool = False) -> None:
        """Logged out: store the post or two the page's HTML carries, then read the
        page's Page Plugin feed (newest first, five posts a request) until caught
        up, and open each post in it that is not archived yet. ``hidden``: the page
        itself said "not available"; it is, unless its feed works. ``walled``: the
        page itself was not opened (page views are walled); the feed is all there is."""
        cfg = self.cfg
        self._process(visit, visit.col.toplevel_stories(), url, known, page_ids, now, stop, res)
        if stop.reason:
            return
        # the feed lists those posts again, in its own order: it alone decides "caught up"
        stop.consecutive_known = stop.older_streak = 0
        locate = _Locator(self.store.post_locators(url))     # with the ones just stored
        try:
            feed, fp, text = self.plugin_tab.open(url)
        except PluginUnavailable as e:
            if walled:
                self._note_feedless(url, e)
            if hidden:
                raise PageUnavailable(f"{url}: page not available (logged out), no plugin feed "
                                      f"either ({e})") from None
            logger.warning("%s: %s; only the posts in the page's HTML are archived", url, e)
            stop.reason = "no_plugin"
            return
        if walled:
            self.state.feedless = 0
        elif hidden:
            logger.info("%s: the page is hidden from logged-out visitors; its plugin feed is not",
                        url)
        todo: list[FeedEntry] = []
        for idx in itertools.count(1):
            if debug:
                (debug / f"plugin-{idx:03d}.txt").write_text(text)
            res.scrolls = idx
            self._scan_feed(fp.entries, locate, todo, known, stop, res, before_ts)
            if stop.reason:
                break
            if not fp.cursor:
                stop.reason = "end_of_timeline"
                break
            if idx >= cfg.max_scrolls:
                stop.reason = "max_scrolls"
                break
            self.session.pause(cfg.scroll_delay, page)
            try:
                fp, text = feed.next(fp.cursor)
            except PluginUnavailable as e:
                logger.warning("%s: %s; stopping the feed here", url, e)
                stop.reason = "plugin_failed"
                break
        if todo:
            logger.info("%s: %d new post(s) in the plugin feed (%s, %d request(s))", url,
                        len(todo), feed.variant, feed.requests)
        for entry in todo:
            self.session.pause(cfg.permalink_delay, page)
            self._fetch_new_post(page, url, entry, locate, page_ids, stop, res, debug)

    def _scan_feed(self, entries: list[FeedEntry], locate: _Locator, todo: list[FeedEntry],
                   known: dict, stop: _StopState, res: PageResult,
                   before_ts: float | None) -> None:
        """One plugin-feed page: queue the posts not archived yet, and decide —
        as the timeline crawl does — whether the crawl has caught up."""
        cfg = self.cfg
        for e in entries:
            if before_ts is not None and e.ts >= before_ts:
                continue
            if cfg.since and e.ts < cfg.since.timestamp():
                stop.older_streak += 1
                if stop.older_streak >= 2:          # 1 may be an old pinned post
                    stop.reason = "since"
                    return
                continue
            stop.older_streak = 0
            key = locate.find(e)
            if key is None:
                if e not in todo:
                    todo.append(e)
                stop.consecutive_known = 0
                if len(todo) >= cfg.max_posts:
                    stop.reason = "max_posts"
                    return
                continue
            res.posts_seen += 1
            if key in known:
                # unlike the logged-in timeline, the feed carries no numbers to refresh:
                # re-reading the refresh window would be loads for nothing
                stop.consecutive_known += 1
            else:
                stop.consecutive_known = 0
            if not stop.backfill and known and stop.consecutive_known >= cfg.stop_after_known:
                stop.reason = "caught_up"
                return

    def _fetch_new_post(self, page, url: str, entry: FeedEntry, locate: _Locator,
                        page_ids: set[str], stop: _StopState, res: PageResult,
                        debug: Path | None) -> None:
        """Open a post the plugin feed listed and store it from its page's HTML,
        with the comments that HTML carries (its first ones, the page's own among
        them): the post's first comment read."""
        visit = _Visit()
        cap = Capture(page, is_payload)
        try:
            self._open(page, entry.url, cap, visit, debug, f"post-{entry.ts}")
        except (LoginRequired, TemporarilyBlocked):
            raise
        except Exception as e:                          # noqa: BLE001
            logger.warning("%s: opening new post %s failed: %s", url, entry.url, e)
            return
        finally:
            cap.close()
        res.permalinks += 1
        sid = self._match_entry(visit.col, entry)
        if sid is None:
            if page_unavailable(page):
                logger.info("%s: post %s is no longer available", url, entry.url)
            else:
                logger.warning("%s: no post of %s on %s", url, ts_iso(entry.ts), entry.url)
            return
        story = X.extract_story(visit.col, sid)
        if not X.is_substantive(story):
            return
        key = story["post_key"]
        status = self.store.upsert_post(url, story, X.raw_fragments(visit.col, sid),
                                        source="permalink", page_ids=page_ids, force_raw=True)
        res.posts_seen += 1
        if status == "new":
            res.posts_new += 1
        elif status == "changed":
            res.posts_changed += 1
            logger.info("%s: post %s was edited (new version)", url, key)
        locate.add(key, story.get("url"), story.get("created_ts"))
        stop.stored += 1
        if story.get("created_ts"):
            stop.last_ts = int(story["created_ts"])
        if self.cfg.comments != "off":
            res.comments_new += self._save_comments(visit.col, key, sid, page_ids, permalink=True)
            self.store.mark_comments_fetched(key)
        self.store.commit()

    @staticmethod
    def _match_entry(col: X.Collector, entry: FeedEntry) -> str | None:
        """The post a feed entry points to, on its page. A logged-out post page
        can carry other posts too ("more from this page"); the right one has the
        entry's creation time, or failing that its permalink."""
        stories = [(sid, X.extract_story(col, sid)) for sid in col.toplevel_stories()]
        for sid, s in stories:
            if s.get("created_ts") == entry.ts:
                return sid
        want = norm_post_url(entry.url)
        for sid, s in stories:
            if want and norm_post_url(s.get("url")) == want:
                return sid
        return None

    def _process(self, visit: _Visit, sids: list[str], url: str, known: dict, page_ids: set[str],
                 now: float, stop: _StopState, res: PageResult) -> int:
        """Store the given top-level stories (in page order) and update the stop
        state. Returns how many were stored."""
        cfg = self.cfg
        stored = 0
        for sid in sids:
            if sid in visit.processed:
                continue
            visit.processed[sid] = visit.col.story_updated.get(sid, 0)
            story = X.extract_story(visit.col, sid)
            if not X.is_substantive(story):
                continue
            key = story["post_key"]
            created = story.get("created_ts") or known.get(key)
            if cfg.since and created and created < cfg.since.timestamp():
                stop.older_streak += 1
                if stop.older_streak >= 2:          # 1 may be an old pinned post
                    stop.reason = "since"
                    break
                continue
            stop.older_streak = 0
            status = self.store.upsert_post(url, story, X.raw_fragments(visit.col, sid),
                                            source="timeline", page_ids=page_ids)
            res.posts_seen += 1
            stored += 1
            if status in ("new", "changed"):
                visit.fresh.add(sid)
            if status == "new":
                res.posts_new += 1
            elif status == "changed":
                res.posts_changed += 1
                logger.info("%s: post %s was edited (new version)", url, key)
            if cfg.comments in ("feed", "permalink"):
                res.comments_new += self._save_comments(visit.col, key, sid, page_ids)
            # --- stop decisions ---
            if key in known:
                if created and created < now - cfg.refresh_window_s:
                    stop.consecutive_known += 1
            else:
                stop.consecutive_known = 0
            stop.stored += 1
            if created:
                stop.last_ts = int(created)
            if not stop.backfill and known and stop.consecutive_known >= cfg.stop_after_known:
                stop.reason = "caught_up"
                break
            if stop.stored >= cfg.max_posts:
                stop.reason = "max_posts"
                break
        self.store.commit()
        return stored

    def _refresh(self, visit: _Visit, url: str, page_ids: set[str], res: PageResult) -> None:
        """Re-store posts whose late-arriving fragments made them more complete
        (no effect on the stop logic; an enriched sighting is not a new version)."""
        for sid in visit.updated_since_stored():
            visit.processed[sid] = visit.col.story_updated.get(sid, 0)
            story = X.extract_story(visit.col, sid)
            if not X.is_substantive(story):
                continue
            # the raw copy is worth keeping again only for a post first stored in
            # this visit (its first raw lacked these parts) — not on every re-sighting
            status = self.store.upsert_post(url, story, X.raw_fragments(visit.col, sid),
                                            source="timeline", page_ids=page_ids,
                                            force_raw=sid in visit.fresh)
            if status == "changed":
                visit.fresh.add(sid)
                res.posts_changed += 1
            if self.cfg.comments in ("feed", "permalink"):
                res.comments_new += self._save_comments(visit.col, story["post_key"], sid, page_ids)
        self.store.commit()

    def _save_comments(self, col: X.Collector, post_key: str, sid: str | None,
                       page_ids: set[str], *, permalink: bool = False) -> int:
        cids = sorted(col.comment_frags, key=lambda c: col.comment_order.get(c, 0))
        comments, raws = [], {}
        several = len(col.story_toplevel) > 1
        for cid in cids:
            owner = col.comment_story.get(cid)
            if owner != sid and not (permalink and owner is None):
                continue
            if owner is None and several and X.comment_post_id(cid) not in (None, post_key):
                continue                    # a post page that shows other posts: theirs
            c = X.extract_comment(col, cid)
            if not (c.get("text") or c.get("author")):
                continue
            comments.append(c)
            raws[cid] = X.comment_raw(col, cid)
        if not comments:
            return 0
        return self.store.save_comments(post_key, comments, raws, page_ids=page_ids,
                                        top_n=self.cfg.top_comments,
                                        keep_names=self.cfg.commenter_names,
                                        author_replies=self.cfg.author_replies)

    def _permalinks(self, page, url: str, page_ids: set[str], res: PageResult,
                    debug: Path | None, relay: Relay | None = None) -> None:
        """Read the comments of the posts that need it: with the post dialog query
        when ``relay`` is given (``--comments dialog``), opening a post's own page
        for whatever that does not answer."""
        cfg = self.cfg
        # logged out, a read is a post page load: once per post (when it is found), no
        # day-old re-read — on 2026-11-29 those were 4.5 of a page's 11.7 loads
        todo = self.store.posts_needing_comments(url, time.time(), cfg.comment_recheck_after_s,
                                                 cfg.max_permalinks, max_age_s=cfg.comment_max_age_s,
                                                 reread=not self.anonymous)
        open_pages = []
        for i, row in enumerate(todo):
            if relay is None:
                open_pages.append(row)
                continue
            self.session.pause(cfg.dialog_delay, page)
            outcome = self._read_dialog(page, relay, url, row, page_ids, res, debug)
            if outcome == "ok":
                self.store.mark_comments_fetched(row["post_key"])
                self.store.commit()
                continue
            open_pages.append(row)
            if outcome == "unavailable":        # not on this page at all: browse the rest
                open_pages.extend(todo[i + 1:])
                break
        # after the queries, which need the timeline still open in the tab
        for row in open_pages:
            self.session.pause(cfg.permalink_delay, page)
            self._visit_permalink(page, url, row, page_ids, res, debug, comments=True)
            self.store.mark_comments_fetched(row["post_key"])
            self.store.commit()

    def _read_dialog(self, page, relay: Relay, url: str, row, page_ids: set[str],
                     res: PageResult, debug: Path | None) -> str:
        """One archived post's comments, and a fresh copy of it, with the query the
        site sends when the post is opened in its dialog. Returns ``ok``;
        ``fallback`` (open this post's page instead: the answer had no such post —
        it may be deleted, which only the page can tell); or ``unavailable`` (the
        query does not work here)."""
        if not row["story_id"]:
            return "fallback"
        try:
            doc_id, provided = relay.module_params(DIALOG_QUERY)
            objs, text = relay.send(DIALOG_QUERY, doc_id,
                                    {**DIALOG_VARIABLES, "storyID": row["story_id"], **provided})
        except RelayUnavailable as e:
            logger.warning("%s: comments by query failed (%s); opening the posts' pages instead",
                           url, e)
            return "unavailable"
        check_logged_in(self.session, page, url)
        if debug:
            (debug / f"dialog-{row['post_key']}.txt").write_text(text)
        visit = _Visit()
        visit.add(0, objs)
        sid = self._match_story(visit.col, row)
        if sid is None:
            logger.debug("%s: the dialog query returned no post %s; opening its page", url,
                         row["post_key"])
            return "fallback"
        self._absorb_story(visit.col, sid, url, row, page_ids, res, source="dialog", comments=True)
        res.comments_new += self._save_comments(visit.col, row["post_key"], sid, page_ids,
                                                permalink=True)
        res.permalinks += 1
        res.dialogs += 1
        return "ok"

    def _absorb_story(self, col: X.Collector, sid: str, url: str, row, page_ids: set[str],
                      res: PageResult, *, source: str, comments: bool) -> None:
        """Store the copy of an archived post that its own page / dialog gave
        (fuller than the timeline's; its raw JSON kept on the first such read)."""
        story = X.extract_story(col, sid)
        if X.is_substantive(story):
            story["post_key"] = row["post_key"]       # keep the key it was archived under
            first = row["comments_fetch_count"] == 0
            status = self.store.upsert_post(url, story, X.raw_fragments(col, sid), source=source,
                                            page_ids=page_ids, force_raw=first and comments)
            if status == "changed":
                res.posts_changed += 1
                logger.info("%s: post %s was edited (new version)", url, row["post_key"])
        self.store.mark_post_availability(row["post_key"], available=True)

    def _visit_permalink(self, page, url: str, row, page_ids: set[str], res: PageResult,
                         debug: Path | None, *, comments: bool) -> str:
        """Open one archived post's own page: refresh it (a fuller copy than the
        timeline's, stored raw on the first visit), read its comments, notice if it
        is gone. Returns ``ok`` / ``unavailable`` / ``failed``."""
        visit = _Visit()
        cap = Capture(page, is_payload)
        tag = f"post-{row['post_key']}"
        try:
            self._open(page, row["url"], cap, visit, debug, tag)
            # let the comment list load (logged out, only the HTML's comments are read)
            for i in range(2 if comments and not self.anonymous else 0):
                scroll(page)
                self.session.pause(self.cfg.settle_delay, page)
                self._drain(cap, visit, i + 1, debug, tag)
        except (LoginRequired, TemporarilyBlocked):
            raise
        except Exception as e:                          # noqa: BLE001
            logger.warning("%s: permalink %s failed: %s", url, row["url"], e)
            return "failed"
        finally:
            cap.close()
        res.permalinks += 1
        sid = self._match_story(visit.col, row)
        if sid is None and page_unavailable(page):
            logger.info("%s: post %s is no longer available (deleted or hidden)",
                        url, row["post_key"])
            self.store.mark_post_availability(row["post_key"], available=False)
            return "unavailable"
        if sid:
            self._absorb_story(visit.col, sid, url, row, page_ids, res, source="permalink",
                               comments=comments)
        if comments:
            res.comments_new += self._save_comments(visit.col, row["post_key"], sid, page_ids,
                                                    permalink=True)
        if self.cfg.screenshots:
            shot = self.paths.screenshots / row["post_key"]
            shot.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(shot / (datetime.now(timezone.utc)
                                             .strftime("%Y%m%dT%H%M%SZ") + ".png")))
        return "ok"

    # --- the history backfill (fbarchive/backfill.py runs it) ------------------------

    def backfill_page(self, page_row, run_id: int | None, until_ts: int, *,
                      max_requests: int, keep_going=lambda: True) -> PageResult:
        """One turn of the history backfill on a page, logged out: read its plugin
        feed on from where the last turn stopped (the saved cursor; from the newest
        post on the page's first turn, or when the cursor no longer answers) and
        store each post not archived yet from the feed's own markup
        (:mod:`fbarchive.feedposts`: five posts a load, no post page opened). After
        every feed page the position is saved, so a turn can end anywhere: after
        ``max_requests`` feed requests, when ``keep_going()`` says no (the exit's
        day budget, the next pass), once two posts in a row are older than
        ``until_ts``, or at the end of the feed.

        The page's own crawl state (``last_crawled_at``, ``status``…) is left
        alone: that is the daily crawl's. Posts younger than
        ``backfill_min_age_s`` are left to the daily crawl too, which opens each
        new post's page for its comments."""
        url = page_row["page_url"]
        res = PageResult()
        crawl_id = self.store.start_crawl(run_id, url, self.via)
        self._loads0 = self.pacer.loads
        try:
            self._backfill(page_row, res, until_ts, max_requests, keep_going)
        except (LoginRequired, TemporarilyBlocked) as e:
            res.status, res.error = "blocked", f"{type(e).__name__}: {e}"
            res.loads = self.pacer.loads - self._loads0
            self._finish(crawl_id, res)
            raise
        except Exception as e:                       # noqa: BLE001 — the next page still runs
            logger.exception("%s: backfill turn failed", url)
            res.status, res.error = "error", f"{type(e).__name__}: {e}"
        self.store.update_page(url, backfill_at=now_iso())
        res.loads = self.pacer.loads - self._loads0
        self._finish(crawl_id, res)
        return res

    def _backfill(self, page_row, res: PageResult, until_ts: int, max_requests: int,
                  keep_going) -> None:
        from .feedposts import parse_feed_posts, raw_of, story_for_store
        if not self.anonymous:
            raise RuntimeError("the history backfill reads the plugin feed: logged out only")
        url = page_row["page_url"]
        cfg = self.cfg
        page_ids = {i for i in (page_row["fb_id"], page_row["delegate_page_id"]) if i}
        known = self.store.known_posts(url)
        locate = _Locator(self.store.post_locators(url))
        youngest = time.time() - cfg.backfill_min_age_s
        cursor = page_row["backfill_cursor"]
        frontier = self.store.backfill_frontier(page_row)
        feed = fp = None
        if cursor:
            try:
                feed, fp = self.plugin_tab.resume(url, cursor)
            except PluginUnavailable as e:
                logger.warning("%s: the backfill's saved feed position (from %s) no longer "
                               "answers (%s); reading the feed again from the newest post",
                               url, page_row["backfill_cursor_at"], e)
                self.store.update_page(url, backfill_cursor=None, backfill_cursor_at=None)
                self.store.commit()
        if feed is None:
            try:
                feed, fp, _text = self.plugin_tab.open(url)
            except PluginUnavailable as e:
                logger.warning("%s: %s; nothing to backfill from", url, e)
                res.stop_reason = "no_plugin"
                return
        logger.info("%s: backfill from %s (%s), back to %s", url,
                    ts_iso(frontier) if frontier else "the newest post",
                    "saved position" if feed.variant == "resumed" else "the top", ts_iso(until_ts))
        older = young = 0
        tab_page = self.plugin_tab.page
        post_tab = None
        try:
            for idx in itertools.count(1):
                res.scrolls = idx
                try:
                    posts = parse_feed_posts(feed.last_text, feed.base)
                except Exception as e:                  # noqa: BLE001 — a markup Facebook changed
                    logger.warning("%s: the feed's posts could not be read (%s); opening them "
                                   "one by one", url, e)
                    posts = [{"post_key": None, "url": en.url, "created_ts": en.ts}
                             for en in fp.entries]
                for p in posts:
                    ts = p.get("created_ts")
                    if ts and ts < until_ts:
                        older += 1              # (one may be an old pinned post on top)
                        if older >= 2:
                            res.stop_reason = "until"
                            break
                        continue
                    older = 0
                    if ts and ts > youngest:
                        young += 1
                        continue                # the daily crawl's, with its comments
                    entry = FeedEntry(url=p.get("url") or "", ts=ts or 0)
                    if (p.get("post_key") and p["post_key"] in known) or locate.find(entry):
                        res.posts_seen += 1
                        continue
                    if not p.get("post_key"):
                        # no id for it in the feed's answer: its own page, as the daily crawl does
                        if post_tab is None:
                            post_tab = self.session.new_page()
                        self.session.pause(cfg.permalink_delay, post_tab)
                        stop = _StopState(backfill=True)
                        self._fetch_new_post(post_tab, url, entry, locate, page_ids, stop, res,
                                             None)
                        continue
                    status = self.store.upsert_post(url, story_for_store(p), raw_of(p),
                                                    source="plugin", page_ids=page_ids)
                    res.posts_seen += 1
                    if status == "new":
                        res.posts_new += 1
                    known[p["post_key"]] = ts
                    locate.add(p["post_key"], p.get("url"), ts)
                # where the feed now stands: its last post (the feed is newest first, but
                # for a pinned post on top) — saved with the cursor of the next five
                if fp.entries:
                    frontier = min(frontier or fp.entries[-1].ts, fp.entries[-1].ts)
                done = res.stop_reason == "until"
                self.store.update_page(url, backfill_ts=frontier,
                                       backfill_cursor=None if done else fp.cursor,
                                       backfill_cursor_at=now_iso(),
                                       backfill_end=1 if not fp.cursor and not done else 0)
                self.store.commit()
                if done:
                    break
                if not fp.cursor:
                    res.stop_reason = "end_of_timeline"
                    break
                if idx >= max_requests:
                    res.stop_reason = "step"
                    break
                if not keep_going():
                    res.stop_reason = "budget"
                    break
                self.session.pause(cfg.scroll_delay, tab_page)
                try:
                    fp, _text = feed.next(fp.cursor)
                except PluginUnavailable as e:
                    logger.warning("%s: %s; the backfill goes on from here next time", url, e)
                    res.stop_reason = "plugin_failed"
                    break
        finally:
            if post_tab is not None:
                try:
                    post_tab.close()
                except Exception:                       # noqa: BLE001
                    pass
        if cfg.media != "off":
            res.media_downloaded += download_pending(self.store, self.session.fetch,
                                                     self.paths.media, page_url=url)
        self.store.commit()
        logger.info("%s: backfill turn: %d feed page(s), %d new post(s), %d already archived, "
                    "%d younger than %g days (left to the daily crawl), %d files, %d loads (%s); "
                    "now back to %s", url, res.scrolls, res.posts_new, res.posts_seen - res.posts_new,
                    young, cfg.backfill_min_age_s / 86400, res.media_downloaded,
                    self.pacer.loads - self._loads0, res.stop_reason,
                    ts_iso(frontier) if frontier else "?")

    def verify_page(self, page_row, *, days: float, limit: int, run_id: int | None = None) -> PageResult:
        """Re-open recent archived posts one by one to notice deletions and silent
        edits the timeline crawl would miss (an edited post the timeline no longer
        reaches, a post taken down). Sets ``posts.unavailable_at`` / clears it."""
        url = page_row["page_url"]
        res = PageResult(stop_reason="verify")
        crawl_id = self.store.start_crawl(run_id, url, self.via)
        page_ids = {i for i in (page_row["fb_id"], page_row["delegate_page_id"]) if i}
        rows = self.store.posts_to_verify(url, since_ts=time.time() - days * 86400, limit=limit)
        loads0 = self.pacer.loads
        try:
            with tab(self.session) as page:
                for i, row in enumerate(rows):
                    if i:
                        self.session.pause(self.cfg.permalink_delay, page)
                    outcome = self._visit_permalink(page, url, row, page_ids, res, None,
                                                    comments=False)
                    if outcome != "failed":
                        self.store.mark_verified(row["post_key"])
                    if outcome == "unavailable":
                        res.posts_changed += 1
                    res.posts_seen += 1
                    self.store.commit()
        except (LoginRequired, TemporarilyBlocked) as e:
            res.status, res.error = "blocked", f"{type(e).__name__}: {e}"
            res.loads = self.pacer.loads - loads0
            self._finish(crawl_id, res)
            raise
        res.loads = self.pacer.loads - loads0
        self._finish(crawl_id, res)
        return res

    @staticmethod
    def _match_story(col: X.Collector, row) -> str | None:
        """The permalink page's story for the archived post."""
        for sid in col.toplevel_stories():
            if sid == row["story_id"]:
                return sid
        for sid in col.toplevel_stories():
            s = X.extract_story(col, sid)
            if s.get("post_id") and s["post_id"] == row["post_id"]:
                return sid
        tops = col.toplevel_stories()
        return tops[0] if len(tops) == 1 else None


def result_dict(res: PageResult) -> dict:
    return asdict(res)


def result_json(res: PageResult) -> str:
    return json.dumps(asdict(res), ensure_ascii=False)
