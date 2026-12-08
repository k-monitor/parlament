"""A run over every page, and the daemon that repeats it.

Logged out, a run can crawl through several exits at once (``FBARCHIVE_EXTRA_SSH_HOSTS``,
see :mod:`fbarchive.exits`): one browser per exit, each in a thread of its own with
its own load cap and login-wall state, taking the next page from one queue. An
exit that is walled, or whose tunnel is down, drops out of the run and its page
goes to the others; the run is ``ok`` as long as every page got crawled.

The daemon is the "automatic" part: it runs, sleeps ``interval`` (± jitter), and
runs again — or, with ``at``, runs once a day at that time, catching up at once
when it starts and no complete run happened in the last 20 hours. With
``FBARCHIVE_BACKFILL_UNTIL`` set, the time between a pass that went ok and the
next is first spent on the history backfill (:mod:`fbarchive.backfill`), up to a
margin before the next pass. When Facebook asks for a login or a checkpoint it does **not** keep
retrying — that is exactly how an account gets locked — it waits
``login_backoff`` and logs, loudly, that the cookies need refreshing. A
"temporarily blocked" answer — logged out: a login wall — doubles the wait, up
to a day.
"""

from __future__ import annotations

import json
import logging
import os
import random
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from datetime import time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .browser import (BrowserSession, LoadPacer, LoginRequired, TemporarilyBlocked, Watchdog,
                      check_landing, egress, tab)
from .config import BrowserConfig, CrawlConfig, Paths
from .cookies import CookieError, account_id, expired, load_cookies, missing_required
from .crawler import Crawler, RunState, page_view_due, quiet_reason
from .exits import Exit
from .exits import plan as plan_exits
from .media import download_pending
from .pages import read_pages_csv
from .ssh_proxy import SSHProxyError
from .store import SharedStore, Store

try:
    import fcntl
except ImportError:                     # pragma: no cover
    fcntl = None

logger = logging.getLogger(__name__)


class LockBusy(RuntimeError):
    pass


@contextmanager
def run_lock(path: Path):
    """flock on the data dir, so the daemon and a manual run never overlap
    (both would drive the same browser profile)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")
    try:
        if fcntl is not None:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise LockBusy(f"another fbarchive run holds {path}") from None
        fh.seek(0)
        fh.truncate()
        fh.write(json.dumps({"pid": os.getpid(), "started": time.time()}))
        fh.flush()
        yield
    finally:
        try:
            fh.seek(0)
            fh.truncate()
        except OSError:
            pass
        fh.close()


@dataclass
class RunOptions:
    pages_csv: Path | None
    cookies: Path | None
    only: list[str] | None = None
    mode: str = "run"               # run | verify
    verify_days: float = 14
    verify_limit: int = 30


def _load_cookies(path: Path | None) -> list[dict] | None:
    if not path:
        logger.info("no cookies (--cookies / FBARCHIVE_COOKIES): crawling logged out — posts are "
                    "found in each page's Page Plugin feed and read from their own pages; no "
                    "GraphQL, no account")
        return None
    cookies = load_cookies(path)
    missing = missing_required(cookies)
    if missing:
        logger.warning("cookie file has no %s cookie — it will probably not be logged in",
                       " / ".join(missing))
    gone = expired(cookies)
    if gone:
        logger.warning("cookie(s) %s in %s have expired", ", ".join(gone), path)
    return cookies


def _select(pages, only: list[str] | None, max_pages: int | None):
    if only:
        wanted = {o.strip().lower() for o in only}
        pages = [p for p in pages
                 if p["page_url"].lower() in wanted
                 or any(w in (p["page_url"] or "").lower() for w in wanted if len(w) > 3)
                 or any(r.strip().lower() in wanted for r in (p["rep_ids"] or "").split(","))
                 or any(r.strip().lower() in wanted for r in (p["rep_names"] or "").split(","))]
    if max_pages:
        pages = pages[:max_pages]
    return pages


def _not_due(store: Store, pages, opts: RunOptions, ccfg: CrawlConfig,
             logged_out: bool) -> dict[str, str]:
    """Logged out, the quiet pages whose weekly turn this run is not (url → why
    quiet). Never with ``--only`` (asked for by name) or a backfill."""
    if (not logged_out or opts.mode != "run" or opts.only or not ccfg.quiet_every_s
            or ccfg.backfill or ccfg.before is not None or ccfg.before_auto):
        return {}
    activity = store.page_activity()
    fed = store.pages_with_feed()
    now = time.time()
    out = {}
    for p in pages:
        newest, last_stop = activity.get(p["page_url"], (None, None))
        why = quiet_reason(p, newest, last_stop, now, ccfg.quiet_after_s,
                           had_feed=p["page_url"] in fed)
        if why and not page_view_due(p["page_url"], p["last_crawled_at"], now, ccfg.quiet_every_s):
            out[p["page_url"]] = why
    return out


COUNTS = ("pages_ok", "pages_failed", "posts_new", "posts_changed", "comments_new",
          "media_downloaded")
# pages left over when every exit has stopped: the run's status is the most
# serious reason one stopped for
_STOP_RANK = ("login_required", "blocked", "tunnel_down", "error")


class PageQueue:
    """A run's pages, least recently crawled first, handed out one at a time to
    whichever exit is free next. The page an exit stops on (walled, its tunnel
    gone) goes back to the front, for another exit."""

    def __init__(self, pages, crawlers: int):
        self._pages = deque(pages)
        self._cond = threading.Condition()
        self.total = len(self._pages)
        self.handed = 0
        self.busy = 0                   # pages handed out and not done or given back yet
        self.crawling = crawlers
        self.stop = threading.Event()

    def take(self):
        """``(page, its number in the run)``, or ``(None, 0)`` once none is left.
        With none waiting but another exit still on one, it waits: that page comes
        back if its exit is walled, and this exit then crawls it."""
        with self._cond:
            while not self.stop.is_set():
                if self._pages:
                    self.handed += 1
                    self.busy += 1
                    return self._pages.popleft(), self.handed
                if not self.busy:
                    break
                self._cond.wait(1.0)
            return None, 0

    def done(self) -> None:
        """The page last taken is crawled (however it went)."""
        with self._cond:
            self.busy -= 1
            self._cond.notify_all()

    def give_back(self, page) -> None:
        with self._cond:
            self._pages.appendleft(page)
            self.handed -= 1
            self.busy -= 1
            self._cond.notify_all()

    def left(self) -> int:
        with self._cond:
            return len(self._pages)

    def leave(self) -> bool:
        """An exit stops crawling; True for the last one."""
        with self._cond:
            self.crawling -= 1
            return self.crawling == 0


@dataclass
class _ExitRun:
    """One exit's share of a run, and how it ended."""
    exit: Exit
    pacer: LoadPacer
    state: RunState = field(default_factory=RunState)
    status: str = "ok"
    error: str | None = None
    counts: dict = field(default_factory=lambda: dict.fromkeys(COUNTS, 0))


def _crawl_through(x: _ExitRun, queue: PageQueue, store, paths: Paths, opts: RunOptions,
                   ccfg: CrawlConfig, cookies: list[dict] | None, run_id: int,
                   alone: bool) -> None:
    """Crawl pages from ``queue`` through one exit until none is left, or until
    this exit cannot go on — then the page it was on goes back to the queue. How
    it ended is left in ``x``."""
    watchdog = Watchdog(ccfg.page_timeout_s, paths.db)
    # logged out, Facebook walls off an IP that loads too fast; the pacer's waits
    # are not a hang, so they push the watchdog's deadline back
    x.pacer.on_wait = watchdog.extend
    current = None
    left = False
    try:
        # one tunnel for the exit's whole share, browser restarts included
        with egress(x.exit.cfg) as launch_cfg:
            profile = paths.profile if cookies else x.exit.anon_profile

            def open_session() -> BrowserSession:
                sess = BrowserSession(launch_cfg, profile, cookies,
                                      str(opts.cookies) if opts.cookies else None)
                sess.__enter__()
                if cookies and not sess.current_cookie("c_user"):
                    logger.warning("the browser has no c_user cookie after import — "
                                   "not logged in")
                return sess

            sess = open_session()
            try:
                crawler = Crawler(sess, store, paths, ccfg, x.pacer, x.state, via=x.exit.name)
                crawled = 0
                while True:
                    current, i = queue.take()
                    if current is None:
                        break
                    if crawled:
                        sess.pause(ccfg.page_delay)
                    crawled += 1
                    p = current
                    logger.info("[%d/%d] %s (%s)", i, queue.total, p["page_url"],
                                p["rep_names"] or "?")
                    watchdog.arm(sess, p["page_url"])
                    try:
                        if opts.mode == "verify":
                            res = crawler.verify_page(p, days=opts.verify_days,
                                                      limit=opts.verify_limit, run_id=run_id)
                        else:
                            res = crawler.crawl_page(p, run_id)
                    finally:
                        hung = watchdog.disarm()
                    current = None
                    queue.done()
                    if hung:
                        # whatever it was waiting on, the browser is gone: note why,
                        # start a fresh one and carry on with the next page
                        res.status = "error"
                        store.update_page(p["page_url"], status="error", last_error=(
                            f"timed out after {ccfg.page_timeout_s / 60:.0f} min; "
                            f"browser restarted ({res.error or 'no error'})"))
                        store.commit()
                        sess.close_quietly()
                        sess = open_session()
                        crawler = Crawler(sess, store, paths, ccfg, x.pacer, x.state,
                                          via=x.exit.name)
                    x.counts["pages_ok" if res.status == "ok" else "pages_failed"] += 1
                    for k in ("posts_new", "posts_changed", "comments_new", "media_downloaded"):
                        x.counts[k] += getattr(res, k)
                left = True
                if queue.leave() and ccfg.media != "off":
                    # images of earlier runs that failed transiently: once, by the
                    # last exit still crawling (the others' pages are done by then)
                    x.counts["media_downloaded"] += download_pending(
                        store, sess.fetch, paths.media, limit=200)
            finally:
                watchdog.disarm()
                sess.close_quietly()
    except LoginRequired as e:
        x.status, x.error = "login_required", str(e)
        logger.error("Facebook wants a login/checkpoint (%s). Log in with the account "
                     "in a normal browser, clear any checkpoint, then export fresh "
                     "cookies. Stopping this run.", e)
    except TemporarilyBlocked as e:
        x.status, x.error = "blocked", str(e)
        if cookies:
            logger.error("Facebook rate-limited the account (%s). Stopping this run.", e)
        else:
            logger.error("Facebook is turning logged-out visitors from this IP away (%s), "
                         "after %s. %s If this keeps happening, lower "
                         "FBARCHIVE_LOADS_PER_HOUR.", e, x.pacer.summary(),
                         "Stopping this run; the daemon waits before the next." if alone else
                         "No more pages through this exit in this run; the others go on.")
    except SSHProxyError as e:
        x.status, x.error = "tunnel_down", str(e)
        logger.error("SSH tunnel: %s. Not crawling without it (the session would come "
                     "from another IP). %s", e,
                     "Stopping this run." if alone else "The other exits go on.")
    except Exception as e:                          # noqa: BLE001 — the other exits go on
        x.status, x.error = "error", f"{type(e).__name__}: {e}"
        logger.exception("crawling through %s failed", x.exit.name)
    finally:
        if current is not None:
            queue.give_back(current)
        if not left:
            queue.leave()


def _outcome(runs: list[_ExitRun], queue: PageQueue) -> tuple[str, str | None]:
    """The run's status and error, from its exits'. Pages left over: the most
    serious reason an exit stopped for. None left: ``ok`` — every page was
    crawled, through the exits that went on — noting those that stopped."""
    stopped = [x for x in runs if x.status != "ok"]
    status = (min((x.status for x in stopped), key=_STOP_RANK.index)
              if stopped and queue.left() else "ok")
    if len(runs) == 1:
        x = runs[0]
        if x.error:
            return status, x.error
        if x.state.page_wall:
            # a complete pass, but without page views from there on: say so
            return status, (f"page views behind a login wall from {x.state.page_wall_at} on "
                            f"(after {x.state.page_wall_after}): no page facts for those pages, "
                            f"posts read from their plugin feeds")
        return status, None
    notes = [f"{x.exit.name} stopped ({x.status}): {x.error}" for x in stopped]
    notes += [f"{x.exit.name}: page views behind a login wall from {x.state.page_wall_at} on "
              f"(after {x.state.page_wall_after})" for x in runs if x.state.page_wall]
    return status, "; ".join(notes) or None


def run_once(paths: Paths, opts: RunOptions, bcfg: BrowserConfig, ccfg: CrawlConfig) -> dict:
    """One pass over the pages. Returns the run's totals."""
    paths.ensure()
    with run_lock(paths.lock):
        # several exits share the connection (SharedStore)
        store = Store(paths.db, threads=True)
        try:
            if opts.pages_csv:
                entries = read_pages_csv(opts.pages_csv)
                synced = store.sync_pages(entries)
                logger.info("pages CSV: %d pages (%d no longer listed)", synced["pages"],
                            synced["deactivated"])
            pages = _select(store.active_pages(), opts.only, ccfg.max_pages)
            if not pages:
                logger.warning("no pages to crawl")
                return {"status": "empty"}
            cookies = _load_cookies(opts.cookies)
            ways = plan_exits(bcfg, paths, logged_in=bool(cookies))
            # the run covers every page — the quiet ones not due are covered by their
            # weekly turn — so a daemon restart does not take it for an unfinished pass
            run_id = store.start_run(opts.mode, len(pages), account_id(cookies or []))
            skipped = _not_due(store, pages, opts, ccfg, logged_out=not cookies)
            if skipped:
                logger.info("%d quiet page(s) not crawled this run (their turn is weekly): %s",
                            len(skipped), "; ".join(f"{u} ({why})" for u, why in skipped.items()))
                pages = [p for p in pages if p["page_url"] not in skipped]
            # each exit is an IP of its own: its own load cap, its own login wall
            runs = [_ExitRun(w, LoadPacer(0 if cookies else ccfg.loads_per_hour)) for w in ways]
            queue = PageQueue(pages, len(runs))
            if runs[0].pacer.per_hour:
                logger.info("logged out: at most %.0f Facebook loads an hour%s",
                            runs[0].pacer.per_hour,
                            f" through each of {len(runs)} exits" if len(runs) > 1 else "")
            if len(runs) > 1:
                logger.info("crawling through %d exits at once: %s", len(runs),
                            ", ".join(x.exit.name for x in runs))
            shared = SharedStore(store) if len(runs) > 1 else store
            interrupted = False
            try:
                if len(runs) == 1:
                    _crawl_through(runs[0], queue, store, paths, opts, ccfg, cookies, run_id,
                                   alone=True)
                else:
                    threads = [threading.Thread(
                        target=_crawl_through, name=f"exit {x.exit.name}", daemon=True,
                        args=(x, queue, shared, paths, opts, ccfg, cookies, run_id, False))
                        for x in runs]
                    for t in threads:
                        t.start()
                    for t in threads:
                        t.join()
            except KeyboardInterrupt:
                interrupted = True
                queue.stop.set()
                raise
            finally:
                status, error = (("interrupted", "KeyboardInterrupt") if interrupted
                                 else _outcome(runs, queue))
                totals = {k: sum(x.counts[k] for x in runs) for k in COUNTS}
                totals["loads"] = sum(x.pacer.loads for x in runs)
                totals["pages_skipped"] = len(skipped)
                shared.finish_run(run_id, status, error, **totals)
            totals.update(status=status, error=error, run_id=run_id)
            if len(runs) > 1:
                totals["exits"] = {x.exit.name: dict(status=x.status, loads=x.pacer.loads,
                                                     pages_ok=x.counts["pages_ok"],
                                                     pages_failed=x.counts["pages_failed"])
                                   for x in runs}
            logger.info("run %d finished: %s", run_id, totals)
            return totals
        finally:
            store.close()


def next_daily(now: datetime, at: dtime) -> datetime:
    """The first ``at`` o'clock strictly after ``now`` (aware; in ``now``'s zone)."""
    slot = now.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
    if slot <= now:
        slot = (now + timedelta(days=1)).replace(hour=at.hour, minute=at.minute,
                                                 second=0, microsecond=0)
    return slot


def _zone(name: str | None):
    try:
        return ZoneInfo(name) if name else None
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning("unknown time zone %r — the daily run follows the system clock", name)
        return None


def _now(zone) -> datetime:
    return datetime.now(zone) if zone else datetime.now().astimezone()


def _daily_run_due(paths: Paths, within_s: float = 20 * 3600) -> bool:
    """No pass over every page has finished ok, started in the last ``within_s``:
    a daemon (re)started after a missed or killed run catches up at once."""
    if not paths.db.exists():
        return True
    store = Store(paths.db)
    try:
        last = store.last_full_run()
    finally:
        store.close()
    if last is None:
        return True
    started = datetime.fromisoformat(last["started_at"]).timestamp()
    return time.time() - started > within_s


def daemon(paths: Paths, opts: RunOptions, bcfg: BrowserConfig, ccfg: CrawlConfig, *,
           interval_s: float, jitter_s: float, login_backoff_s: float = 6 * 3600,
           at: dtime | None = None) -> None:
    """Run forever: every ``interval_s``, or — with ``at`` — once a day at that
    time (in the browser's time zone, ``FBARCHIVE_TIMEZONE``), both ± ``jitter_s``."""
    zone = _zone(bcfg.timezone) if at is not None else None

    def until_next_slot() -> float:
        slot = next_daily(_now(zone), at)
        return slot.timestamp() - time.time()

    def sleep(wait: float) -> None:
        wait = max(60.0, wait + random.uniform(-jitter_s, jitter_s))
        when = datetime.fromtimestamp(time.time() + wait, zone)
        logger.info("next run at %s (in %.0f min)", when.strftime("%Y-%m-%d %H:%M"), wait / 60)
        time.sleep(wait)

    def spare_time(wait: float) -> float:
        """Before sleeping ``wait``: the history backfill (FBARCHIVE_BACKFILL_UNTIL)
        until its margin before the next run. Returns what is left of the wait."""
        from .backfill import spare_time as backfill
        started = time.time()
        backfill(paths, opts, bcfg, ccfg, next_due=started + wait, jitter_s=jitter_s)
        return until_next_slot() if at is not None else wait - (time.time() - started)

    if at is not None:
        logger.info("daily run at %s %s", at.strftime("%H:%M"), bcfg.timezone if zone else "local")
        if _daily_run_due(paths):
            logger.info("no complete run in the last 20 h — running now")
        else:
            sleep(spare_time(until_next_slot()))
    blocked_backoff = interval_s
    while True:
        try:
            result = run_once(paths, opts, bcfg, ccfg)
        except LockBusy as e:
            logger.warning("%s — skipping this round", e)
            result = {"status": "busy"}
        except CookieError as e:
            logger.error("cookies: %s", e)
            result = {"status": "login_required"}
        except Exception:                           # noqa: BLE001 — keep the daemon alive
            logger.exception("run failed")
            result = {"status": "error"}
        status = result.get("status")
        if status == "login_required":
            wait = login_backoff_s
        elif status == "blocked":
            blocked_backoff = min(blocked_backoff * 2, 86400)
            wait = blocked_backoff
        elif status == "tunnel_down":
            # nothing was crawled: try again within the hour rather than lose a day
            wait = min(3600.0, interval_s if at is None else until_next_slot())
        else:
            blocked_backoff = interval_s
            wait = interval_s if at is None else until_next_slot()
            if status == "ok":
                wait = spare_time(wait)
        sleep(wait)


def check_login(paths: Paths, cookies_path: Path | None, bcfg: BrowserConfig) -> dict:
    """Open facebook.com with the cookies and report whether it is logged in."""
    paths.ensure()
    cookies = _load_cookies(cookies_path)
    if not cookies:
        return {"logged_in": False, "mode": "logged_out",
                "note": "no cookies given: runs crawl logged out, which needs none"}
    with run_lock(paths.lock), egress(bcfg) as launch_cfg:
        with BrowserSession(launch_cfg, paths.profile, cookies,
                            str(cookies_path) if cookies_path else None) as sess:
            with tab(sess) as page:
                page.goto("https://www.facebook.com/", wait_until="domcontentloaded")
                out = {"url": page.url, "c_user": sess.current_cookie("c_user")}
                try:
                    check_landing(page, "https://www.facebook.com/")
                    has_login_form = page.locator('input[name="email"]').count() > 0
                    out["logged_in"] = bool(out["c_user"]) and not has_login_form
                except (LoginRequired, TemporarilyBlocked) as e:
                    out["logged_in"] = False
                    out["error"] = f"{type(e).__name__}: {e}"
                return out
