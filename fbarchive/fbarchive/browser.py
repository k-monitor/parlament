"""A real Chromium, logged in with the account's cookies, recording what it receives.

Why a browser and not plain HTTP: facebook.com's timeline is fetched by its own
JavaScript with per-session tokens (``fb_dtsg``, ``lsd``, rotating ``doc_id``s);
replaying those by hand breaks every few weeks, while a browser that simply
scrolls the page gets the same data the site shows a person. The archiver only
*listens* to the responses the page makes (``/api/graphql/`` and the HTML
document) — it does not replay or forge any request.

The profile directory is persistent: Facebook rotates some session cookies, and
a browser that keeps them (and its local storage) looks like the same returning
browser on every run instead of a fresh login. The cookie export is imported
into it once, and again only when the export file changes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import re
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from .config import BrowserConfig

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


class Capture:
    """Responses a page received, read in the main flow (reading a body inside
    the event callback is unreliable in the sync API)."""

    def __init__(self, page, match: Callable[[str, str], bool]):
        self._pending: list = []
        self._match = match
        self.page = page
        page.on("response", self._on_response)

    def _on_response(self, resp) -> None:
        try:
            if self._match(resp.url, resp.request.resource_type):
                self._pending.append(resp)
        except Exception:                   # noqa: BLE001 — never break the page
            pass

    def close(self) -> None:
        try:
            self.page.remove_listener("response", self._on_response)
        except Exception:                   # noqa: BLE001
            pass
        self._pending = []

    def drain(self) -> list[tuple[str, str, str]]:
        """``[(url, resource_type, body_text)]`` for every response captured since
        the last call."""
        out = []
        pending, self._pending = self._pending, []
        for resp in pending:
            try:
                out.append((resp.url, resp.request.resource_type, resp.text()))
            except Exception as e:          # noqa: BLE001 — evicted / redirected bodies
                logger.debug("could not read %s: %s", resp.url[:100], e)
        return out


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
        self.context = chromium.launch_persistent_context(
            user_data_dir=str(self.profile_dir),
            executable_path=exe,
            headless=self.cfg.headless,
            user_agent=ua,
            locale=self.cfg.locale,
            timezone_id=self.cfg.timezone,
            viewport={"width": w, "height": h},
            proxy=_proxy(self.cfg.proxy),
            args=["--disable-blink-features=AutomationControlled",
                  "--disable-features=Translate,MediaRouter"],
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
