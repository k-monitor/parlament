"""A real Chromium, logged in with the account's cookies, recording what it receives.

Why a browser and not plain HTTP: facebook.com's timeline is fetched by its own
JavaScript with per-session tokens (``fb_dtsg``, ``lsd``, rotating ``doc_id``s);
replaying those by hand breaks every few weeks, while a browser that simply
scrolls the page gets the same data the site shows a person. The archiver only
*listens* to the responses the page makes (``/api/graphql/`` and the HTML
document) — it does not replay or forge any request. (The two opt-in shortcuts
that do send a query of the site's own, from inside the page, are in
:mod:`fbarchive.relay`.)

The profile directory is persistent: Facebook rotates some session cookies, and
a browser that keeps them (and its local storage) looks like the same returning
browser on every run instead of a fresh login. The cookie export is imported
into it once, and again only when the export file changes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import signal
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs

from .config import BrowserConfig
from .ssh_proxy import SSHProxy, SSHProxyError

logger = logging.getLogger(__name__)

LOGIN_PATHS = ("/login", "/checkpoint", "/two_step_verification", "/two_factor",
               "/recover", "/confirmemail", "/disabled", "/user_cookie_choice")
BLOCK_PATTERNS = re.compile(
    r"(you['’]re temporarily blocked|ideiglenesen le vagy tiltva|rate limit exceeded|"
    r"we limit how often|korlátozzuk, hogy milyen gyakran|"
    r"your account has been (?:locked|suspended|disabled)|fiókodat (?:zároltuk|felfüggesztettük))",
    re.I)
UNAVAILABLE_PATTERNS = re.compile(
    r"(this content isn['’]t available|this page isn['’]t available|"
    r"ez a tartalom jelenleg nem érhető el|ez az oldal nem érhető el|"
    r"the link you followed may be broken)", re.I)
CONSENT_BUTTONS = re.compile(
    r"^(decline optional cookies|only allow essential cookies|reject optional cookies|"
    r"allow all cookies|accept all|"
    r"az opcionális cookie-k elutasítása|csak a nélkülözhetetlen cookie-k engedélyezése|"
    r"az összes cookie engedélyezése)$", re.I)


class LoginRequired(RuntimeError):
    """Facebook sent the browser to a login / checkpoint page: the session is gone
    or the account needs a human (2FA, "was this you?", a ban). Retrying would only
    make it worse, so a run stops on this."""


class TemporarilyBlocked(RuntimeError):
    """Facebook says "You're temporarily blocked" / rate limited. Stop the run."""


class PageUnavailable(RuntimeError):
    """The page does not exist (any more), or is not visible to this account."""


def _chrome_ua(version: str) -> str:
    major = (version or "130").split(".")[0]
    return (f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
            f"Chrome/{major}.0.0.0 Safari/537.36")


def _proxy(url: str | None) -> dict | None:
    if not url:
        return None
    m = re.match(r"^(?P<scheme>\w+)://(?:(?P<user>[^:@]+)(?::(?P<pw>[^@]*))?@)?(?P<host>.+)$", url)
    if not m:
        return {"server": url}
    proxy = {"server": f"{m['scheme']}://{m['host']}"}
    if m["user"]:
        proxy["username"] = m["user"]
        proxy["password"] = m["pw"] or ""
    return proxy


def _urllib_get(url: str, proxy: str | None, user_agent: str | None) -> tuple[int, str | None, bytes]:
    import urllib.error
    import urllib.request
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)     # default: proxies from the environment
    req = urllib.request.Request(url, headers={"User-Agent": user_agent or _chrome_ua(""),
                                               "Accept": "image/avif,image/webp,image/*,*/*;q=0.8"})
    try:
        with opener.open(req, timeout=60) as r:
            return r.status, r.headers.get("Content-Type"), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type") if e.headers else None, b""


@contextmanager
def egress(cfg: BrowserConfig):
    """The browser config to launch with, for as long as the block runs: ``cfg``
    itself, or — when the SSH tunnel is configured (``PARLAMONITOR_SSH_HOST``) — a
    copy whose ``proxy`` is the tunnel's local end, so the browser, the media
    downloads and yt-dlp all leave from the SSH host. The tunnel wins over
    ``FBARCHIVE_PROXY``.

    It fails closed (:class:`SSHProxyError`): a half-configured or unreachable
    tunnel never falls back to the direct route, since the logged-in session
    suddenly coming from another IP is exactly what the tunnel is there to avoid."""
    if cfg.ssh_host and not cfg.ssh_key:
        raise SSHProxyError("PARLAMONITOR_SSH_HOST is set but PARLAMONITOR_SSH_KEY is not")
    tunnel = SSHProxy.from_config(cfg)
    if tunnel is None:
        yield cfg
        return
    if cfg.proxy:
        logger.warning("FBARCHIVE_PROXY is ignored: the SSH tunnel (PARLAMONITOR_SSH_HOST) "
                       "takes its place")
    tunnel.start()
    try:
        yield replace(cfg, proxy=tunnel.requests_proxies()["https"])
    finally:
        tunnel.close()


class Capture:
    """Responses a page received, read in the main flow (reading a body inside
    the event callback is unreliable in the sync API).

    Only responses whose request has *finished* are read: Playwright's
    ``response.text()`` waits for the body to complete and has no timeout, and
    facebook.com keeps some GraphQL responses streaming open indefinitely (seen
    on real pages: a whole run hung on its first permalink for an hour). A
    response still open after ``grace_s`` is left for a later drain, waited for
    only once, and dropped by :meth:`close`."""

    def __init__(self, page, match: Callable[[str, str], bool], grace_s: float = 3.0):
        self._pending: list = []
        self._done: dict[int, object] = {}      # id(request) → request: finished or failed
        self._waited: set[int] = set()          # id(response) already given its grace period
        self._seen_at: dict[int, float] = {}
        self._match = match
        self.grace_s = grace_s
        self.page = page
        page.on("response", self._on_response)
        page.on("requestfinished", self._on_done)
        page.on("requestfailed", self._on_done)

    def _on_response(self, resp) -> None:
        try:
            if self._match(resp.url, resp.request.resource_type):
                self._pending.append(resp)
                self._seen_at[id(resp)] = time.monotonic()
        except Exception:                   # noqa: BLE001 — never break the page
            pass

    def _on_done(self, req) -> None:
        try:
            if self._match(req.url, req.resource_type):
                self._done[id(req)] = req
        except Exception:                   # noqa: BLE001
            pass

    def _finished(self, resp) -> bool:
        return id(resp.request) in self._done

    def close(self) -> None:
        for event, handler in (("response", self._on_response),
                               ("requestfinished", self._on_done),
                               ("requestfailed", self._on_done)):
            try:
                self.page.remove_listener(event, handler)
            except Exception:               # noqa: BLE001
                pass
        open_ = [self._describe(r) for r in self._pending if not self._finished(r)]
        if open_:
            logger.debug("skipped %d response(s) still streaming: %s", len(open_), open_[:5])
        self._pending, self._done, self._waited, self._seen_at = [], {}, set(), {}

    def _describe(self, resp) -> str:
        """``QueryName (open 12s)`` — for the logs."""
        name = "?"
        try:
            form = parse_qs(resp.request.post_data or "")
            name = (form.get("fb_api_req_friendly_name") or [resp.url[:60]])[0]
        except Exception:                   # noqa: BLE001
            pass
        age = time.monotonic() - self._seen_at.get(id(resp), time.monotonic())
        return f"{name} (open {age:.0f}s)"

    def drain(self) -> list[tuple[str, str, str]]:
        """``[(url, resource_type, body_text)]`` for every captured response that
        has finished since the last call."""
        deadline = time.monotonic() + self.grace_s
        while time.monotonic() < deadline and any(
                not self._finished(r) and id(r) not in self._waited for r in self._pending):
            try:
                self.page.wait_for_timeout(200)     # lets the finish events arrive
            except Exception:               # noqa: BLE001 — page closed / navigated away
                break
        out, keep = [], []
        pending, self._pending = self._pending, []
        for resp in pending:
            if not self._finished(resp):
                self._waited.add(id(resp))
                keep.append(resp)
                continue
            self._done.pop(id(resp.request), None)
            self._waited.discard(id(resp))
            try:
                out.append((resp.url, resp.request.resource_type, resp.text()))
            except Exception as e:          # noqa: BLE001 — evicted / redirected / failed bodies
                logger.debug("could not read %s: %s", resp.url[:100], e)
        self._pending = keep + self._pending
        if keep:
            logger.debug("drain: read %d, %d still streaming: %s", len(out), len(keep),
                         [self._describe(r) for r in keep][:5])
        return out


def _cmdline(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            return fh.read().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        return ""


def _children(pid: int) -> list[int]:
    return [c for c in _descendants(pid, depth=1)]


def _descendants(pid: int, depth: int | None = None) -> list[int]:
    """Every process below ``pid`` (Linux ``/proc``; empty elsewhere)."""
    children: dict[int, list[int]] = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return []
    for d in entries:
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/stat") as fh:
                ppid = int(fh.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        children.setdefault(ppid, []).append(int(d))
    out, stack = [], [(pid, 0)]
    while stack:
        parent, level = stack.pop()
        if depth is not None and level >= depth:
            continue
        for c in children.get(parent, []):
            out.append(c)
            stack.append((c, level + 1))
    return out


class Watchdog:
    """Per-page deadline for browser work that hangs, whatever the cause.

    Armed when a page starts; if it is still running ``timeout_s`` later, the
    browser is killed (:meth:`BrowserSession.kill`), which makes the stuck call
    raise so the run can restart the browser and go on with the next page. Should
    even that not unstick it, the page is recorded as failed (so the next run does
    not start with it again) and the process exits: a daemon is restarted by its
    supervisor, a one-off run resumes with the next page the next time."""

    def __init__(self, timeout_s: float, db_path: Path | None = None, *,
                 exit_after_s: float = 120.0):
        self.timeout_s = timeout_s
        self.db_path = db_path
        self.exit_after_s = exit_after_s
        self.fired = False
        self._timer: threading.Timer | None = None
        self._returned = threading.Event()

    def arm(self, session: "BrowserSession", label: str) -> None:
        self.disarm()
        self.fired = False
        self._returned.clear()
        if self.timeout_s and self.timeout_s > 0:
            self._timer = threading.Timer(self.timeout_s, self._fire, args=(session, label))
            self._timer.daemon = True
            self._timer.start()

    def disarm(self) -> bool:
        """Stop the clock; True if it had fired (the browser is dead)."""
        self._returned.set()
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        return self.fired

    def _fire(self, session: "BrowserSession", label: str) -> None:
        self.fired = True
        logger.error("%s: still running after %.0f min — killing the browser to unstick it",
                     label, self.timeout_s / 60)
        session.kill()
        if self._returned.wait(self.exit_after_s):
            return
        logger.critical("%s: the run did not recover after the browser was killed — exiting",
                        label)
        if self.db_path is not None:
            try:
                db = sqlite3.connect(str(self.db_path), timeout=10)
                now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
                db.execute("UPDATE pages SET last_crawled_at=?, status='error', last_error=? "
                           "WHERE page_url=?", (now, "hung: process exited by the watchdog", label))
                db.commit()
                db.close()
            except sqlite3.Error as e:
                logger.error("could not record the hung page: %s", e)
        logging.shutdown()
        os._exit(75)                        # EX_TEMPFAIL


def is_payload(url: str, resource_type: str) -> bool:
    return "/api/graphql" in url


class BrowserSession:
    def __init__(self, cfg: BrowserConfig, profile_dir: Path, cookies: list[dict] | None,
                 cookies_source: str | None = None):
        self.cfg = cfg
        self.profile_dir = Path(profile_dir)
        self.cookies = cookies or []
        self.cookies_source = cookies_source
        self._pw = None
        self.user_agent = cfg.user_agent
        self.context = None

    # --- lifecycle --------------------------------------------------------

    def __enter__(self) -> "BrowserSession":
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        chromium = self._pw.chromium
        exe = self.cfg.chromium or None
        ua = self.cfg.user_agent
        if not ua:
            probe = chromium.launch(executable_path=exe, headless=True)
            ua = _chrome_ua(probe.version)
            probe.close()
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        try:
            self.profile_dir.chmod(0o700)
        except OSError:
            pass
        w, h = self.cfg.viewport
        args = ["--disable-blink-features=AutomationControlled",
                "--disable-features=Translate,MediaRouter"]
        if self.cfg.proxy:
            # WebRTC's UDP does not go through an HTTP proxy, and would show Facebook
            # the real address the proxy (or the SSH tunnel) is there to hide
            args.append("--force-webrtc-ip-handling-policy=disable_non_proxied_udp")
        self.context = chromium.launch_persistent_context(
            user_data_dir=str(self.profile_dir),
            executable_path=exe,
            headless=self.cfg.headless,
            user_agent=ua,
            locale=self.cfg.locale,
            timezone_id=self.cfg.timezone,
            viewport={"width": w, "height": h},
            proxy=_proxy(self.cfg.proxy),
            args=args,
            ignore_default_args=["--enable-automation"],
        )
        self.user_agent = ua
        self.context.set_default_navigation_timeout(self.cfg.nav_timeout_s * 1000)
        self.context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
        self._import_cookies()
        return self

    def __exit__(self, *exc) -> None:
        try:
            if self.context is not None:
                self.context.close()
        finally:
            if self._pw is not None:
                self._pw.stop()

    def kill(self) -> list[int]:
        """Kill the browser (not the Playwright driver), from any thread.

        The way out of a browser call that never returns: with the browser gone
        the driver fails the pending call, and every later one, with
        ``TargetClosedError``, so the crawl unwinds normally. The driver itself
        must live — without it the sync API's dispatcher stops, and the next call
        spins forever instead of raising. Plain ``os.kill``: no Playwright API,
        which is not thread-safe."""
        drivers = [c for c in _children(os.getpid()) if "run-driver" in _cmdline(c)]
        pids = [d for drv in drivers for d in _descendants(drv)]
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        if not pids:
            logger.error("found no browser process to kill (no /proc?)")
        return pids

    def close_quietly(self) -> None:
        """``__exit__`` for a session that may already be dead (after :meth:`kill`)."""
        try:
            self.__exit__(None, None, None)
        except Exception as e:              # noqa: BLE001
            logger.debug("closing the old browser session: %s", e)

    def _import_cookies(self) -> None:
        if not self.cookies:
            return
        digest = hashlib.sha256(json.dumps(self.cookies, sort_keys=True).encode()).hexdigest()
        marker = self.profile_dir / ".fbarchive-cookies"
        if marker.exists() and marker.read_text().strip() == digest and self.current_cookie("c_user"):
            logger.debug("cookie export unchanged; keeping the profile's own (fresher) cookies")
            return
        self.context.add_cookies(self.cookies)
        marker.write_text(digest)
        logger.info("imported %d cookies into the browser profile%s", len(self.cookies),
                    f" from {self.cookies_source}" if self.cookies_source else "")

    # --- helpers ---------------------------------------------------------------

    def current_cookie(self, name: str) -> str | None:
        for c in self.context.cookies("https://www.facebook.com"):
            if c["name"] == name:
                return c["value"]
        return None

    def current_cookies(self) -> list[dict]:
        return self.context.cookies()

    def new_page(self):
        page = self.context.new_page()
        return page

    def fetch(self, url: str) -> tuple[int, str | None, bytes]:
        """GET a media file: through Playwright's request context (same proxy as
        the browser when one is configured), falling back to Python's own HTTP
        client — which, unlike Playwright's, honours ``HTTPS_PROXY`` from the
        environment, the way Chromium itself does on Linux."""
        try:
            resp = self.context.request.get(url, timeout=60_000, fail_on_status_code=False)
            try:
                return resp.status, resp.headers.get("content-type"), resp.body()
            finally:
                resp.dispose()
        except Exception as e:              # noqa: BLE001 — DNS/proxy trouble: try urllib
            logger.debug("playwright fetch failed (%s); retrying with urllib", e)
        return _urllib_get(url, self.cfg.proxy, self.user_agent)

    @staticmethod
    def pause(rng: tuple[float, float], page=None) -> None:
        delay = random.uniform(*rng)
        if page is not None:
            page.wait_for_timeout(delay * 1000)
        else:
            time.sleep(delay)


def check_landing(page, requested_url: str) -> None:
    """Raise if the browser ended up on a login/checkpoint page or a block notice."""
    url = page.url
    path = re.sub(r"^https?://[^/]+", "", url)
    if any(path.startswith(p) for p in LOGIN_PATHS):
        raise LoginRequired(f"redirected to {url} while opening {requested_url}")
    try:
        body = page.inner_text("body", timeout=5_000)[:20_000]
    except Exception:                       # noqa: BLE001
        body = ""
    if BLOCK_PATTERNS.search(body):
        raise TemporarilyBlocked(BLOCK_PATTERNS.search(body).group(0))


def check_logged_in(session: "BrowserSession", page, requested_url: str) -> None:
    """Raise :class:`LoginRequired` if a session that was given cookies has been
    logged out. Facebook does not always redirect a dead session to /login: it
    shows the page logged out (a few posts, then a "see more on Facebook" login
    dialog) and drops the ``c_user`` cookie. Archiving that would silently cut every
    timeline short, so the run must stop and ask for fresh cookies instead."""
    if not session.cookies:
        return                              # a deliberately logged-out crawl
    if not session.current_cookie("c_user"):
        raise LoginRequired(f"logged out (no c_user cookie) while opening {requested_url}")
    try:
        login_form = page.locator('input[name="pass"]').count() > 0
    except Exception:                       # noqa: BLE001
        login_form = False
    if login_form:
        raise LoginRequired(f"logged out (login form on the page) while opening {requested_url}")


def page_unavailable(page) -> bool:
    try:
        body = page.inner_text("body", timeout=5_000)[:20_000]
    except Exception:                       # noqa: BLE001
        return False
    return bool(UNAVAILABLE_PATTERNS.search(body))


def dismiss_overlays(page) -> None:
    """Close the cookie-consent banner and the logged-out "log in to see more"
    dialog if they show up; harmless (and quick) when they do not."""
    try:
        dialogs = page.locator('div[role="dialog"]')
        if not dialogs.count():
            return
        for btn in dialogs.locator('div[role="button"], button').all()[:40]:
            try:
                label = (btn.inner_text(timeout=300) or "").strip()
            except Exception:               # noqa: BLE001
                continue
            if CONSENT_BUTTONS.match(label):
                btn.click(timeout=2_000)
                page.wait_for_timeout(800)
                break
        close = page.locator('div[role="dialog"] [aria-label="Close"], '
                             'div[role="dialog"] [aria-label="Bezárás"]')
        if close.count():
            close.first.click(timeout=2_000)
    except Exception:                       # noqa: BLE001
        pass


def scroll(page, max_steps: int = 10) -> None:
    """Scroll down like a person would, in wheel steps of less than a screen, until
    near the bottom — so that every post passes through the viewport (Facebook
    lazy-loads parts of a post, such as a link preview's target, only once it is
    visible) and the feed's sentinel then triggers the next page."""
    try:
        for _ in range(max_steps):
            page.mouse.wheel(0, random.randint(700, 1100))
            page.wait_for_timeout(random.randint(250, 500))
            left = page.evaluate(
                "document.documentElement.scrollHeight - window.scrollY - window.innerHeight")
            if left < 1200:
                break
    except Exception as e:                  # noqa: BLE001
        logger.debug("scroll failed: %s", e)


@contextmanager
def tab(session: BrowserSession):
    page = session.new_page()
    try:
        yield page
    finally:
        try:
            page.close()
        except Exception:                   # noqa: BLE001
            pass
