"""Several exits at once (fbarchive/exits.py, runner.PageQueue / _outcome): what
the extra SSH hosts parse to, which browser profile each exit gets, how pages are
handed out, and what a run's status is when some exits stop. The real browsers
crawling through two tunnels are in test_integration.py."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from fbarchive import cli
from fbarchive.config import BrowserConfig, Paths
from fbarchive.browser import LoadPacer
from fbarchive.exits import Exit, parse_hosts, plan
from fbarchive.runner import PageQueue, _ExitRun, _outcome
from fbarchive.store import SharedStore, Store


def test_parse_hosts_fills_in_the_defaults():
    hosts = parse_hosts("socks@a.example:57871, b.example\n c.example:2222=/keys/c  u@d.example",
                        user="me", key="/keys/main", port=22)
    assert [(h.user, h.host, h.port, h.key) for h in hosts] == [
        ("socks", "a.example", 57871, "/keys/main"),
        ("me", "b.example", 22, "/keys/main"),
        ("me", "c.example", 2222, "/keys/c"),
        ("u", "d.example", 22, "/keys/main"),
    ]
    assert hosts[0].name == "a.example:57871"
    assert parse_hosts(None) == parse_hosts("  ,, ") == []


@pytest.mark.parametrize("bad", ["a.example:port", "a@b@c", "a.example:99999", "x:1=", "=k"])
def test_parse_hosts_refuses_what_it_cannot_read(bad):
    with pytest.raises(ValueError, match="FBARCHIVE_EXTRA_SSH_HOSTS"):
        parse_hosts(bad)


def test_the_cli_refuses_a_bad_list_before_anything_runs(monkeypatch):
    a = cli.build_parser().parse_args(["run", "--extra-ssh-hosts", "a.example:port"])
    with pytest.raises(SystemExit, match="cannot read"):
        cli._browser_config(a)
    monkeypatch.setenv("FBARCHIVE_EXTRA_SSH_HOSTS", "a.example:1")
    a = cli.build_parser().parse_args(["run"])
    assert cli._browser_config(a).ssh_extra == "a.example:1"
    a = cli.build_parser().parse_args(["run", "--extra-ssh-hosts", ""])     # off for one run
    assert cli._browser_config(a).ssh_extra is None


def _cfg(**kw) -> BrowserConfig:
    base = dict(ssh_host="main.example", ssh_port=57871, ssh_user="socks", ssh_key="/keys/main",
                ssh_known_hosts="/kh")
    base.update(kw)
    return BrowserConfig(**base)


def test_plan_the_main_route_first_then_each_extra_host(tmp_path):
    paths = Paths(tmp_path)
    exits = plan(_cfg(ssh_extra="b.example, other@c.example:2222=/keys/c, main.example:57871, "
                                "b.example"), paths, logged_in=False)
    assert [x.name for x in exits] == ["main.example:57871", "b.example:57871", "c.example:2222"]
    main, b, c = exits
    # the main route keeps the profile the archive already has
    assert main.anon_profile == paths.anon_profile and main.cfg.ssh_host == "main.example"
    assert (b.cfg.ssh_host, b.cfg.ssh_port, b.cfg.ssh_user, b.cfg.ssh_key) == (
        "b.example", 57871, "socks", "/keys/main")
    assert (c.cfg.ssh_host, c.cfg.ssh_port, c.cfg.ssh_user, c.cfg.ssh_key) == (
        "c.example", 2222, "other", "/keys/c")
    assert b.cfg.ssh_known_hosts == "/kh" and b.cfg.ssh_extra is None
    profiles = {x.anon_profile for x in exits}
    assert len(profiles) == 3 and all(p.parent == tmp_path for p in profiles)
    assert b.anon_profile.name == "browser-profile-anon-b.example_57871"


def test_plan_without_a_tunnel_the_main_route_is_direct(tmp_path):
    exits = plan(BrowserConfig(ssh_extra="u@b.example=/k"), Paths(tmp_path), logged_in=False)
    assert [x.name for x in exits] == ["direct", "b.example:22"]
    assert exits[0].cfg.ssh_host is None
    assert plan(BrowserConfig(proxy="http://p:1"), Paths(tmp_path), logged_in=False)[0].name == "proxy"


def test_plan_logged_in_keeps_one_ip(tmp_path):
    exits = plan(_cfg(ssh_extra="b.example"), Paths(tmp_path), logged_in=True)
    assert [x.name for x in exits] == ["main.example:57871"]


def test_the_queue_hands_out_pages_in_order_and_takes_one_back_to_the_front():
    q = PageQueue(["p1", "p2", "p3"], crawlers=2)
    assert q.take() == ("p1", 1) and q.take() == ("p2", 2)
    q.give_back("p1")                       # its exit was walled on it
    assert q.left() == 2 and q.take() == ("p1", 2) and q.take() == ("p3", 3)
    for _ in range(3):
        q.done()
    assert q.take() == (None, 0)
    assert q.leave() is False and q.leave() is True     # the last one out
    q = PageQueue(["p1"], crawlers=1)
    q.stop.set()
    assert q.take() == (None, 0)


def test_an_idle_exit_waits_for_a_page_that_may_come_back():
    """Exit A finds the queue empty while exit B is still on the last page: A
    must not quit — if B is walled, its page comes back for A."""
    q = PageQueue(["p1"], crawlers=2)
    assert q.take() == ("p1", 1)            # B
    got = []
    a = threading.Thread(target=lambda: got.append(q.take()))
    a.start()
    a.join(0.3)
    assert a.is_alive()                     # waiting, not gone
    q.give_back("p1")                       # B was walled
    a.join(5)
    assert got == [("p1", 1)]
    # …and once the page is done, a waiting exit gets none and stops
    a = threading.Thread(target=lambda: got.append(q.take()))
    a.start()
    q.done()
    a.join(5)
    assert not a.is_alive() and got[-1] == (None, 0)


def _run(name: str, status: str = "ok", error: str | None = None, wall: str | None = None):
    x = _ExitRun(Exit(name, BrowserConfig(), Path("/x")), LoadPacer())
    x.status, x.error = status, error
    if wall:
        x.state.page_wall, x.state.page_wall_at, x.state.page_wall_after = "walled", wall, "9 loads"
    return x


def test_one_exit_reports_as_a_run_always_has():
    q = PageQueue([], crawlers=1)
    assert _outcome([_run("direct")], q) == ("ok", None)
    status, error = _outcome([_run("direct", wall="https://fb/p")], q)
    assert status == "ok" and error.startswith("page views behind a login wall from https://fb/p")
    q = PageQueue(["left over"], crawlers=1)
    assert _outcome([_run("direct", "blocked", "login wall …")], q) == ("blocked", "login wall …")


def test_with_several_exits_a_run_is_ok_once_every_page_got_crawled():
    done, left = PageQueue([], crawlers=3), PageQueue(["p9"], crawlers=3)
    runs = [_run("a:22"), _run("b:22", "blocked", "login wall"), _run("c:22", wall="https://fb/p")]
    status, error = _outcome(runs, done)
    assert status == "ok"
    assert error == ("b:22 stopped (blocked): login wall; "
                     "c:22: page views behind a login wall from https://fb/p on (after 9 loads)")
    # pages left over: the most serious reason an exit stopped for
    runs = [_run("a:22", "tunnel_down", "no route"), _run("b:22", "blocked", "login wall"),
            _run("c:22", "error", "boom")]
    assert _outcome(runs, left)[0] == "blocked"
    assert _outcome([runs[0], runs[2]], left)[0] == "tunnel_down"


def test_the_shared_store_serves_several_threads(tmp_path):
    store = Store(tmp_path / "a.db", threads=True)
    shared = SharedStore(store)
    run_id = shared.start_run("run", 4, None)
    errors = []

    def crawl(via: str) -> None:
        try:
            for i in range(25):
                cid = shared.start_crawl(run_id, f"https://fb/{via}/{i}", via)
                shared.finish_crawl(cid, status="ok" if i else "blocked", loads=2)
        except Exception as e:              # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=crawl, args=(v,)) for v in ("a:22", "b:22", "c:22")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert [tuple(r) for r in shared.exits_of_run(run_id)] == [
        ("a:22", 25, 50, 1), ("b:22", 25, 50, 1), ("c:22", 25, 50, 1)]
    assert shared.path == store.path                # attributes pass through
    store.close()


def test_status_shows_the_exits_of_the_last_run(tmp_path, capsys):
    paths = Paths(tmp_path)
    store = Store(paths.db)
    run_id = store.start_run("run", 3, None)
    for url, via, status in (("https://fb/1", "a:22", "ok"), ("https://fb/2", "b:22", "blocked"),
                             ("https://fb/2", "a:22", "ok")):
        store.finish_crawl(store.start_crawl(run_id, url, via), status=status, loads=3)
    store.finish_run(run_id, "ok", "b:22 stopped (blocked): login wall")
    store.close()
    assert cli.main(["status", "--data", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "through a:22: 2 pages, 6 loads, b:22: 1 pages, 3 loads, 1 blocked" in out


def test_log_lines_of_an_exit_carry_its_name():
    import logging
    rec = logging.LogRecord("fbarchive", logging.INFO, __file__, 1, "hi", (), None)
    rec.threadName = "exit b.example:22"
    assert cli._exit_tag(rec) and rec.exit_tag == "[b.example:22] "
    rec.threadName = "exit b.example:22 watchdog"
    cli._exit_tag(rec)
    assert rec.exit_tag == "[b.example:22] "
    rec.threadName = "MainThread"
    cli._exit_tag(rec)
    assert rec.exit_tag == ""
