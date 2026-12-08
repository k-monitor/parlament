"""Runtime configuration: every knob comes from a CLI flag or the environment.

Environment variables (flags override them):

    FBARCHIVE_DATA_DIR     where the DB, media, browser profile live   (./fbdata)
    FBARCHIVE_PAGES        the representatives ↔ pages CSV             (./pages.csv)
    FBARCHIVE_COOKIES      cookie export of the Facebook account       (unset: crawl logged out)
    FBARCHIVE_CHROMIUM     a Chromium binary to use instead of Playwright's own
    FBARCHIVE_PROXY        proxy URL for the browser (http://user:pass@host:port)
    FBARCHIVE_HEADLESS     1 (default) / 0 to watch the browser work
    FBARCHIVE_LOCALE       browser locale                               (hu-HU)
    FBARCHIVE_TIMEZONE     browser time zone, also the daemon's clock   (Europe/Budapest)
    FBARCHIVE_AT           daemon: one run a day at this time (HH:MM)   (unset: every --interval)
    FBARCHIVE_COMMENTS     how comments are read: off|feed|permalink|dialog  (permalink)
    FBARCHIVE_LOADS_PER_HOUR  logged out: Facebook loads an hour at most  (60; 0 = no cap)
    FBARCHIVE_PAGE_VIEW_EVERY logged out: a page's own view this often  (7d; 0 = every run)
    FBARCHIVE_QUIET_EVERY     logged out: quiet pages crawled this often (7d; 0 = every run)

History backfill — logged out, in the daemon's spare time after each pass, posts
read straight from the plugin feed (see fbarchive/backfill.py):

    FBARCHIVE_BACKFILL_UNTIL           reach back to this date, YYYY-MM-DD   (unset: off)
    FBARCHIVE_BACKFILL_LOADS           loads per exit per day for it          (400)
    FBARCHIVE_BACKFILL_LOADS_PER_HOUR  its pace, per exit                     (40)
    FBARCHIVE_BACKFILL_MARGIN          stop this long before the next pass    (3h)

SSH tunnel — the same variables as Parlamonitor's scraper, so its .env lines can
be pasted unchanged. On once PARLAMONITOR_SSH_HOST is set; then everything the
archiver fetches (browser, media, yt-dlp) leaves from the SSH host, and wins over
FBARCHIVE_PROXY. It fails closed: no tunnel, no run.

    PARLAMONITOR_SSH_HOST            the SSH host                        (unset: off)
    PARLAMONITOR_SSH_PORT                                                (22)
    PARLAMONITOR_SSH_USER
    PARLAMONITOR_SSH_KEY             path of the private key
    PARLAMONITOR_SSH_KEY_PASSPHRASE  if the key is encrypted
    PARLAMONITOR_SSH_KNOWN_HOSTS     known_hosts path to check the host key against
                                     (unset: any host key is accepted)

Logged out, more exits — each its own IP with its own load cap — crawl in
parallel (see :mod:`fbarchive.exits`):

    FBARCHIVE_EXTRA_SSH_HOSTS        more SSH hosts, [user@]host[:port][=keyfile],
                                     comma/space-separated; user, port, key default
                                     to the PARLAMONITOR_SSH_* ones (unset: none)
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from datetime import time as dtime
from pathlib import Path


def env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def env_bool(name: str, default: bool) -> bool:
    value = env(name)
    if value is None:
        return default
    return value.lower() in ("1", "true", "yes", "on")


_DURATION_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*$", re.I)


def parse_duration(text: str | int | float) -> float:
    """``"90"`` / ``"90s"`` / ``"15m"`` / ``"6h"`` / ``"1d"`` → seconds."""
    if isinstance(text, (int, float)):
        return float(text)
    m = _DURATION_RE.match(text or "")
    if not m:
        raise ValueError(f"not a duration: {text!r} (use e.g. 90s, 15m, 6h, 1d)")
    n, unit = float(m.group(1)), (m.group(2) or "s").lower()
    return n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]


def parse_range(text: str) -> tuple[float, float]:
    """``"20-60"`` / ``"20s-1m"`` / ``"5"`` → (min, max) seconds."""
    parts = [p for p in re.split(r"\s*-\s*", text.strip(), maxsplit=1) if p]
    lo = parse_duration(parts[0])
    hi = parse_duration(parts[1]) if len(parts) > 1 else lo
    return (min(lo, hi), max(lo, hi))


def parse_clock(text: str | None) -> dtime | None:
    """``"04:00"`` / ``"4"`` / ``"23:30"`` → a time of day (``None`` when empty)."""
    if not text or not text.strip():
        return None
    m = re.match(r"^\s*(\d{1,2})(?::(\d{2}))?\s*$", text)
    if not m or int(m.group(1)) > 23 or int(m.group(2) or 0) > 59:
        raise ValueError(f"not a time of day: {text!r} (use HH:MM, e.g. 04:00)")
    return dtime(int(m.group(1)), int(m.group(2) or 0))


def parse_date(text: str | None) -> datetime | None:
    """``YYYY-MM-DD`` (or a full ISO timestamp) → aware UTC datetime."""
    if not text:
        return None
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass
class Paths:
    root: Path

    @property
    def db(self) -> Path:
        return self.root / "fbarchive.db"

    @property
    def media(self) -> Path:
        return self.root / "media"

    @property
    def videos(self) -> Path:
        return self.root / "videos"

    @property
    def screenshots(self) -> Path:
        return self.root / "screenshots"

    @property
    def profile(self) -> Path:
        """The persistent Chromium profile. It holds the live session cookies
        (Facebook rotates some of them), so it is as sensitive as the cookie
        export itself."""
        return self.root / "browser-profile"

    @property
    def anon_profile(self) -> Path:
        """The logged-out crawl's own Chromium profile (its consent choice and the
        anonymous ``datr``): kept apart, so it never carries the account's session."""
        return self.root / "browser-profile-anon"

    def anon_profile_for(self, exit_slug: str) -> Path:
        """The logged-out profile of an extra exit (``FBARCHIVE_EXTRA_SSH_HOSTS``):
        each exit's browser has its own, as each IP has its own history."""
        return self.root / f"browser-profile-anon-{exit_slug}"

    @property
    def debug(self) -> Path:
        return self.root / "debug"

    @property
    def lock(self) -> Path:
        return self.root / "fbarchive.lock"

    def ensure(self) -> "Paths":
        for p in (self.root, self.media, self.videos):
            p.mkdir(parents=True, exist_ok=True)
        return self


@dataclass
class BrowserConfig:
    headless: bool = True
    chromium: str | None = None
    proxy: str | None = None
    locale: str = "hu-HU"
    timezone: str = "Europe/Budapest"
    user_agent: str | None = None
    viewport: tuple[int, int] = (1280, 1800)
    nav_timeout_s: float = 60.0
    # SSH tunnel (fbarchive/ssh_proxy.py), from Parlamonitor's PARLAMONITOR_SSH_* variables
    ssh_host: str | None = None
    ssh_port: int = 22
    ssh_user: str | None = None
    ssh_key: str | None = None              # path to the private key file
    ssh_key_passphrase: str | None = None
    ssh_known_hosts: str | None = None      # path; None -> any host key is accepted
    # logged out: more SSH hosts to crawl through at the same time (fbarchive/exits.py)
    ssh_extra: str | None = None

    @classmethod
    def from_env(cls) -> "BrowserConfig":
        return cls(
            headless=env_bool("FBARCHIVE_HEADLESS", True),
            chromium=env("FBARCHIVE_CHROMIUM"),
            proxy=env("FBARCHIVE_PROXY"),
            locale=env("FBARCHIVE_LOCALE", "hu-HU") or "hu-HU",
            timezone=env("FBARCHIVE_TIMEZONE", "Europe/Budapest") or "Europe/Budapest",
            user_agent=env("FBARCHIVE_USER_AGENT"),
            ssh_host=env("PARLAMONITOR_SSH_HOST"),
            ssh_port=int(env("PARLAMONITOR_SSH_PORT", "22") or 22),
            ssh_user=env("PARLAMONITOR_SSH_USER"),
            ssh_key=env("PARLAMONITOR_SSH_KEY"),
            ssh_key_passphrase=env("PARLAMONITOR_SSH_KEY_PASSPHRASE"),
            ssh_known_hosts=env("PARLAMONITOR_SSH_KNOWN_HOSTS"),
            ssh_extra=env("FBARCHIVE_EXTRA_SSH_HOSTS"),
        )


@dataclass
class CrawlConfig:
    """How deep and how politely one run goes."""
    # --- timeline ---
    max_posts: int = 60               # per page per run (incremental runs stop far earlier)
    max_scrolls: int = 40
    max_idle_scrolls: int = 4         # scrolls in a row that bring nothing new → end of timeline
    stop_after_known: int | None = None   # this many already-archived (old) posts in a row → caught up
                                          # (None: 4 logged in, 2 logged out — crawler.*_STOP_AFTER_KNOWN)
    refresh_window_s: float = 3 * 86400   # posts younger than this get their stats refreshed
    since: datetime | None = None     # never go older than this
    backfill: bool = False            # ignore the "caught up" stop (deep crawl)
    before: datetime | None = None    # start the timeline at this date (query paging, implies backfill)
    before_auto: bool = False         # …just before the oldest post archived so far (resume a backfill)
    # --- comments ---
    comments: str = "permalink"       # off | feed | permalink | dialog
    top_comments: int = 0             # other people's (top-level) comments kept per post
    author_replies: bool = False      # also the page's replies in threads (+ what they answer)
    commenter_names: bool = True      # False: drop names/ids of non-page commenters
    comment_recheck_after_s: float = 86400   # re-read a post's comments once it is this old
    comment_max_age_s: float = 7 * 86400     # never read comments of posts older than this (0: no limit)
    max_permalinks: int = 25          # posts whose comments are read, per page per run
    # --- media ---
    media: str = "images"             # off | images | all  (all = also videos, via yt-dlp)
    video_max_mb: int = 500
    screenshots: bool = False
    # --- politeness ---
    page_delay: tuple[float, float] = (10.0, 30.0)
    scroll_delay: tuple[float, float] = (2.5, 5.0)
    permalink_delay: tuple[float, float] = (4.0, 10.0)
    dialog_delay: tuple[float, float] = (2.0, 5.0)    # between two --comments dialog queries
    settle_delay: tuple[float, float] = (1.8, 3.5)    # after a page load / comment scroll
    max_pages: int | None = None
    page_timeout_s: float = 30 * 60   # a page still running after this: kill + restart the browser
    loads_per_hour: float = 60.0      # logged out: Facebook loads an hour at most, on average (0: no cap)
    page_view_every_s: float = 7 * 86400  # logged out: open a page's own view (its facts) this often (0: every run)
    quiet_every_s: float = 7 * 86400  # logged out: crawl quiet pages (see crawler.quiet_reason) this often (0: every run)
    quiet_after_s: float = 14 * 86400 # … quiet: no post for this long (or not available, or no plugin feed)
    # --- history backfill (logged out; the daemon's spare time after each pass, see backfill.py) ---
    backfill_until: datetime | None = None    # reach back to this date (None: no backfill)
    backfill_loads: int = 400                 # Facebook loads per exit per day for it
    backfill_loads_per_hour: float = 40.0     # … paced slower than a pass
    backfill_margin_s: float = 3 * 3600       # stop this long before the next pass is due
    backfill_step: int = 20                   # feed requests (5 posts each) per page per turn
    backfill_min_age_s: float = 7 * 86400     # younger posts are the daily crawl's (comments read)
    # --- debugging ---
    debug: bool = False               # dump payloads + screenshots under debug/
    extra: dict = field(default_factory=dict)
