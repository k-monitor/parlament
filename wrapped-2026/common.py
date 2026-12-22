"""Shared plumbing for the Parlamonitor Wrapped 2026 scripts.

Everything here talks to the *public* production API over HTTP (read-only GETs),
never to a database: the scripts are a one-off, separate from the webapp.

Settings (environment variables):

  WRAPPED_API        API root (default https://parlamonitor.k-monitor.hu/api/v1)
  WRAPPED_YEAR       calendar year to report on (default 2026)
  WRAPPED_OUT        output directory (default ./out next to the scripts)
  WRAPPED_CACHE_TTL  seconds a cached response stays valid (default 86400;
                     0 = always refetch). Cache lives in ./.cache
  WRAPPED_DELAY      pause after each uncached request, seconds (default 0.25)
  WRAPPED_WORKERS    parallel requests for bulk fetches (default 3)

The year is a *calendar* year, so it spans a cycle change (2026: the last
sittings of cycle 42 in Jan-Mar, then cycle 43 from May). Every script scopes by
date, never by cycle alone.
"""
from __future__ import annotations

import csv
import functools
import hashlib
import json
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

API = os.environ.get("WRAPPED_API", "https://parlamonitor.k-monitor.hu/api/v1").rstrip("/")
SITE = API.rsplit("/api/", 1)[0]
YEAR = int(os.environ.get("WRAPPED_YEAR", "2026"))
DATE_FROM = f"{YEAR}-01-01"
DATE_TO = f"{YEAR}-12-31"

HERE = Path(__file__).resolve().parent
OUT = Path(os.environ.get("WRAPPED_OUT", HERE / "out"))
CACHE = HERE / ".cache"
CACHE_TTL = float(os.environ.get("WRAPPED_CACHE_TTL", 24 * 3600))
DELAY = float(os.environ.get("WRAPPED_DELAY", "0.25"))
WORKERS = max(1, int(os.environ.get("WRAPPED_WORKERS", "3")))

USER_AGENT = "parlamonitor-wrapped/1.0 (one-off year recap script)"


class NotFound(Exception):
    pass


def log(*parts) -> None:
    print(*parts, file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# HTTP with a disk cache
# ---------------------------------------------------------------------------

def url_for(path: str, params=None) -> str:
    """``params`` is a dict or a list of pairs; list values repeat the key
    (``period=42&period=43``), None values are dropped."""
    pairs: list[tuple[str, str]] = []
    items = params.items() if isinstance(params, dict) else (params or [])
    for k, v in items:
        if v is None:
            continue
        if isinstance(v, (list, tuple)):
            pairs.extend((k, str(x)) for x in v)
        else:
            pairs.append((k, str(v)))
    query = urllib.parse.urlencode(pairs)
    return f"{API}{path}" + (f"?{query}" if query else "")


def _cache_file(url: str) -> Path:
    return CACHE / (hashlib.sha1(url.encode()).hexdigest() + ".json")


_stats = {"fetched": 0, "cached": 0}
_stats_lock = threading.Lock()


def get(path: str, params=None, *, ttl: float | None = None):
    """GET one API path as JSON, through the disk cache. Retries on 429/5xx with
    backoff (honouring Retry-After); a 404 raises ``NotFound``."""
    url = url_for(path, params)
    ttl = CACHE_TTL if ttl is None else ttl
    f = _cache_file(url)
    if ttl > 0 and f.exists() and time.time() - f.stat().st_mtime < ttl:
        with _stats_lock:
            _stats["cached"] += 1
        return json.loads(f.read_text())["body"]

    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/json"})
    wait = 2.0
    for attempt in range(6):
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                body = json.loads(r.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise NotFound(url) from e
            if e.code in (429, 500, 502, 503, 504) and attempt < 5:
                retry = e.headers.get("Retry-After")
                pause = float(retry) if retry and retry.isdigit() else wait
                log(f"  HTTP {e.code} on {url} - retrying in {pause:.0f}s")
                time.sleep(pause)
                wait *= 2
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt < 5:
                log(f"  {e} on {url} - retrying in {wait:.0f}s")
                time.sleep(wait)
                wait *= 2
                continue
            raise
    CACHE.mkdir(parents=True, exist_ok=True)
    # Own temp file per thread: two workers can fetch the same URL at once.
    tmp = f.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps({"url": url, "body": body}, ensure_ascii=False))
    tmp.replace(f)
    with _stats_lock:
        _stats["fetched"] += 1
    time.sleep(DELAY)
    return body


def get_many(calls, *, workers: int | None = None, label: str = ""):
    """Run ``get`` over ``calls`` — a list of ``(path, params)`` — a few at a time,
    keeping order. A 404 comes back as None."""
    calls = list(calls)
    done = [0]

    def one(call):
        try:
            return get(*call)
        except NotFound:
            return None
        finally:
            done[0] += 1
            if label and (done[0] % 25 == 0 or done[0] == len(calls)):
                log(f"  {label}: {done[0]}/{len(calls)}")

    with ThreadPoolExecutor(max_workers=workers or WORKERS) as ex:
        return list(ex.map(one, calls))


def http_summary() -> str:
    return f"{_stats['fetched']} requests fetched, {_stats['cached']} served from cache"


# ---------------------------------------------------------------------------
# The year's scope
# ---------------------------------------------------------------------------

@functools.cache
def periods_in_year() -> list[int]:
    """The electoral cycles that overlap the calendar year."""
    meta = get("/meta")
    out = []
    for p in meta["periods"]:
        start = p.get("date_start") or "0000"
        end = p.get("date_end") or "9999"
        if start <= DATE_TO and end >= DATE_FROM:
            out.append(p["number"])
    return sorted(out)


def year_filters() -> dict:
    """The filter set every search-style query gets: the calendar year as a
    date range, plus the overlapping cycles (which lets the server bound its
    full-text scan — the result is the same without it, only slower)."""
    return {"date_from": DATE_FROM, "date_to": DATE_TO, "period": periods_in_year()}


def sitting_days(*, include_unprocessed: bool = True,
                 periods: list[int] | None = None, whole_periods: bool = False) -> list[dict]:
    """Every sitting day of the year that has been held and has speeches, oldest
    first, as the `/proceedings/sessions` rows. Announced-but-not-held days
    (status ``scheduled``) are dropped. ``whole_periods`` keeps every day of the
    cycles instead of only the year's."""
    periods = periods or periods_in_year()
    rows, offset = [], 0
    while True:
        page = get("/proceedings/sessions",
                   {"period": periods, "limit": 200, "offset": offset}, ttl=3600)
        rows.extend(page["sessions"])
        offset += page["limit"]
        if offset >= page["total"] or not page["sessions"]:
            break
    days = [r for r in rows
            if (whole_periods or (r["date"] or "").startswith(str(YEAR)))
            and r.get("status") != "scheduled" and r.get("speeches")]
    if not include_unprocessed:
        days = [r for r in days if r.get("processing") in (None, "complete")]
    days.sort(key=lambda r: (r["date"], r["sitting"]))
    return days


def session_details(days: list[dict]) -> list[dict]:
    """The full sitting-day payload (agenda + speeches) for each day."""
    return get_many([(f"/proceedings/sessions/{d['id']}", None) for d in days],
                    label="sitting days")


def iter_speeches(detail: dict):
    """Every speech of a sitting day, with its agenda item and day attached."""
    s = detail["session"]
    for item in detail.get("agenda") or []:
        for sp in item.get("speeches") or []:
            yield {**sp, "agenda": item, "session_id": s["id"], "date": s["date"],
                   "period": s["period"]}


def processing_note(days: list[dict]) -> str:
    states: dict[str, int] = {}
    for d in days:
        states[d.get("processing") or "n/a"] = states.get(d.get("processing") or "n/a", 0) + 1
    return ", ".join(f"{k}: {v}" for k, v in sorted(states.items()))


# ---------------------------------------------------------------------------
# Full-text search helpers (the same index the public search page uses)
# ---------------------------------------------------------------------------
# Only /search/trend and /search/breakdown are used: they describe the same
# result set as /search but, unlike /search, are not counted into the site's
# search analytics, so these scripts leave the PRIV-1 keyword statistics alone.
#
# Query syntax is the site's: a bare word is a prefix term ("karácsony" also
# matches "karácsonyi", "karácsonykor"); "quoted" is an exact token/phrase;
# several terms = all must occur in the same sentence; a hyphenated word
# ("Egyesült-Államok") is a phrase whose last word is a prefix. Matching is
# case- and accent-insensitive. The unit counted is a *sentence*.

def search_trend(q: str, **filters) -> tuple[int, list[dict]]:
    """(total matching sentences, time buckets) for a query."""
    params = {**year_filters(), **filters, "q": q}
    d = get("/proceedings/search/trend", params)
    if not isinstance(d, dict):
        return 0, []
    buckets = d.get("buckets") or []
    return sum(b["hits"] for b in buckets), buckets


def search_breakdown(q: str, limit: int = 50, **filters) -> dict:
    """Top speakers and factions by matching sentences (top ``limit`` each)."""
    params = {**year_filters(), **filters, "q": q, "limit": limit}
    return get("/proceedings/search/breakdown", params)


def breakdown_tally(queries: list[str], minus: list[str] = (), key: str = "speakers",
                    limit: int = 50) -> tuple[list[tuple[str, str, int]], bool]:
    """Add up the breakdown groups (``speakers`` or ``factions``) of several
    queries and take away those of ``minus`` (each a subset of the first set's
    matches). Returns ``[(label, id, hits)]`` best first, and whether the result
    is exact: it is while every list came back shorter than the cap."""
    counts: dict = {}
    names = {}
    complete = True
    for sign, qs in ((1, queries), (-1, minus)):
        for q in qs:
            rows = search_breakdown(q, limit=limit)[key]
            complete &= len(rows) < limit
            for r in rows:
                k = r.get("person_id") or r.get("faction_id")
                counts[k] = counts.get(k, 0) + sign * r["hits"]
                names[k] = r["label"]
    ranked = sorted(((names[k], k, n) for k, n in counts.items() if n > 0),
                    key=lambda t: (-t[2], t[0]))
    return ranked, complete


def search_link(q: str) -> str:
    query = urllib.parse.urlencode({"q": q, "date_from": DATE_FROM, "date_to": DATE_TO,
                                    "cycle": ",".join(map(str, periods_in_year()))})
    return f"{SITE}/search?{query}"


def fold(text: str) -> str:
    """Lower-case and strip diacritics, as the search index tokenizer does
    (unicode61, remove_diacritics 2)."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


_TOKEN = re.compile(r"[^\W_]+")


def tokens(text: str) -> list[str]:
    return _TOKEN.findall(fold(text))


_QUERY_PART = re.compile(r'"([^"]+)"|(\S+)')


@functools.cache
def _compile(query: str) -> tuple:
    """A query as the site's search builds it (app/search.py build_match): each
    part a phrase of folded tokens, its last token a prefix for a bare word of
    2+ characters, exact for a "quoted" one; all parts must occur."""
    parts = []
    for m in _QUERY_PART.finditer(query):
        phrase, word = m.group(1), m.group(2)
        if phrase is not None:
            toks = tokens(phrase)
            if toks:
                parts.append((tuple(toks), False))
        elif word is not None:
            cleaned = word.replace('"', "")
            toks = tokens(cleaned)
            if toks:
                parts.append((tuple(toks), len(cleaned) >= 2))
    return tuple(parts)


def _has_phrase(seq: list[str], toks: tuple, prefix_last: bool) -> bool:
    n = len(toks)
    for i in range(len(seq) - n + 1):
        if seq[i:i + n - 1] == list(toks[:-1]):
            last = seq[i + n - 1]
            if last.startswith(toks[-1]) if prefix_last else last == toks[-1]:
                return True
    return False


def sentence_matches(text: str, query: str) -> bool:
    """Whether the site search would return this sentence for ``query`` — its
    local twin, for counting inside speech texts fetched one by one."""
    parts = _compile(query)
    if not parts:
        return False
    seq = tokens(text)
    return all(_has_phrase(seq, toks, pre) for toks, pre in parts)


# ---------------------------------------------------------------------------
# Chairing turns
# ---------------------------------------------------------------------------
# The search counts every sentence of a person's speeches, including the turns
# they spent in the chair (announcing, reading reports, logging the applause
# for the previous speaker). For "who said X most" those are not theirs, so the
# scripts take them out. Only the year's ~13 chairs are affected, and they make
# few speeches of their own, so their own speeches are recounted from the text.

@functools.cache
def year_speeches() -> dict:
    """person_id -> own (non-chairing) and chairing speech uids with text this
    year, and the faction their chairing turns are filed under."""
    out: dict = {}
    for d in session_details(sitting_days()):
        for sp in iter_speeches(d):
            pid = (sp.get("speaker") or {}).get("person_id")
            if not pid:
                continue
            row = out.setdefault(pid, {"own": [], "chair": [], "chair_factions": {}})
            if sp["procedural"]:
                if sp.get("faction"):
                    f = sp["faction"]["label"]
                    row["chair_factions"][f] = row["chair_factions"].get(f, 0) + 1
            if sp.get("has_text"):
                row["chair" if sp["procedural"] else "own"].append(sp["uid"])
    return out


def chairs() -> set[str]:
    return {pid for pid, r in year_speeches().items()
            if r["chair"] or r["chair_factions"]}


def _texts(uids: list[str]) -> list[list[str]]:
    got = get_many([(f"/proceedings/speeches/{u}/text", None) for u in uids])
    return [[s["text"] for s in (t or {}).get("sentences") or []] for t in got]


def local_count(uids: list[str], queries, minus=()) -> int:
    """The search's arithmetic (sum over queries, minus the subtracted ones)
    over the sentences of these speeches."""
    n = 0
    for sentences in _texts(uids):
        for s in sentences:
            n += sum(sentence_matches(s, q) for q in queries)
            n -= sum(sentence_matches(s, q) for q in minus)
    return n


def person_raw(pid: str, queries, minus=()) -> int:
    """The search count for one person, chairing turns included."""
    return (sum(search_trend(q, person_id=pid)[0] for q in queries)
            - sum(search_trend(q, person_id=pid)[0] for q in minus))


def chair_hits(pid: str, queries, minus=(), raw: int | None = None) -> int:
    """How many of a person's matches this year fell in their chairing turns -
    counted on whichever side (own speeches or chairing turns) is smaller."""
    r = year_speeches().get(pid)
    if not r or not r["chair"]:
        return 0
    if len(r["chair"]) <= len(r["own"]):
        return local_count(r["chair"], queries, minus)
    if raw is None:
        raw = person_raw(pid, queries, minus)
    return raw - local_count(r["own"], queries, minus)


def drop_chair_turns(speakers, factions, queries, minus=(), complete: bool = True):
    """Take chairing turns out of a ``breakdown_tally`` result (speakers and
    factions). Returns both lists re-ranked. ``complete`` says whether the
    speaker list holds everyone with a match (then a chair absent from it has
    none)."""
    sp = {pid: [label, n] for label, pid, n in speakers}
    fa = {label: [label, fid, n] for label, fid, n in (factions or [])}
    for pid in chairs():
        if pid in sp:
            raw = sp[pid][1]
        elif complete:
            continue
        else:
            raw = person_raw(pid, queries, minus)
        if not raw:
            continue
        ch = chair_hits(pid, queries, minus, raw)
        if pid in sp:
            sp[pid][1] = raw - ch
        cf = year_speeches()[pid]["chair_factions"]
        if ch and cf:
            f = max(cf.items(), key=lambda kv: kv[1])[0]
            if f in fa:
                fa[f][2] -= ch
    speakers = sorted(((lab, pid, n) for pid, (lab, n) in sp.items() if n > 0),
                      key=lambda t: (-t[2], t[0]))
    factions = sorted((tuple(v) for v in fa.values() if v[2] > 0),
                      key=lambda t: (-t[2], t[0]))
    return speakers, factions


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def out_dir(name: str) -> Path:
    d = OUT / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_csv(path: Path, rows: list[dict], fields: list[str] | None = None) -> Path:
    fields = fields or (list(rows[0].keys()) if rows else [])
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return path


def write_json(path: Path, obj) -> Path:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2))
    return path


def print_table(rows: list[dict], fields: list[str], n: int = 15, title: str = "") -> None:
    """A preview of the top rows to stdout, tab-separated (header row first) so
    it pastes straight into a spreadsheet. Cells are never cut short."""
    if title:
        print(f"\n{title}")
    rows = rows[:n]
    if not rows:
        print("(nothing)")
        return
    print("\t".join(fields))
    for r in rows:
        print("\t".join(_cell(r.get(f)) for f in fields))


_CELL_BREAKS = re.compile(r"[\t\r\n]+")


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.1f}"  # no thousands separator: a spreadsheet would misread it
    return _CELL_BREAKS.sub(" ", str(v))


def hours(seconds: float) -> str:
    seconds = int(round(seconds or 0))
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
