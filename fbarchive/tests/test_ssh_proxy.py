"""The SSH tunnel (fbarchive/ssh_proxy.py, a copy of Parlamonitor's) and its wiring.

The proxy machinery is exercised without a real SSH server: a fake "transport"
opens plain TCP sockets to a local origin HTTP server, standing in for paramiko's
``direct-tcpip`` channels (the same fakes as Parlamonitor's tests). The wiring
tests check what fbarchive adds: the ``PARLAMONITOR_SSH_*`` variables, the browser
config the tunnel hands out, failing closed, and yt-dlp's ``--proxy``.
"""

from __future__ import annotations

import http.server
import socket
import subprocess
import threading
import urllib.request
from pathlib import Path

import pytest

from fbarchive import media, runner
from fbarchive.browser import egress
from fbarchive.config import BrowserConfig, CrawlConfig, Paths
from fbarchive.pages import PageEntry
from fbarchive.runner import RunOptions
from fbarchive.ssh_proxy import SSHProxy, SSHProxyError
from fbarchive.store import Store


# --- fakes standing in for paramiko transport/channel ----------------------

class _SockChannel:
    """A paramiko-Channel-like wrapper over a real socket."""

    def __init__(self, sock: socket.socket):
        self._s = sock
        self.closed = False

    def fileno(self) -> int:
        return self._s.fileno()

    def setblocking(self, flag: bool) -> None:
        self._s.setblocking(flag)

    def sendall(self, data: bytes) -> None:
        self._s.sendall(data)

    def recv(self, n: int) -> bytes:
        return self._s.recv(n)

    def close(self) -> None:
        self.closed = True
        try:
            self._s.close()
        except OSError:
            pass


class _FakeTransport:
    """Opens a real socket to ``target`` for every ``open_channel`` call."""

    def __init__(self, target: tuple[str, int], active: bool = True):
        self.target = target
        self.active = active
        self.opened = 0

    def is_active(self) -> bool:
        return self.active

    def close(self) -> None:
        self.active = False

    def open_channel(self, kind, dest, src):  # noqa: ARG002 - signature parity
        self.opened += 1
        return _SockChannel(socket.create_connection(self.target, timeout=5))


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = f"hello {self.path}".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def origin():
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_address
    finally:
        srv.shutdown()


@pytest.fixture
def proxy(origin):
    p = SSHProxy(host="ssh.example", user="u", key_path="/dev/null")
    p._transport = _FakeTransport(origin)
    p._start_listener()
    try:
        yield p
    finally:
        p.close()


def _get(url: str, proxy_url: str) -> tuple[int, str]:
    """GET through an HTTP proxy (absolute-form for http:// URLs)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy_url}))
    with opener.open(url, timeout=5) as r:
        return r.status, r.read().decode()


@pytest.fixture(autouse=True)
def _no_proxy_env(monkeypatch):
    # urllib would skip the proxy for 127.0.0.1 if no_proxy says so
    for name in ("no_proxy", "NO_PROXY", "http_proxy", "HTTP_PROXY"):
        monkeypatch.delenv(name, raising=False)


# --- config ----------------------------------------------------------------

def test_the_parlamonitor_variables_configure_it(monkeypatch):
    monkeypatch.setenv("PARLAMONITOR_SSH_HOST", "bastion")
    monkeypatch.setenv("PARLAMONITOR_SSH_USER", "scraper")
    monkeypatch.setenv("PARLAMONITOR_SSH_KEY", "/keys/id")
    monkeypatch.setenv("PARLAMONITOR_SSH_PORT", "2200")
    monkeypatch.setenv("PARLAMONITOR_SSH_KEY_PASSPHRASE", "pw")
    monkeypatch.setenv("PARLAMONITOR_SSH_KNOWN_HOSTS", "/keys/known_hosts")
    cfg = BrowserConfig.from_env()
    p = SSHProxy.from_config(cfg)
    assert (p.host, p.user, p.key_path, p.port, p.key_passphrase, p.known_hosts) == (
        "bastion", "scraper", "/keys/id", 2200, "pw", "/keys/known_hosts")


def test_off_by_default(monkeypatch):
    for name in ("HOST", "PORT", "USER", "KEY", "KEY_PASSPHRASE", "KNOWN_HOSTS"):
        monkeypatch.delenv(f"PARLAMONITOR_SSH_{name}", raising=False)
    cfg = BrowserConfig.from_env()
    assert cfg.ssh_port == 22 and SSHProxy.from_config(cfg) is None


def test_from_config_requires_user():
    with pytest.raises(SSHProxyError):
        SSHProxy.from_config(BrowserConfig(ssh_host="h", ssh_key="/k"))


# --- the proxy itself --------------------------------------------------------

def test_absolute_form_http_request(proxy, origin):
    assert _get(f"http://{origin[0]}:{origin[1]}/foo", proxy.requests_proxies()["http"]) == (
        200, "hello /foo")


def test_connect_tunnel_relays_bytes(proxy, origin):
    s = socket.create_connection(("127.0.0.1", proxy._local_port), timeout=5)
    s.sendall(f"CONNECT {origin[0]}:{origin[1]} HTTP/1.1\r\n\r\n".encode())
    assert b"200" in s.recv(4096).split(b"\r\n", 1)[0]
    s.sendall(b"GET /bar HTTP/1.1\r\nHost: origin\r\nConnection: close\r\n\r\n")
    got = b""
    while chunk := s.recv(4096):
        got += chunk
    s.close()
    assert b"200" in got and b"hello /bar" in got


def test_a_dead_transport_is_redialled(proxy, origin, monkeypatch):
    dead = _FakeTransport(origin, active=False)
    proxy._transport = proxy._client = dead
    fresh = _FakeTransport(origin)

    def _reconnect():
        proxy._transport = proxy._client = fresh

    monkeypatch.setattr(proxy, "_connect_transport", _reconnect)
    assert _get(f"http://{origin[0]}:{origin[1]}/again", proxy.requests_proxies()["http"]) == (
        200, "hello /again")
    assert dead.opened == 0 and fresh.opened == 1


def test_a_refused_channel_is_a_502_that_says_why(proxy):
    proxy._transport = _FakeTransport(("127.0.0.1", 1))
    s = socket.create_connection(("127.0.0.1", proxy._local_port), timeout=5)
    s.sendall(b"CONNECT 127.0.0.1:1 HTTP/1.1\r\n\r\n")
    status = s.recv(4096).split(b"\r\n", 1)[0]
    s.close()
    assert b"502" in status and b"ssh channel open failed" in status


# --- egress(): the browser config the tunnel hands out -----------------------

def _fake_connect(monkeypatch, target):
    """Make SSHProxy.start() 'connect' to a fake transport instead of an SSH host."""
    made = []

    def connect(self):
        self._transport = self._client = _FakeTransport(target)
        made.append(self)

    monkeypatch.setattr(SSHProxy, "_connect_transport", connect)
    return made


def test_egress_without_ssh_is_the_config_itself():
    cfg = BrowserConfig(proxy="http://corp:3128")
    with egress(cfg) as launch:
        assert launch is cfg


def test_egress_points_the_browser_at_the_tunnel(monkeypatch, origin):
    made = _fake_connect(monkeypatch, origin)
    cfg = BrowserConfig(proxy="http://corp:3128", ssh_host="h", ssh_user="u", ssh_key="/k")
    with egress(cfg) as launch:
        assert launch.proxy == f"http://127.0.0.1:{made[0]._local_port}"   # wins over FBARCHIVE_PROXY
        assert launch.ssh_host == "h" and cfg.proxy == "http://corp:3128"  # a copy
        assert _get(f"http://{origin[0]}:{origin[1]}/x", launch.proxy) == (200, "hello /x")
    assert made[0]._server is None                                        # closed afterwards


def test_egress_fails_closed_on_a_half_configured_tunnel():
    with pytest.raises(SSHProxyError, match="PARLAMONITOR_SSH_KEY"):
        with egress(BrowserConfig(ssh_host="h", ssh_user="u")):
            pass


def test_egress_fails_closed_when_the_key_will_not_load(tmp_path):
    key = tmp_path / "not-a-key"
    key.write_text("garbage")
    with pytest.raises(SSHProxyError):
        with egress(BrowserConfig(ssh_host="h", ssh_user="u", ssh_key=str(key))):
            pass


def test_a_run_without_its_tunnel_crawls_nothing(monkeypatch, tmp_path):
    paths = Paths(tmp_path)
    paths.ensure()
    store = Store(paths.db)
    store.sync_pages([PageEntry(url="https://www.facebook.com/a", rep_id="1", rep_name="A")])
    store.close()

    def no_browser(*_a, **_k):
        raise AssertionError("a browser was opened without the tunnel")

    monkeypatch.setattr(runner, "BrowserSession", no_browser)
    bcfg = BrowserConfig(ssh_host="h", ssh_user="u", ssh_key=str(tmp_path / "missing-key"))
    res = runner.run_once(paths, RunOptions(pages_csv=None, cookies=None), bcfg, CrawlConfig())
    assert res["status"] == "tunnel_down" and "SSH key" in res["error"]
    store = Store(paths.db)
    last = store.db.execute("SELECT status, error FROM runs ORDER BY id DESC").fetchone()
    store.close()
    assert last["status"] == "tunnel_down" and last["error"]            # `status` shows it


def test_yt_dlp_leaves_through_the_same_proxy(monkeypatch, tmp_path):
    seen = []

    def fake_run(cmd, **_k):
        seen.append(cmd)
        Path(cmd[cmd.index("-o") + 1].replace("%(ext)s", "mp4")).write_bytes(b"v")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(media.subprocess, "run", fake_run)
    cookie = tmp_path / "c.txt"
    media._ytdlp("https://www.facebook.com/v/1", tmp_path, "1", cookie, 10,
                 "http://127.0.0.1:4321")
    media._ytdlp("https://www.facebook.com/v/2", tmp_path, "2", cookie, 10)
    assert seen[0][1:3] == ["--proxy", "http://127.0.0.1:4321"]
    assert "--proxy" not in seen[1]

