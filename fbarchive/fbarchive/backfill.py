"""The history backfill: the daemon's spare time after each pass, spent reaching
the archive back to ``FBARCHIVE_BACKFILL_UNTIL``, a little every day.

The daily pass keeps up with new posts; most pages' archives only reach back a
month or two before it began. The backfill reads further back in each page's
plugin feed, logged out, and stores the posts from the feed's own markup
(:mod:`fbarchive.feedposts`: five posts a load, no post page opened, so no
reactions by type and no comments for them).

It runs in small steps, so that the next day's pass is never in question:

* after a pass that went ok, until ``FBARCHIVE_BACKFILL_MARGIN`` (3h) — plus the
  daemon's jitter — before the next one is due;
* at most ``FBARCHIVE_BACKFILL_LOADS`` (400) Facebook loads per exit per day
  (counted from the start of the latest pass, so a restarted daemon does not get
  a fresh budget), at ``FBARCHIVE_BACKFILL_LOADS_PER_HOUR`` (40) — slower than a
  pass: on 2026-12-06 an exit was walled after 739 loads in 12 hours at 60 an
  hour, and a pass takes ~260 a day per exit;
* not through an exit the pass found walled, and an exit walled during the
  backfill stops for the day (the others go on);
* a page gets ``backfill_step`` (20) feed requests a turn, then goes back in
  line; the page whose archive reaches back least far is always next, so the
  archive grows back evenly in time across the pages. Each turn saves where it
  stopped in the feed (its cursor), and the next turn — the next day, from a
  fresh browser — goes on from there.

A page is done once its archive reaches back to the date, or its feed ends.
"""

from __future__ import annotations

import heapq
import itertools
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .browser import (BrowserSession, LoadPacer, LoginRequired, TemporarilyBlocked, Watchdog,
                      egress)
from .config import BrowserConfig, CrawlConfig, Paths
from .crawler import Crawler, RunState
from .exits import Exit
from .exits import plan as plan_exits
from .runner import RunOptions, _load_cookies, run_lock
from .ssh_proxy import SSHProxyError
from .store import SharedStore, Store, ts_iso

logger = logging.getLogger(__name__)

# a turn that ends like this leaves the page done (for this date)
DONE = ("until", "end_of_timeline", "no_plugin")
# less spare time than this before the margin: no backfill
MIN_WINDOW_S = 30 * 60


class BackfillQueue:
    """The pages to backfill, the one whose archive reaches back least far
    first. An exit takes one for a turn; unless the turn finished it, it comes
    back in with its new frontier. With none waiting but another exit on one, an
    exit waits for it: it comes back after its turn."""

    def __init__(self, items):
        self._seq = itertools.count()
        self._heap = [self._key(row, frontier) for row, frontier in items]
        heapq.heapify(self._heap)
        self._cond = threading.Condition()
        self.busy = 0
        self.stop = threading.Event()

    def _key(self, row, frontier):
        # newest frontier first; a page with nothing archived (None) before any
        return (-(frontier if frontier is not None else float("inf")), next(self._seq), row)

    def take(self):
        with self._cond:
            while not self.stop.is_set():
                if self._heap:
                    self.busy += 1
                    return heapq.heappop(self._heap)[2]
                if not self.busy:
                    break
                self._cond.wait(1.0)
            return None

    def put_back(self, row, frontier) -> None:
        with self._cond:
            heapq.heappush(self._heap, self._key(row, frontier))
            self.busy -= 1
            self._cond.notify_all()

    def done(self) -> None:
        with self._cond:
            self.busy -= 1
            self._cond.notify_all()

    def left(self) -> int:
        with self._cond:
            return len(self._heap) + self.busy


@dataclass
class _ExitTurns:
    exit: Exit
    pacer: LoadPacer
    budget: int                         # loads this exit may still spend today
    state: RunState = field(default_factory=RunState)
    status: str = "ok"
    error: str | None = None
    turns: int = 0
    pages_done: int = 0
    posts_new: int = 0
    media: int = 0
    failed: int = 0


def _turns_through(x: _ExitTurns, queue: BackfillQueue, store, paths: Paths, ccfg: CrawlConfig,
                   run_id: int, until_ts: int, deadline: float) -> None:
    """Backfill turns through one exit until its budget, the deadline, or the
    pages run out — or the exit cannot go on (walled, tunnel down)."""
    # no DB path: a hard hang must not mark the page failed for the daily crawl
    watchdog = Watchdog(ccfg.page_timeout_s, None)
    x.pacer.on_wait = watchdog.extend

    def keep_going() -> bool:
        return (not queue.stop.is_set() and time.time() < deadline
                and x.pacer.loads < x.budget)

    current = None
    try:
        with egress(x.exit.cfg) as launch_cfg:
            def open_session() -> BrowserSession:
                sess = BrowserSession(launch_cfg, x.exit.anon_profile, None, None)
                sess.__enter__()
                return sess

            sess = open_session()
            try:
                crawler = Crawler(sess, store, paths, ccfg, x.pacer, x.state, via=x.exit.name)
                while keep_going():
                    current = queue.take()
                    if current is None:
                        break
                    if not keep_going():        # (the deadline passed while it waited)
                        queue.put_back(current, store.backfill_frontier(current))
                        current = None
                        break
                    if x.turns:
                        sess.pause(ccfg.page_delay)
                    x.turns += 1
                    url = current["page_url"]
                    watchdog.arm(sess, url)
                    try:
                        res = crawler.backfill_page(current, run_id, until_ts,
                                                    max_requests=ccfg.backfill_step,
                                                    keep_going=keep_going)
                    finally:
                        hung = watchdog.disarm()
                    row = store.page(url)
                    x.posts_new += res.posts_new
                    x.media += res.media_downloaded
                    if hung or res.status != "ok" or res.stop_reason == "plugin_failed":
                        # not again today: whatever went wrong may well go wrong again
                        x.failed += 1
                        queue.done()
                    elif res.stop_reason in DONE:
                        x.pages_done += 1
                        queue.done()
                    else:
                        # same columns + the rep names the row came with are not needed again
                        queue.put_back(_with_reps(row, current), store.backfill_frontier(row))
                    current = None
                    if hung:
                        sess.close_quietly()
                        sess = open_session()
                        crawler = Crawler(sess, store, paths, ccfg, x.pacer, x.state,
                                          via=x.exit.name)
            finally:
                watchdog.disarm()
                sess.close_quietly()
    except (LoginRequired, TemporarilyBlocked) as e:
        x.status, x.error = "blocked", str(e)
        logger.error("Facebook is turning logged-out visitors from %s away (%s), after %s: no "
                     "more backfill through it today. If this keeps happening, lower "
                     "FBARCHIVE_BACKFILL_LOADS.", x.exit.name, e, x.pacer.summary())
    except SSHProxyError as e:
        x.status, x.error = "tunnel_down", str(e)
        logger.error("SSH tunnel %s: %s; no backfill through it today", x.exit.name, e)
    except Exception as e:                          # noqa: BLE001 — the other exits go on
        x.status, x.error = "error", f"{type(e).__name__}: {e}"
        logger.exception("backfill through %s failed", x.exit.name)
    finally:
        if current is not None:
            queue.done()


def _with_reps(row, old):
    """The fresh page row as a dict, keeping the rep names of the queued one."""
    d = dict(row)
    for k in ("rep_names", "rep_ids"):
        d.setdefault(k, old[k] if k in old.keys() else None)
    return d


def walled_exits(store: Store) -> set[str] | None:
    """After the latest pass: the exits the backfill should leave alone today —
    those that met a login wall in it, or stopped — or None when it should not
    run at all (no pass yet, or the pass did not go ok)."""
    last = store.last_pass()
    if last is None or last["status"] != "ok":
        return None
    error = last["error"] or ""
    out = set()
    for e in store.exits_of_run(last["id"]):
        # runner._outcome names them: "<exit> stopped (…)", "<exit>: page views behind …"
        if e["via"] and (e["blocked"] or f"{e['via']} stopped" in error
                         or f"{e['via']}: page views" in error):
            out.add(e["via"])
    if last["error"] and not out:
        # a single exit's note ("page views behind a login wall …") does not name it
        out = {e["via"] for e in store.exits_of_run(last["id"]) if e["via"]} or {"*"}
    return out


def backfill_once(paths: Paths, opts: RunOptions, bcfg: BrowserConfig, ccfg: CrawlConfig, *,
                  deadline: float, exclude: set[str] | frozenset = frozenset()) -> dict:
    """Backfill turns until ``deadline`` (unix time) or every exit's day budget
    is spent. Returns the totals (``status``: ok / blocked / … / done / off /
    budget_spent / skipped)."""
    if not ccfg.backfill_until:
        return {"status": "off"}
    until_ts = int(ccfg.backfill_until.timestamp())
    paths.ensure()
    with run_lock(paths.lock):
        store = Store(paths.db, threads=True)
        try:
            if _load_cookies(opts.cookies):
                logger.warning("the history backfill reads the plugin feed logged out; with "
                               "cookies (a logged-in crawl) it does not run")
                return {"status": "skipped"}
            def pages_left():
                items = store.backfill_pages(until_ts)
                if opts.only:
                    from .runner import _select
                    wanted = {r["page_url"] for r in _select([r for r, _ in items], opts.only,
                                                             None)}
                    items = [(r, f) for r, f in items if r["page_url"] in wanted]
                return items

            items = pages_left()
            if not items:
                logger.info("history backfill: every page's archive reaches back to %s (or its "
                            "feed ends earlier)", ccfg.backfill_until.date())
                return {"status": "done", "left": 0}
            last = store.last_pass()
            since = (last["started_at"] if last is not None else
                     (datetime.now(timezone.utc) - timedelta(days=1)).isoformat())
            used = store.backfill_loads(since)
            turns, left_out = [], 0
            for w in plan_exits(bcfg, paths, logged_in=False):
                if w.name in exclude or "*" in exclude:
                    logger.info("history backfill: not through %s today (walled or stopped in "
                                "the pass)", w.name)
                    left_out += 1
                    continue
                left = ccfg.backfill_loads - used.get(w.name, 0)
                if left <= 0:
                    logger.info("history backfill: %s has spent its %d loads for today", w.name,
                                ccfg.backfill_loads)
                    continue
                turns.append(_ExitTurns(w, LoadPacer(ccfg.backfill_loads_per_hour), left))
            if not turns:
                return {"status": "skipped" if left_out else "budget_spent", "left": len(items)}
            stop_at = datetime.fromtimestamp(deadline).astimezone()
            logger.info("history backfill back to %s: %d page(s) to go (archives reach back to "
                        "%s at the newest, %s at the oldest); until %s, at most %s loads at "
                        "%.0f/h", ccfg.backfill_until.date(), len(items),
                        _day(items[0][1]), _day(items[-1][1]), stop_at.strftime("%H:%M"),
                        " + ".join(str(t.budget) for t in turns), ccfg.backfill_loads_per_hour)
            run_id = store.start_run("backfill", len(items), None)
            queue = BackfillQueue(items)
            shared = SharedStore(store) if len(turns) > 1 else store
            interrupted = False
            try:
                if len(turns) == 1:
                    _turns_through(turns[0], queue, store, paths, ccfg, run_id, until_ts,
                                   deadline)
                else:
                    threads = [threading.Thread(
                        target=_turns_through, name=f"exit {t.exit.name}", daemon=True,
                        args=(t, queue, shared, paths, ccfg, run_id, until_ts, deadline))
                        for t in turns]
                    for t in threads:
                        t.start()
                    for t in threads:
                        t.join()
            except KeyboardInterrupt:
                interrupted = True
                queue.stop.set()
                raise
            finally:
                stopped = [t for t in turns if t.status != "ok"]
                if interrupted:
                    status, error = "interrupted", "KeyboardInterrupt"
                else:
                    status = stopped[0].status if stopped and len(stopped) == len(turns) else "ok"
                    error = "; ".join(f"{t.exit.name} stopped ({t.status}): {t.error}"
                                      for t in stopped) or None
                totals = dict(pages_ok=sum(t.turns - t.failed for t in turns),
                              pages_failed=sum(t.failed for t in turns),
                              posts_new=sum(t.posts_new for t in turns),
                              media_downloaded=sum(t.media for t in turns),
                              loads=sum(t.pacer.loads for t in turns))
                shared.finish_run(run_id, status, error, **totals)
            remaining = pages_left()
            fronts = sorted(f for _, f in remaining if f is not None)
            totals.update(status=status, error=error, run_id=run_id, left=len(remaining),
                          pages_done=sum(t.pages_done for t in turns),
                          oldest=ts_iso(fronts[0]) if fronts else None,
                          newest=ts_iso(fronts[-1]) if fronts else None)
            if len(turns) > 1:
                totals["exits"] = {t.exit.name: dict(status=t.status, loads=t.pacer.loads,
                                                     turns=t.turns) for t in turns}
            logger.info("history backfill %d finished: %s", run_id, totals)
            return totals
        finally:
            store.close()


def _day(ts) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat() if ts else "(nothing)"


def spare_time(paths: Paths, opts: RunOptions, bcfg: BrowserConfig, ccfg: CrawlConfig, *,
               next_due: float, jitter_s: float) -> dict | None:
    """The daemon's part: backfill until the margin before the next pass is due
    (``next_due``, unix time, less its jitter), if the latest pass went ok and
    there is time enough. Never raises: the daemon must go on with its passes."""
    if not ccfg.backfill_until or opts.cookies:
        return None
    deadline = next_due - jitter_s - ccfg.backfill_margin_s
    if deadline - time.time() < MIN_WINDOW_S:
        return None
    try:
        store = Store(paths.db)
        try:
            exclude = walled_exits(store)
        finally:
            store.close()
        if exclude is None:
            logger.info("history backfill: not after a pass that did not go ok")
            return None
        return backfill_once(paths, opts, bcfg, ccfg, deadline=deadline, exclude=exclude)
    except Exception:                               # noqa: BLE001 — keep the daemon alive
        logger.exception("history backfill failed")
        return {"status": "error"}
