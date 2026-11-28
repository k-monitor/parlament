"""The daemon's schedule: once a day at a fixed time, catching up after a miss."""

from __future__ import annotations

from datetime import datetime, timedelta
from datetime import time as dtime
from zoneinfo import ZoneInfo

import pytest

from fbarchive import runner
from fbarchive.config import BrowserConfig, CrawlConfig, Paths, parse_clock
from fbarchive.pages import PageEntry
from fbarchive.runner import RunOptions, next_daily
from fbarchive.store import Store

BUD = ZoneInfo("Europe/Budapest")
AT = dtime(4, 0)


def test_parse_clock():
    assert parse_clock("04:00") == dtime(4, 0)
    assert parse_clock("4") == dtime(4, 0)
    assert parse_clock(" 23:30 ") == dtime(23, 30)
    assert parse_clock("") is None and parse_clock(None) is None
    for bad in ("24:00", "4:60", "4pm", "04:00:00"):
        with pytest.raises(ValueError):
            parse_clock(bad)


def test_next_daily():
    evening = datetime(2026, 11, 27, 21, 30, tzinfo=BUD)
    assert next_daily(evening, AT) == datetime(2026, 11, 28, 4, 0, tzinfo=BUD)
    night = datetime(2026, 11, 28, 1, 0, tzinfo=BUD)
    assert next_daily(night, AT) == datetime(2026, 11, 28, 4, 0, tzinfo=BUD)
    on_the_dot = datetime(2026, 11, 28, 4, 0, tzinfo=BUD)
    assert next_daily(on_the_dot, AT) == datetime(2026, 11, 29, 4, 0, tzinfo=BUD)


def test_next_daily_keeps_the_wall_clock_over_a_dst_change():
    # 2027-03-28 02:00 CET → 03:00 CEST: from 05:00 the day before, 04:00 is 22 h away
    before = datetime(2027, 3, 27, 5, 0, tzinfo=BUD)
    slot = next_daily(before, AT)
    assert (slot.hour, slot.minute) == (4, 0)
    assert slot.timestamp() - before.timestamp() == 22 * 3600


# --- the loop ----------------------------------------------------------------

class _Stop(Exception):
    pass


def _paths(tmp_path, runs: list[tuple[datetime, int, str]]) -> Paths:
    """A data dir with two active pages and the given ``(started, pages_total, status)`` runs."""
    paths = Paths(tmp_path)
    store = Store(paths.db)
    store.sync_pages([PageEntry(url="https://www.facebook.com/a", rep_id="1", rep_name="A"),
                      PageEntry(url="https://www.facebook.com/b", rep_id="2", rep_name="B")])
    for started, total, status in runs:
        store.db.execute("INSERT INTO runs(started_at, mode, pages_total, status) VALUES (?,?,?,?)",
                         (started.isoformat(), "run", total, status))
    store.db.commit()
    store.close()
    return paths


def _drive(monkeypatch, paths, now: datetime, *, at=AT, statuses=("ok", "ok"), sleeps=2):
    """Run the daemon at a frozen ``now`` until it has slept ``sleeps`` times;
    returns what it did: ``"run"`` or the seconds of each sleep."""
    did = []
    status = iter(statuses)

    def fake_run_once(*_a, **_k):
        did.append("run")
        return {"status": next(status)}

    def fake_sleep(seconds):
        did.append(round(seconds))
        if sum(1 for d in did if d != "run") >= sleeps:
            raise _Stop

    monkeypatch.setattr(runner, "run_once", fake_run_once)
    monkeypatch.setattr(runner.time, "sleep", fake_sleep)
    monkeypatch.setattr(runner.time, "time", lambda: now.timestamp())
    monkeypatch.setattr(runner, "_now", lambda zone: now.astimezone(zone))
    monkeypatch.setattr(runner.random, "uniform", lambda lo, hi: 0.0)
    with pytest.raises(_Stop):
        runner.daemon(paths, RunOptions(pages_csv=None, cookies=None), BrowserConfig(),
                      CrawlConfig(), interval_s=6 * 3600, jitter_s=1800,
                      login_backoff_s=6 * 3600, at=at)
    return did


NOW = datetime(2026, 11, 27, 21, 30, tzinfo=BUD)
TO_4AM = round(6.5 * 3600)


def test_a_fresh_archive_runs_at_once_then_waits_for_the_daily_time(monkeypatch, tmp_path):
    assert _drive(monkeypatch, Paths(tmp_path), NOW) == ["run", TO_4AM, "run", TO_4AM]


def test_after_todays_run_it_waits_for_tomorrow(monkeypatch, tmp_path):
    paths = _paths(tmp_path, [(NOW - timedelta(hours=5), 2, "ok")])
    assert _drive(monkeypatch, paths, NOW) == [TO_4AM, "run", TO_4AM]


def test_a_missed_or_partial_day_is_caught_up_at_start(monkeypatch, tmp_path):
    # the last complete run is 30 h old; the newer ones covered one page only, or died
    paths = _paths(tmp_path, [(NOW - timedelta(hours=30), 2, "ok"),
                              (NOW - timedelta(hours=3), 1, "ok"),
                              (NOW - timedelta(hours=2), 2, "running")])
    assert _drive(monkeypatch, paths, NOW)[0] == "run"


def test_a_login_problem_backs_off_instead_of_waiting_a_day(monkeypatch, tmp_path):
    did = _drive(monkeypatch, Paths(tmp_path), NOW, statuses=("login_required", "ok"))
    assert did == ["run", 6 * 3600, "run", TO_4AM]


def test_without_at_it_keeps_the_interval(monkeypatch, tmp_path):
    paths = _paths(tmp_path, [(NOW - timedelta(hours=1), 2, "ok")])
    assert _drive(monkeypatch, paths, NOW, at=None) == ["run", 6 * 3600, "run", 6 * 3600]


def test_a_down_ssh_tunnel_is_retried_within_the_hour(monkeypatch, tmp_path):
    did = _drive(monkeypatch, Paths(tmp_path), NOW, statuses=("tunnel_down", "ok"))
    assert did == ["run", 3600, "run", TO_4AM]   # (the clock is frozen)
