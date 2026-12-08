"""The history backfill's scheduling: which pages, in what order, through which
exits, and when the daemon gives it time."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from fbarchive import backfill, runner
from fbarchive.backfill import BackfillQueue, walled_exits
from fbarchive.config import BrowserConfig, CrawlConfig, Paths
from fbarchive.pages import PageEntry
from fbarchive.runner import RunOptions
from fbarchive.store import Store

from .test_daemon import AT, BUD, NOW, TO_4AM, _Stop

A, B, C = (f"https://www.facebook.com/{x}" for x in "abc")
DAY = 86400
T0 = 1_790_000_000                       # 2026-09-21


def _store(tmp_path, fed=(A, B, C), first_answer=()) -> Store:
    store = Store(tmp_path / "a.db")
    store.sync_pages([PageEntry(url=u, rep_id=str(i), rep_name=u[-1]) for i, u in
                      enumerate((A, B, C))])
    # a logged-out crawl read their feeds (what makes a page one to backfill)
    rid = store.start_run("run", 3, None)
    for u in fed:
        store.db.execute("INSERT INTO crawls(run_id, page_url, started_at, status, scrolls) "
                         "VALUES (?, ?, '2026-12-01T00:00:00', 'ok', 1)", (rid, u))
    for u in first_answer:      # the feed's first answer held all the crawl wanted: no scroll
        store.db.execute("INSERT INTO crawls(run_id, page_url, started_at, status, scrolls, "
                         "posts_seen) VALUES (?, ?, '2026-12-01T00:00:00', 'ok', 0, 2)", (rid, u))
    # a crawl that met no feed at all
    store.db.execute("INSERT INTO crawls(run_id, page_url, started_at, status, stop_reason, "
                     "scrolls, posts_seen) VALUES (?, ?, '2026-12-01T00:00:00', 'ok', "
                     "'no_plugin', 0, 0)", (rid, C))
    store.commit()
    return store


def _post(store, page, key, ts):
    store.upsert_post(page, {"post_key": key, "post_id": key, "created_ts": ts, "text": key,
                             "actors": [{"id": "p"}]}, None, page_ids={"p"})


def test_pages_to_backfill_newest_frontier_first(tmp_path):
    store = _store(tmp_path)
    for i in range(5):
        _post(store, A, f"a{i}", T0 - i * DAY)         # A reaches back 4 days
        _post(store, B, f"b{i}", T0 - (i + 10) * DAY)  # B 14 days
    _post(store, B, "pinned", T0 - 400 * DAY)          # an old pinned post is not where B ends
    store.commit()
    until = T0 - 100 * DAY
    got = [(r["page_url"], f) for r, f in store.backfill_pages(until)]
    # C has nothing archived: the whole feed is still to read, so it comes first
    assert got == [(C, None), (A, T0 - 4 * DAY), (B, T0 - 14 * DAY)]
    store.update_page(A, backfill_ts=T0 - 200 * DAY)    # A's backfill is past the date
    store.update_page(C, backfill_end=1)                 # C's feed ended
    store.update_page(B, backfill_ts=T0 - 50 * DAY)
    assert [(r["page_url"], f) for r, f in store.backfill_pages(until)] == [(B, T0 - 50 * DAY)]
    store.close()


def test_a_page_whose_feed_no_crawl_has_read_is_not_backfilled(tmp_path):
    store = _store(tmp_path, fed=(A,), first_answer=(B,))
    assert [r["page_url"] for r, _ in store.backfill_pages(T0)] == [A, B]
    store.close()


def test_the_queue_hands_out_the_newest_frontier_and_takes_pages_back():
    q = BackfillQueue([({"page_url": A}, 300), ({"page_url": B}, 500), ({"page_url": C}, None)])
    assert q.take()["page_url"] == C
    assert q.take()["page_url"] == B
    q.put_back({"page_url": B}, 100)                    # its turn reached further back than A
    assert q.take()["page_url"] == A
    assert q.take()["page_url"] == B
    q.done(), q.done(), q.done()
    assert q.take() is None and q.left() == 0


def _pass(store, status, error, crawls):
    rid = store.db.execute("INSERT INTO runs(started_at, mode, pages_total, status, error) "
                           "VALUES ('2026-12-08T03:00:00+00:00', 'run', 3, ?, ?)",
                           (status, error)).lastrowid
    for via, st in crawls:
        store.db.execute("INSERT INTO crawls(run_id, page_url, started_at, status, via) "
                         "VALUES (?, ?, '2026-12-08T03:00:00+00:00', ?, ?)", (rid, A, st, via))
    store.commit()


def test_exits_the_pass_found_walled_are_left_out(tmp_path):
    store = _store(tmp_path)
    assert walled_exits(store) is None                   # no pass yet
    _pass(store, "ok", None, [("a:22", "ok"), ("b:22", "ok")])
    assert walled_exits(store) == set()
    _pass(store, "ok", "b:22 stopped (blocked): login wall …", [("a:22", "ok"), ("b:22", "blocked")])
    assert walled_exits(store) == {"b:22"}
    _pass(store, "ok", "a:22: page views behind a login wall from x on (after 10 loads)",
          [("a:22", "ok"), ("b:22", "ok")])
    assert walled_exits(store) == {"a:22"}
    # one exit: its note does not name it
    _pass(store, "ok", "page views behind a login wall from x on", [("direct", "ok")])
    assert walled_exits(store) == {"direct"}
    _pass(store, "blocked", "login wall", [("direct", "blocked")])
    assert walled_exits(store) is None
    store.close()


# --- the daemon gives it the time between a pass and the next -----------------

def _drive(monkeypatch, paths, *, statuses=("ok", "ok"), sleeps=2, ccfg=None):
    did = []
    status = iter(statuses)

    def fake_run_once(*_a, **_k):
        did.append("run")
        return {"status": next(status)}

    def fake_backfill(_paths, _opts, _bcfg, _ccfg, *, deadline, exclude):
        did.append(("backfill", round(deadline - NOW.timestamp()), sorted(exclude)))
        return {"status": "ok"}

    def fake_sleep(seconds):
        did.append(round(seconds))
        if sum(1 for d in did if isinstance(d, int)) >= sleeps:
            raise _Stop

    monkeypatch.setattr(runner, "run_once", fake_run_once)
    monkeypatch.setattr(backfill, "backfill_once", fake_backfill)
    for mod in (runner, backfill):
        monkeypatch.setattr(mod.time, "time", lambda: NOW.timestamp())
    monkeypatch.setattr(runner.time, "sleep", fake_sleep)
    monkeypatch.setattr(runner, "_now", lambda zone: NOW.astimezone(zone))
    monkeypatch.setattr(runner.random, "uniform", lambda lo, hi: 0.0)
    ccfg = ccfg or CrawlConfig(backfill_until=datetime(2026, 4, 1))
    with pytest.raises(_Stop):
        runner.daemon(paths, RunOptions(pages_csv=None, cookies=None), BrowserConfig(), ccfg,
                      interval_s=6 * 3600, jitter_s=1800, login_backoff_s=6 * 3600, at=AT)
    return did


def _paths(tmp_path, status="ok", error=None, hours_ago=5) -> Paths:
    paths = Paths(tmp_path)
    store = Store(paths.db)
    store.sync_pages([PageEntry(url=A, rep_id="1", rep_name="A")])
    store.db.execute("INSERT INTO runs(started_at, mode, pages_total, status, error) "
                     "VALUES (?, 'run', 1, ?, ?)",
                     ((NOW - timedelta(hours=hours_ago)).isoformat(), status, error))
    store.db.execute("INSERT INTO crawls(run_id, page_url, started_at, status, via) "
                     "VALUES (1, ?, ?, 'ok', 'direct')", (A, NOW.isoformat()))
    store.commit()
    store.close()
    return paths


# 04:00 is 6.5 h away; the backfill stops the jitter (30 min) + the margin (3 h) before it
WINDOW = TO_4AM - 1800 - 3 * 3600


def test_the_spare_time_before_the_next_pass_goes_to_the_backfill(monkeypatch, tmp_path):
    did = _drive(monkeypatch, _paths(tmp_path))
    # today's pass is done: backfill first, then sleep; after the next pass, the same
    assert did == [("backfill", WINDOW, []), TO_4AM, "run", ("backfill", WINDOW, []), TO_4AM]


def test_no_backfill_after_a_pass_that_did_not_go_ok(monkeypatch, tmp_path):
    did = _drive(monkeypatch, _paths(tmp_path, status="blocked", hours_ago=30),
                 statuses=("blocked", "ok"))
    assert did[:2] == ["run", 12 * 3600]                 # the blocked backoff, as before
    assert not any(isinstance(d, tuple) for d in did)


def test_a_walled_exit_is_left_out_and_without_a_date_there_is_no_backfill(monkeypatch, tmp_path):
    paths = _paths(tmp_path, error="page views behind a login wall from x on")
    assert _drive(monkeypatch, paths, sleeps=1)[0] == ("backfill", WINDOW, ["direct"])
    assert _drive(monkeypatch, paths, sleeps=1, ccfg=CrawlConfig()) == [TO_4AM]


def test_too_little_time_left_means_no_backfill(monkeypatch, tmp_path):
    ccfg = CrawlConfig(backfill_until=datetime(2026, 4, 1), backfill_margin_s=6 * 3600)
    assert _drive(monkeypatch, _paths(tmp_path), sleeps=1, ccfg=ccfg) == [TO_4AM]
