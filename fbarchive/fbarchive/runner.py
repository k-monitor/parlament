"""A run over every page, and the daemon that repeats it.

The daemon is the "automatic" part: it runs, sleeps ``interval`` (± jitter), and
runs again — or, with ``at``, runs once a day at that time, catching up at once
when it starts and no complete run happened in the last 20 hours. When Facebook asks for a login or a checkpoint it does **not** keep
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
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .browser import (BrowserSession, LoadPacer, LoginRequired, TemporarilyBlocked, Watchdog,
                      check_landing, egress, tab)
from .config import BrowserConfig, CrawlConfig, Paths
from .cookies import CookieError, account_id, expired, load_cookies, missing_required
from .crawler import Crawler, RunState, page_view_due, quiet_reason
from .media import download_pending
from .pages import read_pages_csv
from .ssh_proxy import SSHProxyError
from .store import Store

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
    now = time.time()
    out = {}
    for p in pages:
        newest, last_stop = activity.get(p["page_url"], (None, None))
        why = quiet_reason(p, newest, last_stop, now, ccfg.quiet_after_s)
        if why and not page_view_due(p["page_url"], p["last_crawled_at"], now, ccfg.quiet_every_s):
            out[p["page_url"]] = why
    return out


def run_once(paths: Paths, opts: RunOptions, bcfg: BrowserConfig, ccfg: CrawlConfig) -> dict:
    """One pass over the pages. Returns the run's totals."""
    paths.ensure()
    with run_lock(paths.lock):
        store = Store(paths.db)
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
            # the run covers every page — the quiet ones not due are covered by their
            # weekly turn — so a daemon restart does not take it for an unfinished pass
            run_id = store.start_run(opts.mode, len(pages), account_id(cookies or []))
            skipped = _not_due(store, pages, opts, ccfg, logged_out=not cookies)
            if skipped:
                logger.info("%d quiet page(s) not crawled this run (their turn is weekly): %s",
                            len(skipped), "; ".join(f"{u} ({why})" for u, why in skipped.items()))
                pages = [p for p in pages if p["page_url"] not in skipped]
            totals = dict(pages_ok=0, pages_failed=0, posts_new=0, posts_changed=0,
                          comments_new=0, media_downloaded=0)
            status, error = "ok", None
            watchdog = Watchdog(ccfg.page_timeout_s, paths.db)
            # logged out, Facebook walls off an IP that loads too fast; the pacer's waits
            # are not a hang, so they push the watchdog's deadline back
            pacer = LoadPacer(0 if cookies else ccfg.loads_per_hour, on_wait=watchdog.extend)
            state = RunState()
            if pacer.per_hour:
                logger.info("logged out: at most %.0f Facebook loads an hour", pacer.per_hour)
            sess = None
            try:
                # one tunnel for the whole run, browser restarts included
                with egress(bcfg) as launch_cfg:
                    def open_session() -> BrowserSession:
                        sess = BrowserSession(launch_cfg,
                                              paths.profile if cookies else paths.anon_profile,
                                              cookies, str(opts.cookies) if opts.cookies else None)
                        sess.__enter__()
                        if cookies and not sess.current_cookie("c_user"):
                            logger.warning("the browser has no c_user cookie after import — "
                                           "not logged in")
                        return sess

                    sess = open_session()
                    try:
                        crawler = Crawler(sess, store, paths, ccfg, pacer, state)
                        for i, p in enumerate(pages):
                            if i:
                                sess.pause(ccfg.page_delay)
                            logger.info("[%d/%d] %s (%s)", i + 1, len(pages), p["page_url"],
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
                                crawler = Crawler(sess, store, paths, ccfg, pacer, state)
                            totals["pages_ok" if res.status == "ok" else "pages_failed"] += 1
                            for k in ("posts_new", "posts_changed", "comments_new", "media_downloaded"):
                                totals[k] += getattr(res, k)
                        # images of earlier runs that failed transiently
                        if ccfg.media != "off":
                            totals["media_downloaded"] += download_pending(
                                store, sess.fetch, paths.media, limit=200)
                    finally:
                        watchdog.disarm()
                        if sess is not None:
                            sess.__exit__(None, None, None)
            except LoginRequired as e:
                status, error = "login_required", str(e)
                logger.error("Facebook wants a login/checkpoint (%s). Log in with the account "
                             "in a normal browser, clear any checkpoint, then export fresh "
                             "cookies. Stopping this run.", e)
            except TemporarilyBlocked as e:
                status, error = "blocked", str(e)
                if cookies:
                    logger.error("Facebook rate-limited the account (%s). Stopping this run.", e)
                else:
                    logger.error("Facebook is turning logged-out visitors from this IP away (%s), "
                                 "after %s. Stopping this run; the daemon waits before the next. "
                                 "If this keeps happening, lower FBARCHIVE_LOADS_PER_HOUR.",
                                 e, pacer.summary())
            except SSHProxyError as e:
                status, error = "tunnel_down", str(e)
                logger.error("SSH tunnel: %s. Not crawling without it (the session would come "
                             "from another IP). Stopping this run.", e)
            except KeyboardInterrupt:
                status, error = "interrupted", "KeyboardInterrupt"
                raise
            finally:
                totals["loads"] = pacer.loads
                totals["pages_skipped"] = len(skipped)
                if state.page_wall and error is None:
                    # a complete pass, but without page views from there on: say so
                    error = (f"page views behind a login wall from {state.page_wall_at} on "
                             f"(after {state.page_wall_after}): no page facts for those pages, "
                             f"posts read from their plugin feeds")
                store.finish_run(run_id, status, error, **totals)
            totals.update(status=status, error=error, run_id=run_id)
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

    if at is not None:
        logger.info("daily run at %s %s", at.strftime("%H:%M"), bcfg.timezone if zone else "local")
        if _daily_run_due(paths):
            logger.info("no complete run in the last 20 h — running now")
        else:
            sleep(until_next_slot())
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
