"""Load the Facebook account's cookies from whatever export is at hand.

Accepted formats (auto-detected):

* **Netscape ``cookies.txt``** — what "Get cookies.txt LOCALLY" and ``yt-dlp
  --cookies-from-browser … --cookies out.txt`` write;
* **JSON list** — the "Cookie-Editor" / "EditThisCookie" export
  (``expirationDate``, ``sameSite: "no_restriction"`` …);
* **Playwright ``storage_state``** — ``{"cookies": [...], "origins": [...]}``;
* **a raw ``Cookie:`` header** — ``c_user=…; xs=…; datr=…`` copied out of the
  browser DevTools network tab (one line).

Only ``c_user`` and ``xs`` are strictly needed for a logged-in session; ``datr``,
``sb`` and ``fr`` make the session look like the browser it came from and are
worth including.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

REQUIRED = ("c_user", "xs")

_SAMESITE = {
    "lax": "Lax", "strict": "Strict", "none": "None", "no_restriction": "None",
}


class CookieError(ValueError):
    pass


def _norm(name: str, value: str, domain: str = ".facebook.com", path: str = "/",
          expires: float | int | None = None, http_only: bool = False,
          secure: bool = True, same_site: str | None = None) -> dict:
    domain = (domain or ".facebook.com").strip()
    ss = _SAMESITE.get((same_site or "").strip().lower())
    if ss is None:
        ss = "None" if secure else "Lax"
    if ss == "None" and not secure:
        ss = "Lax"                    # browsers drop SameSite=None without Secure
    cookie = {
        "name": name, "value": value, "domain": domain, "path": path or "/",
        "httpOnly": bool(http_only), "secure": bool(secure), "sameSite": ss,
        "expires": float(expires) if expires and float(expires) > 0 else -1,
    }
    return cookie


def _from_netscape(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        http_only = False
        if line.startswith("#HttpOnly_"):
            http_only, line = True, line[len("#HttpOnly_"):]
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.rstrip("\r\n").split("\t")
        if len(parts) < 7:
            continue
        domain, _flag, path, secure, expires, name, value = parts[:7]
        out.append(_norm(name, value, domain, path, int(expires or 0) or None,
                         http_only, secure.upper() == "TRUE"))
    return out


def _from_json(data) -> list[dict]:
    if isinstance(data, dict):
        data = data.get("cookies", [])
    if not isinstance(data, list):
        raise CookieError("JSON cookie export must be a list or {\"cookies\": [...]}")
    out = []
    for c in data:
        if not isinstance(c, dict) or "name" not in c:
            continue
        expires = c.get("expires", c.get("expirationDate", c.get("expiry")))
        if c.get("session") is True:
            expires = None
        out.append(_norm(
            c["name"], str(c.get("value", "")), c.get("domain") or ".facebook.com",
            c.get("path") or "/", expires, c.get("httpOnly", False),
            c.get("secure", True), c.get("sameSite")))
    return out


def _from_header(text: str) -> list[dict]:
    text = text.strip()
    if text.lower().startswith("cookie:"):
        text = text[len("cookie:"):]
    out = []
    for part in text.split(";"):
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        if name.strip():
            out.append(_norm(name.strip(), value.strip(), http_only=True))
    return out


def parse_cookies(text: str) -> list[dict]:
    """Parse any supported cookie export into Playwright cookie dicts."""
    stripped = text.strip()
    if not stripped:
        raise CookieError("cookie file is empty")
    if stripped[0] in "[{":
        try:
            return _from_json(json.loads(stripped))
        except json.JSONDecodeError as e:
            raise CookieError(f"cookie file looks like JSON but is not: {e}") from e
    if "\t" in stripped or stripped.startswith("# Netscape") or stripped.startswith("# HTTP Cookie"):
        return _from_netscape(text)
    if "=" in stripped and "\n" not in stripped:
        return _from_header(stripped)
    raise CookieError("unrecognised cookie format (expected cookies.txt, JSON, "
                      "or a one-line Cookie header)")


def facebook_only(cookies: list[dict]) -> list[dict]:
    """Drop cookies for other sites that a whole-browser export may contain —
    there is no reason to hand them to the archiver's browser."""
    return [c for c in cookies
            if c["domain"].lstrip(".").endswith(("facebook.com", "fbcdn.net", "fb.com"))]


def load_cookies(path: str | Path) -> list[dict]:
    p = Path(path)
    if not p.exists():
        raise CookieError(f"cookie file not found: {p}")
    cookies = facebook_only(parse_cookies(p.read_text(encoding="utf-8-sig")))
    if not cookies:
        raise CookieError(f"{p}: no facebook.com cookies in the file")
    return cookies


def missing_required(cookies: list[dict]) -> list[str]:
    names = {c["name"] for c in cookies}
    return [n for n in REQUIRED if n not in names]


def expired(cookies: list[dict], now: float | None = None) -> list[str]:
    now = time.time() if now is None else now
    return [c["name"] for c in cookies
            if c["name"] in REQUIRED and c["expires"] not in (-1, None) and c["expires"] < now]


def account_id(cookies: list[dict]) -> str | None:
    for c in cookies:
        if c["name"] == "c_user":
            return c["value"]
    return None


def to_netscape(cookies: list[dict]) -> str:
    """Playwright cookies → a Netscape cookies.txt (for yt-dlp)."""
    lines = ["# Netscape HTTP Cookie File"]
    for c in cookies:
        domain = c["domain"]
        include_sub = "TRUE" if domain.startswith(".") else "FALSE"
        expires = int(c["expires"]) if c.get("expires", -1) and c["expires"] > 0 else 0
        prefix = "#HttpOnly_" if c.get("httpOnly") else ""
        lines.append("\t".join([prefix + domain, include_sub, c.get("path", "/"),
                                "TRUE" if c.get("secure") else "FALSE", str(expires),
                                c["name"], c["value"]]))
    return "\n".join(lines) + "\n"
