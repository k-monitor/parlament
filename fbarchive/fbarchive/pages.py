"""The input CSV: which Facebook page belongs to which representative.

The format is deliberately forgiving, because it is going to be maintained by
hand in a spreadsheet:

* comma, semicolon (Hungarian Excel) or tab separated, with or without a BOM;
* the header names are matched loosely, in English or Hungarian::

      name  | név, nev, képviselő, kepviselo, representative
      id    | rep_id, person_id, personID, kepviselo_id, képviselő_id, kepviseloId
      url   | facebook, facebook_url, fb, fb_url, page, page_url, link, oldal

* a representative with several pages is either several rows, or several URLs
  in the one cell separated by whitespace, ``|`` or ``,`` / ``;`` (whichever is
  not the column separator);
* every other column (party, constituency, notes…) is kept as-is in
  ``representatives.extra_json``.

``id`` is meant to be the parlament.hu ``kepviseloId`` (``personID`` in the
Parlamonitor registry), so the archive joins to the rest of Parlamonitor without
name matching — but any stable identifier works.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

logger = logging.getLogger(__name__)

FACEBOOK_HOSTS = {
    "facebook.com", "www.facebook.com", "m.facebook.com", "mbasic.facebook.com",
    "web.facebook.com", "business.facebook.com", "touch.facebook.com",
    "hu-hu.facebook.com", "en-gb.facebook.com", "fb.com", "www.fb.com",
}

_ALIASES = {
    "name": {"name", "nev", "kepviselo", "kepviselo_nev", "kepviselonev",
             "representative", "representative_name", "full_name", "fullname"},
    "id": {"id", "rep_id", "repid", "person_id", "personid", "kepviselo_id",
           "kepviseloid", "kepviselo_azonosito", "azonosito", "mp_id", "mpid"},
    "url": {"url", "facebook", "facebook_url", "facebookurl", "fb", "fb_url",
            "fburl", "page", "page_url", "pageurl", "link", "oldal",
            "facebook_oldal", "facebook_link", "fb_link"},
}


def _slug(header: str) -> str:
    text = unicodedata.normalize("NFKD", header or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "_", text.strip().lower()).strip("_")


@dataclass
class PageEntry:
    url: str                        # normalised page URL — the page's key
    rep_id: str
    rep_name: str
    extra: dict = field(default_factory=dict)
    source_url: str = ""            # the URL exactly as written in the CSV


def normalize_page_url(raw: str) -> str:
    """Canonical form of a Facebook page/profile URL, used as the page's key.

    ``m.``/``mbasic.``/``web.`` hosts and ``fb.com`` become ``www.facebook.com``;
    tracking query strings, fragments and trailing slashes go; ``profile.php``
    keeps its ``id``. Vanity names are case-insensitive on Facebook, so they are
    lower-cased. A non-Facebook URL is returned with only the trailing slash
    stripped (useful for tests against a local mock)."""
    raw = (raw or "").strip().strip("<>\"'")
    if not raw:
        raise ValueError("empty URL")
    if "://" not in raw:
        if raw.startswith("@"):
            raw = raw[1:]
        if "/" not in raw and "." not in raw:          # bare vanity name
            raw = f"https://www.facebook.com/{raw}"
        else:
            raw = "https://" + raw
    u = urlparse(raw)
    host = (u.hostname or "").lower()
    if host not in FACEBOOK_HOSTS:
        return urlunparse((u.scheme, u.netloc, u.path.rstrip("/") or "/", "",
                           u.query, ""))
    path = re.sub(r"/+", "/", u.path).rstrip("/")
    query = ""
    if path.lower() in ("/profile.php", "/people", ""):
        ids = parse_qs(u.query).get("id")
        if ids:
            query = urlencode({"id": ids[0]})
        path = "/profile.php" if ids else path
    else:
        # /pg/Name/posts → /Name ; /Name/posts, /Name/about, … → /Name
        parts = [p for p in path.split("/") if p]
        if parts and parts[0].lower() == "pg" and len(parts) > 1:
            parts = parts[1:]
        if parts and parts[0].lower() == "people":
            parts = parts[:3]                       # /people/<Name>/<id>
        elif parts:
            parts = parts[:1]
        if parts and parts[0].lower() != "people":
            parts[0] = parts[0].lower()
        path = "/" + "/".join(parts)
    return urlunparse(("https", "www.facebook.com", path, "", query, ""))


def page_handle(url: str) -> str:
    """A short, filesystem-safe name for a page (for logs and debug dumps)."""
    u = urlparse(url)
    qs = parse_qs(u.query)
    base = qs["id"][0] if "id" in qs else (u.path.strip("/").split("/")[-1] or u.netloc)
    return re.sub(r"[^A-Za-z0-9._-]+", "_", base)[:80] or "page"


def _split_urls(cell: str, delimiter: str) -> list[str]:
    """Several URLs in one cell: split on whitespace, ``|``, and whichever of
    ``,``/``;`` is not the column separator."""
    extra = "".join(c for c in ",;" if c != delimiter)
    return [p for p in re.split(rf"[\s|{extra}]+", cell or "") if p.strip()]


def read_pages_csv(path: str | Path) -> list[PageEntry]:
    """Parse the representatives ↔ pages CSV into one entry per (page, rep).

    Rows without a URL are skipped with a warning (the spreadsheet may list every
    MP, including the ones with no page); a malformed URL is skipped the same way
    rather than failing the whole run."""
    text = Path(path).read_bytes().decode("utf-8-sig", errors="replace")
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ";" if sample.count(";") > sample.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = [r for r in reader if any(c.strip() for c in r)]
    if not rows:
        return []
    header = [_slug(h) for h in rows[0]]
    col: dict[str, int] = {}
    for i, h in enumerate(header):
        for key, aliases in _ALIASES.items():
            if key not in col and h in aliases:
                col[key] = i
    if "url" not in col:
        # A header-less file: name, id, url in that order.
        if len(rows[0]) >= 3 and "facebook" in rows[0][2].lower():
            col = {"name": 0, "id": 1, "url": 2}
            header = ["name", "id", "url"] + [f"col{i}" for i in range(3, len(rows[0]))]
            rows = [header] + rows
        else:
            raise ValueError(
                f"{path}: no Facebook URL column found in header {rows[0]!r}; "
                f"expected one of {sorted(_ALIASES['url'])}")
    entries: list[PageEntry] = []
    seen: set[tuple[str, str]] = set()
    no_url: list[str] = []
    for lineno, row in enumerate(rows[1:], start=2):
        def cell(key: str) -> str:
            i = col.get(key)
            return row[i].strip() if i is not None and i < len(row) else ""
        name, rep_id = cell("name"), cell("id")
        urls = _split_urls(cell("url"), delimiter)
        if not urls:
            no_url.append(name or rep_id or f"line {lineno}")
            continue
        if not rep_id:
            rep_id = name or ""
            if not rep_id:
                logger.warning("%s:%d: row has neither name nor id — skipped", path, lineno)
                continue
        extra = {rows[0][i].strip(): row[i].strip() for i in range(len(row))
                 if i < len(rows[0]) and i not in col.values() and row[i].strip()}
        for raw in urls:
            try:
                url = normalize_page_url(raw)
            except ValueError as e:
                logger.warning("%s:%d: bad URL %r (%s) — skipped", path, lineno, raw, e)
                continue
            if (url, rep_id) in seen:
                continue
            seen.add((url, rep_id))
            entries.append(PageEntry(url=url, rep_id=rep_id, rep_name=name or rep_id,
                                     extra=extra, source_url=raw))
    if no_url:
        # one line, not one per row: the full MP list has dozens without a page
        logger.info("%s: %d rows without a Facebook URL skipped: %s", path, len(no_url),
                    ", ".join(no_url))
    return entries
