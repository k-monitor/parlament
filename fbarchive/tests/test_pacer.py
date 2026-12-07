"""The logged-out load cap (LoadPacer) and the watchdog that must not take its
waits for a hang."""

from __future__ import annotations

import threading
import time

import pytest

from collections import Counter
from datetime import datetime, timezone

from fbarchive import browser
from fbarchive.browser import LoadPacer, Watchdog
from fbarchive.crawler import page_view_due


class _Clock:
    def __init__(self):
        self.t = 1000.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.slept.append(round(s, 6))
        self.t += s


@pytest.fixture
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr(browser.time, "monotonic", c.monotonic)
    monkeypatch.setattr(browser.time, "sleep", c.sleep)
    monkeypatch.setattr(browser.random, "uniform", lambda lo, hi: 1.0)
    return c


def test_loads_are_spaced_to_the_hourly_cap(clock):
    p = LoadPacer(60)                       # one a minute
    p.wait()                                # the first: at once
    p.wait()                                # right after: a minute later
    clock.t += 45                           # a pause before the load (page_delay) counts
    p.wait()
    clock.t += 600                          # a long page: due long ago…
    p.wait()
    p.wait()                                # …but no credit saved up for a burst
    assert clock.slept == [60, 15, 60]
    assert p.loads == 5


def test_a_request_the_page_sent_itself_counts_and_moves_the_next_load_back(clock):
    p = LoadPacer(60)
    p.wait()                                # the plugin page…
    p.note()                                # …sent its feed request by itself
    p.wait()
    assert clock.slept == [120] and p.loads == 3


def test_without_a_cap_loads_are_only_counted(clock):
    seen = []
    p = LoadPacer(0, on_wait=seen.append)
    for _ in range(3):
        p.wait()
    assert clock.slept == [] and seen == [] and p.loads == 3
    clock.t += 120
    assert p.summary() == "3 Facebook loads in 2 min (~90/h)"


def test_every_wait_is_reported(clock):
    seen = []
    p = LoadPacer(120, on_wait=seen.append)
    p.wait()
    clock.t += 10
    p.wait()
    assert seen == [20] == clock.slept


class _Session:
    def __init__(self):
        self.killed = threading.Event()

    def kill(self) -> None:
        self.killed.set()


def test_the_watchdog_does_not_count_paced_waits_as_a_hang():
    s = _Session()
    w = Watchdog(0.4, exit_after_s=30)
    w.arm(s, "page")
    time.sleep(0.2)
    w.extend(0.6)                           # the deadline is now ~1.0 s after arming
    assert not s.killed.wait(0.5)           # ~0.7 s: would have fired without the extension
    assert s.killed.wait(3.0)               # still a deadline
    assert w.disarm() is True


def test_extending_a_disarmed_or_fired_watchdog_does_nothing():
    s = _Session()
    w = Watchdog(0.1, exit_after_s=30)
    w.extend(5)                             # never armed
    w.arm(s, "page")
    assert s.killed.wait(2.0)
    w.extend(5)                             # gone off: stays gone off
    assert w.disarm() is True
    w.arm(s, "next")
    assert w.disarm() is False
    w.extend(5)                             # disarmed: no timer comes back
    assert w._timer is None


def test_page_views_are_weekly_and_spread_over_the_week():
    """Logged out a page's own view is opened once a week, on a day of its own, so
    that a week's views do not all fall on the run after a full pass."""
    week, t0 = 7 * 86400, 1_800_000_000
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()   # noqa: E731
    assert page_view_due("u", None, t0, week)                      # never viewed
    assert page_view_due("u", iso(t0), t0 + 60, 0)                 # 0: every run
    assert not page_view_due("u", iso(t0), t0 + 3 * 86400, week)   # too soon
    assert page_view_due("u", iso(t0), t0 + 11 * 86400, week)      # its day was missed
    days = []
    for i in range(168):
        url = f"https://www.facebook.com/oldal{i}"
        due = [d for d in range(4, 11) if page_view_due(url, iso(t0), t0 + d * 86400, week)]
        assert len(due) == 1, (url, due)        # one day of each week is the page's
        days.append(due[0])
    assert len(set(days)) == 7 and max(Counter(days).values()) < 40


def test_quiet_pages():
    """Logged out, a page that shows nothing new day after day is crawled weekly:
    not available, no plugin feed, or no post for two weeks. One never crawled, or
    whose last crawl failed, is tried every run."""
    from fbarchive.crawler import quiet_reason
    now, two_weeks = 1_800_000_000, 14 * 86400
    ok = {"last_crawled_at": "2027-01-01T04:00:00+00:00", "status": "ok"}
    assert quiet_reason(ok, now - 86400, "caught_up", now, two_weeks) is None
    assert quiet_reason(ok, now - 20 * 86400, "caught_up", now, two_weeks) == "no post for 20 days"
    assert quiet_reason(ok, None, "caught_up", now, two_weeks) == "no post archived"
    assert quiet_reason(ok, now - 86400, "no_plugin", now, two_weeks) == "no plugin feed"
    # its feed was read before: one crawl without it (a wall, maybe) is not enough
    assert quiet_reason(ok, now - 86400, "no_plugin", now, two_weeks, had_feed=True) is None
    assert quiet_reason(ok, now - 20 * 86400, "no_plugin", now, two_weeks,
                        had_feed=True) == "no post for 20 days"
    gone = dict(ok, status="unavailable")
    assert quiet_reason(gone, None, None, now, two_weeks) == "not available"
    assert quiet_reason(dict(ok, status="error"), None, None, now, two_weeks) is None
    assert quiet_reason(dict(ok, last_crawled_at=None, status=None), None, None, now, two_weeks) is None
