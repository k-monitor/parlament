"""Command line.

    # one pass over every page in the CSV (what the daemon does on a schedule)
    python -m fbarchive run --pages pages.csv --cookies cookies.txt

    # forever: a pass every 6 hours (± 30 min)
    python -m fbarchive daemon --interval 6h --pages pages.csv --cookies cookies.txt

    # forever: one pass a day at 04:00 Budapest time (± 30 min) — what docker-compose.yml runs
    python -m fbarchive daemon --at 04:00 --comments dialog --pages pages.csv --cookies cookies.txt

    # first-time deep crawl of one page, back to the start of the year
    python -m fbarchive run --only https://www.facebook.com/somepage --backfill --since 2026-01-01 --max-posts 2000 --max-scrolls 400

    # continue every page's history from where the archive ends, by query, 300 posts at a time
    python -m fbarchive run --before auto --since 2026-01-01 --max-posts 300 --max-scrolls 120

    # re-open the last two weeks' posts to catch deletions and edits
    python -m fbarchive verify --days 14

    # logged out: reach every page's archive back to April, two hours of it now (the
    # daemon does this by itself after each pass once FBARCHIVE_BACKFILL_UNTIL is set)
    python -m fbarchive backfill --backfill-until 2026-04-01 --for 2h

    python -m fbarchive check-login --cookies cookies.txt
    python -m fbarchive status
    python -m fbarchive export --format jsonl --out posts.jsonl
    python -m fbarchive reparse            # re-derive posts from the stored raw JSON

    # web UI for searching / filtering the archive (http://localhost:8090/)
    python -m fbarchive serve
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .config import (BrowserConfig, CrawlConfig, Paths, env, parse_clock, parse_date,
                     parse_duration, parse_range)
from .cookies import CookieError

logger = logging.getLogger("fbarchive")

COMMENT_MODES = ("off", "feed", "permalink", "dialog")


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--data", default=env("FBARCHIVE_DATA_DIR", "./fbdata"),
                   help="data directory (DB, media, browser profile) [FBARCHIVE_DATA_DIR]")
    p.add_argument("-v", "--verbose", action="store_true")


def _browser(p: argparse.ArgumentParser) -> None:
    p.add_argument("--cookies", default=env("FBARCHIVE_COOKIES"),
                   help="cookie export of a Facebook account: cookies.txt, Cookie-Editor JSON, "
                        "Playwright storage state, or a one-line Cookie header. Without it the "
                        "crawl is logged out: posts are found in each page's Page Plugin feed "
                        "and read from their own pages [FBARCHIVE_COOKIES]")
    p.add_argument("--headful", action="store_true", help="show the browser window")
    p.add_argument("--chromium", default=env("FBARCHIVE_CHROMIUM"),
                   help="path of a Chromium binary to use [FBARCHIVE_CHROMIUM]")
    p.add_argument("--proxy", default=env("FBARCHIVE_PROXY"), help="[FBARCHIVE_PROXY]")
    p.add_argument("--extra-ssh-hosts", default=env("FBARCHIVE_EXTRA_SSH_HOSTS"),
                   metavar="[USER@]HOST[:PORT][=KEYFILE],...",
                   help="logged out: more SSH hosts to crawl through at the same time, one "
                        "browser and one --loads-per-hour each; user, port and key default to "
                        "PARLAMONITOR_SSH_*. The main route (PARLAMONITOR_SSH_HOST, or direct) "
                        "is always one of the exits [FBARCHIVE_EXTRA_SSH_HOSTS]")


def _crawl(p: argparse.ArgumentParser) -> None:
    p.add_argument("--pages", default=env("FBARCHIVE_PAGES", "./pages.csv"),
                   help="representatives ↔ Facebook pages CSV [FBARCHIVE_PAGES]")
    p.add_argument("--only", action="append",
                   help="crawl only these pages (URL, part of a URL, rep id or rep name); repeatable")
    p.add_argument("--max-pages", type=int, help="stop after this many pages")
    g = p.add_argument_group("timeline depth")
    g.add_argument("--max-posts", type=int, default=60, help="posts per page per run (default 60)")
    g.add_argument("--max-scrolls", type=int, default=40)
    g.add_argument("--stop-after-known", type=int, default=None,
                   help="stop after this many already-archived posts in a row (default 4 logged "
                        "in; 2 logged out, where the plugin feed is strictly newest first)")
    g.add_argument("--refresh-window", default="3d",
                   help="re-snapshot engagement of posts younger than this (default 3d)")
    g.add_argument("--since", help="never archive posts older than this date (YYYY-MM-DD)")
    g.add_argument("--backfill", action="store_true",
                   help="keep scrolling past already-archived posts (deep crawl; combine with "
                        "--since / --max-posts / --max-scrolls)")
    g.add_argument("--before", metavar="DATE|auto",
                   help="start the timeline at this date (YYYY-MM-DD) instead of the newest post, "
                        "paging it with the timeline's own query rather than scrolling; 'auto' = "
                        "just before the oldest post archived so far, i.e. resume a backfill. "
                        "Implies --backfill; --max-scrolls counts query pages (3 posts each). "
                        "Logged out: a backfill through the plugin feed from the top, posts "
                        "newer than DATE skipped")
    g = p.add_argument_group("comments")
    g.add_argument("--comments", choices=COMMENT_MODES,
                   default=env("FBARCHIVE_COMMENTS", "permalink"),
                   help="[FBARCHIVE_COMMENTS] off; feed = only what the timeline shows; "
                        "permalink (default) = open "
                        "each post's page to read its comments, once it is a day old (and early "
                        "too, unless it has no comments yet or the timeline already showed the "
                        "page's own); dialog = the same posts, read with the one query the site "
                        "sends for a post's dialog (~1 s instead of ~20 s per post; a post's page "
                        "is still opened when the query does not answer). Logged out, dialog "
                        "means permalink")
    g.add_argument("--comments-max-age", default="7d",
                   help="do not read the comments of posts older than this (default 7d; 0 = no "
                        "limit, e.g. to read a backfill's history)")
    _comment_policy(g)
    g.add_argument("--no-commenter-names", action="store_true",
                   help="do not store names/ids of commenters other than the page itself")
    g.add_argument("--max-permalinks", type=int, default=25,
                   help="posts whose comments are read, per page per run (default 25)")
    g = p.add_argument_group("media")
    g.add_argument("--media", choices=["off", "images", "all"], default="images",
                   help="images (default): photos, thumbnails, link previews; all: + videos (yt-dlp)")
    g.add_argument("--video-max-mb", type=int, default=500)
    g.add_argument("--screenshots", action="store_true",
                   help="screenshot each post's page when it is opened")
    g = p.add_argument_group("politeness")
    g.add_argument("--page-delay", default="10-30", help="pause between pages, seconds (default 10-30)")
    g.add_argument("--scroll-delay", default="2.5-5", help="pause between scrolls (default 2.5-5)")
    g.add_argument("--loads-per-hour", type=float,
                   default=float(env("FBARCHIVE_LOADS_PER_HOUR", "60") or 60),
                   help="logged out: load at most this many Facebook pages / feed requests an "
                        "hour, on average (default 60, FBARCHIVE_LOADS_PER_HOUR; 0 = no cap). "
                        "Facebook walls off an IP that loads much faster, for hours")
    g.add_argument("--page-view-every", default=env("FBARCHIVE_PAGE_VIEW_EVERY", "7d") or "7d",
                   help="logged out: open a page's own view — its follower count, pictures, "
                        "name — this often (default 7d, FBARCHIVE_PAGE_VIEW_EVERY; 0 = every "
                        "run), on a weekday of its own. Its posts are read every run regardless. "
                        "Page views are what Facebook walls off first")
    g.add_argument("--quiet-every", default=env("FBARCHIVE_QUIET_EVERY", "7d") or "7d",
                   help="logged out: crawl quiet pages — not available, no plugin feed, or no "
                        "post for 14 days — only this often (default 7d, FBARCHIVE_QUIET_EVERY; "
                        "0 = every run), on their page-view day. Not with --only / a backfill")
    g = p.add_argument_group("history backfill (logged out; the daemon's spare time after each pass)")
    g.add_argument("--backfill-until", default=env("FBARCHIVE_BACKFILL_UNTIL"), metavar="DATE",
                   help="reach every page's archive back to this date (YYYY-MM-DD), a little a "
                        "day after each pass, reading posts straight from the plugin feed (5 a "
                        "load; no comments, likes instead of reactions by type). Unset: no "
                        "backfill [FBARCHIVE_BACKFILL_UNTIL]")
    g.add_argument("--backfill-loads", type=int,
                   default=int(env("FBARCHIVE_BACKFILL_LOADS", "400") or 400),
                   help="Facebook loads per exit per day for it (default 400) "
                        "[FBARCHIVE_BACKFILL_LOADS]")
    g.add_argument("--backfill-loads-per-hour", type=float,
                   default=float(env("FBARCHIVE_BACKFILL_LOADS_PER_HOUR", "40") or 40),
                   help="its pace, per exit (default 40) [FBARCHIVE_BACKFILL_LOADS_PER_HOUR]")
    g.add_argument("--backfill-margin", default=env("FBARCHIVE_BACKFILL_MARGIN", "3h") or "3h",
                   help="stop this long before the next pass is due (default 3h) "
                        "[FBARCHIVE_BACKFILL_MARGIN]")
    g.add_argument("--backfill-step", type=int, default=20,
                   help="feed requests (5 posts each) per page per turn, before the next page "
                        "(default 20)")
    g = p.add_argument_group("other")
    g.add_argument("--page-timeout", default="30m",
                   help="restart the browser and move on when one page takes longer than this "
                        "(default 30m; 0 = never)")
    g.add_argument("--debug", action="store_true",
                   help="dump every payload and screenshots under <data>/debug/ (for fixing the "
                        "parser when Facebook changes)")


def _comment_policy(g) -> None:
    g.add_argument("--top-comments", type=int, default=0,
                   help="other people's top-level comments kept per post (default 0: only the "
                        "page's own comments are kept)")
    g.add_argument("--author-replies", action="store_true",
                   help="also keep the page's replies inside comment threads, and the comment "
                        "each one answers (default: only its top-level comments)")


def _crawl_config(a) -> CrawlConfig:
    if a.comments not in COMMENT_MODES:         # argparse does not check an env default
        raise SystemExit(f"--comments / FBARCHIVE_COMMENTS: {a.comments!r} is not one of "
                         f"{', '.join(COMMENT_MODES)}")
    return CrawlConfig(
        max_posts=a.max_posts, max_scrolls=a.max_scrolls, stop_after_known=a.stop_after_known,
        refresh_window_s=parse_duration(a.refresh_window), since=parse_date(a.since),
        backfill=a.backfill, before=None if (a.before or "auto") == "auto" else parse_date(a.before),
        before_auto=a.before == "auto", comments=a.comments, top_comments=a.top_comments,
        author_replies=a.author_replies, comment_max_age_s=parse_duration(a.comments_max_age),
        commenter_names=not a.no_commenter_names, max_permalinks=a.max_permalinks,
        media=a.media, video_max_mb=a.video_max_mb,
        screenshots=a.screenshots, page_delay=parse_range(a.page_delay),
        scroll_delay=parse_range(a.scroll_delay), max_pages=a.max_pages, debug=a.debug,
        page_timeout_s=parse_duration(a.page_timeout), loads_per_hour=a.loads_per_hour,
        page_view_every_s=parse_duration(a.page_view_every),
        quiet_every_s=parse_duration(a.quiet_every),
        backfill_until=parse_date(a.backfill_until), backfill_loads=a.backfill_loads,
        backfill_loads_per_hour=a.backfill_loads_per_hour,
        backfill_margin_s=parse_duration(a.backfill_margin), backfill_step=a.backfill_step)


def _browser_config(a) -> BrowserConfig:
    cfg = BrowserConfig.from_env()
    if getattr(a, "headful", False):
        cfg.headless = False
    cfg.chromium = a.chromium or cfg.chromium
    cfg.proxy = a.proxy or cfg.proxy
    if getattr(a, "extra_ssh_hosts", None) is not None:
        cfg.ssh_extra = a.extra_ssh_hosts or None
    if cfg.ssh_extra:
        from .exits import parse_hosts
        try:
            parse_hosts(cfg.ssh_extra)
        except ValueError as e:
            raise SystemExit(str(e)) from None
    return cfg


def _run_options(a, mode: str = "run"):
    from .runner import RunOptions
    pages = Path(a.pages) if getattr(a, "pages", None) else None
    if pages and not pages.exists():
        raise SystemExit(f"pages CSV not found: {pages} (use --pages or FBARCHIVE_PAGES)")
    return RunOptions(pages_csv=pages, cookies=Path(a.cookies) if a.cookies else None,
                      only=a.only, mode=mode,
                      verify_days=getattr(a, "days", 14), verify_limit=getattr(a, "limit", 30))


def cmd_run(a) -> int:
    from .runner import run_once
    res = run_once(Paths(Path(a.data)), _run_options(a), _browser_config(a), _crawl_config(a))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("status") in ("ok", "empty") else 2


def cmd_verify(a) -> int:
    from .runner import run_once
    res = run_once(Paths(Path(a.data)), _run_options(a, "verify"), _browser_config(a),
                   _crawl_config(a))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("status") in ("ok", "empty") else 2


def cmd_daemon(a) -> int:
    from .runner import daemon
    try:
        at = parse_clock(a.at)
    except ValueError as e:
        raise SystemExit(f"--at / FBARCHIVE_AT: {e}") from None
    daemon(Paths(Path(a.data)), _run_options(a), _browser_config(a), _crawl_config(a),
           interval_s=parse_duration(a.interval), jitter_s=parse_duration(a.jitter),
           login_backoff_s=parse_duration(a.login_backoff), at=at)
    return 0


def cmd_backfill(a) -> int:
    import time
    from .backfill import backfill_once
    ccfg = _crawl_config(a)
    if not ccfg.backfill_until:
        raise SystemExit("backfill: give the date to reach back to (--backfill-until YYYY-MM-DD "
                         "or FBARCHIVE_BACKFILL_UNTIL)")
    res = backfill_once(Paths(Path(a.data)), _run_options(a), _browser_config(a), ccfg,
                        deadline=time.time() + parse_duration(getattr(a, "for")))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("status") in ("ok", "done", "budget_spent") else 2


def cmd_check_login(a) -> int:
    from .runner import check_login
    res = check_login(Paths(Path(a.data)), Path(a.cookies) if a.cookies else None,
                      _browser_config(a))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("logged_in") else 1


def cmd_import_pages(a) -> int:
    from .pages import read_pages_csv
    from .store import Store
    entries = read_pages_csv(a.pages)
    store = Store(Paths(Path(a.data)).ensure().db)
    res = store.sync_pages(entries)
    reps = len({e.rep_id for e in entries})
    print(f"{res['pages']} pages for {reps} representatives; {res['deactivated']} deactivated")
    store.close()
    return 0


def cmd_status(a) -> int:
    from .store import Store, ts_iso
    paths = Paths(Path(a.data))
    if not paths.db.exists():
        print("no archive yet")
        return 1
    store = Store(paths.db)
    rows = store.db.execute("""
        SELECT p.page_url, p.name, p.fb_id, p.status, p.active, p.last_crawled_at, p.last_error,
               (SELECT group_concat(r.name, ', ') FROM page_representatives pr
                  JOIN representatives r ON r.rep_id = pr.rep_id WHERE pr.page_url = p.page_url) AS reps,
               (SELECT count(*) FROM posts WHERE page_url = p.page_url) AS posts,
               (SELECT max(created_at) FROM posts WHERE page_url = p.page_url) AS newest,
               (SELECT followers FROM page_snapshots s WHERE s.page_url = p.page_url
                  ORDER BY id DESC LIMIT 1) AS followers
        FROM pages p ORDER BY p.active DESC, reps""").fetchall()
    if a.json:
        print(json.dumps([dict(r) for r in rows], ensure_ascii=False, indent=2))
    else:
        for r in rows:
            flag = "" if r["active"] else " [inactive]"
            print(f"{(r['reps'] or '?')[:30]:30}  {r['page_url'][:55]:55}  "
                  f"{r['status'] or 'new':11} posts={r['posts']:<5} newest={(r['newest'] or '-')[:10]}  "
                  f"followers={r['followers'] if r['followers'] is not None else '-'}  "
                  f"last={(r['last_crawled_at'] or '-')[:16]}{flag}")
            if r["last_error"] and r["status"] != "ok":
                print(f"{'':32}! {r['last_error'][:150]}")
        totals = store.db.execute("""SELECT (SELECT count(*) FROM posts) posts,
            (SELECT count(*) FROM post_versions) versions, (SELECT count(*) FROM comments) comments,
            (SELECT count(*) FROM media WHERE downloaded_at IS NOT NULL) files,
            (SELECT count(*) FROM posts WHERE unavailable_at IS NOT NULL) gone""").fetchone()
        print(f"\n{totals['posts']} posts, {totals['versions']} versions, {totals['comments']} "
              f"comments, {totals['files']} media files, {totals['gone']} posts no longer available")
        last = store.db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        if last:
            print(f"last run #{last['id']}: {last['status']} {last['started_at']} → "
                  f"{last['finished_at'] or '…'}; new posts {last['posts_new']}, "
                  f"failed pages {last['pages_failed']}"
                  + (f"; {last['error']}" if last["error"] else ""))
            exits = [e for e in store.exits_of_run(last["id"]) if e["via"]]
            if len(exits) > 1:
                print("  through " + ", ".join(
                    f"{e['via']}: {e['pages']} pages, {e['loads'] or 0} loads"
                    + (f", {e['blocked']} blocked" if e["blocked"] else "") for e in exits))
        until = parse_date(a.backfill_until)
        if until:
            b = store.backfill_progress(int(until.timestamp()))
            day = lambda ts: ts_iso(ts)[:10] if ts else "-"      # noqa: E731
            print(f"history backfill back to {until.date()}: {b['pages'] - b['left']}/{b['pages']} "
                  f"pages there; the rest reach back to {day(b['newest_frontier'])} at the newest, "
                  f"{day(b['median_frontier'])} median, {day(b['oldest_frontier'])} at the oldest"
                  f" ({b['never']} not started); {b['posts_from_feed']} posts read from the feed")
    store.close()
    return 0


def cmd_export(a) -> int:
    from .export import export
    from .store import Store
    store = Store(Paths(Path(a.data)).db)
    since = parse_date(a.since)
    n = export(store, a.format, a.out, int(since.timestamp()) if since else None, a.page)
    store.close()
    print(f"{n} posts exported", file=sys.stderr)
    return 0


def cmd_reparse(a) -> int:
    from .reparse import reparse_all
    from .store import Store
    store = Store(Paths(Path(a.data)).db)
    n = reparse_all(store, only=a.post)
    store.close()
    print(f"{n} posts re-derived from raw JSON")
    return 0


def cmd_prune_comments(a) -> int:
    from .store import Store
    paths = Paths(Path(a.data))
    if not paths.db.exists():
        print("no archive yet")
        return 1
    store = Store(paths.db)
    counts = store.prune_comments(top_n=a.top_comments, author_replies=a.author_replies,
                                  dry_run=a.dry_run)
    store.close()
    labels = {"others": "other people's comments", "answered": "comments the page answered",
              "page_replies": "the page's replies in threads"}
    verb = "would delete" if a.dry_run else "deleted"
    print("; ".join(f"{verb} {n} {labels[k]}" for k, n in counts.items()) or "nothing to prune")
    return 0


def cmd_serve(a) -> int:
    from .ui import serve
    serve(Paths(Path(a.data)), a.host, a.port, auth=a.auth or None,
          refresh_s=parse_duration(a.refresh))
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="fbarchive", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("run", help="one pass over every page")
    _common(p), _browser(p), _crawl(p)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("daemon", help="run forever on a schedule")
    _common(p), _browser(p), _crawl(p)
    p.add_argument("--interval", default=env("FBARCHIVE_INTERVAL", "6h"),
                   help="time between runs (default 6h) [FBARCHIVE_INTERVAL]")
    p.add_argument("--at", default=env("FBARCHIVE_AT"), metavar="HH:MM",
                   help="instead of --interval: one run a day at this time, in FBARCHIVE_TIMEZONE "
                        "(Europe/Budapest); on start it runs at once if no complete run started in "
                        "the last 20 h [FBARCHIVE_AT]")
    p.add_argument("--jitter", default="30m",
                   help="± random spread of the interval / the daily time (default 30m)")
    p.add_argument("--login-backoff", default="6h",
                   help="wait after Facebook asks for a login/checkpoint (default 6h)")
    p.set_defaults(func=cmd_daemon)

    p = sub.add_parser("backfill", help="logged out: reach the archive further back in time now "
                                        "(what the daemon does after each pass)")
    _common(p), _browser(p), _crawl(p)
    p.add_argument("--for", default="2h",
                   help="stop after this long (default 2h); the day's --backfill-loads per exit "
                        "count too")
    p.set_defaults(func=cmd_backfill)

    p = sub.add_parser("verify", help="re-open recent posts to detect deletions and edits")
    _common(p), _browser(p), _crawl(p)
    p.add_argument("--days", type=float, default=14, help="how far back (default 14 days)")
    p.add_argument("--limit", type=int, default=30, help="posts per page per run (default 30)")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("check-login", help="test the cookies")
    _common(p), _browser(p)
    p.set_defaults(func=cmd_check_login)

    p = sub.add_parser("import-pages", help="load the CSV into the archive without crawling")
    _common(p)
    p.add_argument("--pages", default=env("FBARCHIVE_PAGES", "./pages.csv"))
    p.set_defaults(func=cmd_import_pages)

    p = sub.add_parser("status", help="per-page overview")
    _common(p)
    p.add_argument("--json", action="store_true")
    p.add_argument("--backfill-until", default=env("FBARCHIVE_BACKFILL_UNTIL"), metavar="DATE",
                   help="also show how far the history backfill has got [FBARCHIVE_BACKFILL_UNTIL]")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("export", help="export posts as JSON Lines or CSV")
    _common(p)
    p.add_argument("--format", choices=["jsonl", "csv"], default="jsonl")
    p.add_argument("--out", default="-", help="output file (default stdout)")
    p.add_argument("--since", help="only posts created on/after YYYY-MM-DD")
    p.add_argument("--page", help="only this page URL (normalised form, see `status`)")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("reparse", help="re-derive posts from the stored raw JSON")
    _common(p)
    p.add_argument("--post", action="append", help="only these post keys")
    p.set_defaults(func=cmd_reparse)

    p = sub.add_parser("prune-comments",
                       help="delete stored comments the comment policy no longer keeps")
    _common(p)
    _comment_policy(p)
    p.add_argument("--dry-run", action="store_true", help="only count them")
    p.set_defaults(func=cmd_prune_comments)

    p = sub.add_parser("serve", help="web UI for searching and filtering the archive")
    _common(p)
    p.add_argument("--host", default=env("FBARCHIVE_UI_HOST", "127.0.0.1"),
                   help="address to listen on (default 127.0.0.1) [FBARCHIVE_UI_HOST]")
    p.add_argument("--port", type=int, default=int(env("FBARCHIVE_UI_PORT", "8090")),
                   help="(default 8090) [FBARCHIVE_UI_PORT]")
    p.add_argument("--auth", default=env("FBARCHIVE_UI_AUTH"), metavar="USER:PASSWORD",
                   help="require HTTP basic auth [FBARCHIVE_UI_AUTH]")
    p.add_argument("--refresh", default="60s",
                   help="how often the search index picks up new posts (default 60s)")
    p.set_defaults(func=cmd_serve)
    return ap


def _exit_tag(record: logging.LogRecord) -> bool:
    """``[host:port]`` before the lines of a run's exits, when it crawls through
    several at once (their threads are named ``exit <name>``: runner.run_once)."""
    name = record.threadName or ""
    record.exit_tag = f"[{name[5:].removesuffix(' watchdog')}] " if name.startswith("exit ") else ""
    return True


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if a.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(exit_tag)s%(message)s",
        datefmt="%Y-%m-%d %H:%M:%S")
    for handler in logging.getLogger().handlers:
        handler.addFilter(_exit_tag)
    if not a.verbose:
        logging.getLogger("asyncio").setLevel(logging.WARNING)
    try:
        return a.func(a)
    except CookieError as e:
        logger.error("cookies: %s", e)
        return 2
    except KeyboardInterrupt:
        return 130
    except Exception as e:  # noqa: BLE001
        from .runner import LockBusy
        from .ssh_proxy import SSHProxyError
        if isinstance(e, LockBusy):
            logger.error("%s", e)
            return 3
        if isinstance(e, SSHProxyError):
            logger.error("SSH tunnel: %s", e)
            return 4
        raise
