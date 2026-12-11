"""Read-only SQLite access for the API (ING-2 / NFR-2).

The backend never writes: connections are opened in read-only mode against the
file the loader builds and atomically swaps in (DB-4). Each worker thread keeps
its connection open across requests (a connection's page cache is only useful
warm), but re-stats the DB file per request: the loader's atomic ``os.replace``
gives the new file a new inode, so a swap is still picked up by the very next
request with no restart — same zero-downtime behaviour as the old
open-per-request scheme, minus the per-request setup cost.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import unicodedata
from contextlib import contextmanager
# `monotonic` by name: a bare `import time` would be shadowed by datetime's `time`
# on the very next line, which `local_instant` below needs.
from time import monotonic
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from collections.abc import Iterable
from pathlib import Path

from .config import settings


def fold_text(s: str | None) -> str | None:
    """Accent- and case-fold text for diacritic-insensitive matching (FOLD-1..4).

    SQLite's built-in ``LIKE``/``NOCASE`` only case-fold ASCII and never strip
    accents, so the simple name/title/subject filters compare accent-sensitively
    (`dora` would not match *Dóra*). We normalize to NFKD, drop combining marks
    — this correctly folds the full Hungarian set including ``ő``/``ű`` (whose
    NFKD form is o/u + a combining double-acute) — then ``casefold()``. Registered
    on every connection as the SQL function ``fold(x)`` and applied symmetrically
    to both column and query (FOLD-3). Matching only — display text is untouched
    (FOLD-5).
    """
    if s is None:
        return None
    decomposed = unicodedata.normalize("NFKD", s)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return stripped.casefold()


def like_contains(term: str) -> str:
    """A contains-match LIKE pattern that treats user input literally: ``%``,
    ``_`` and ``\\`` in the term are escaped, so e.g. ``q=100%`` matches the
    text "100%" rather than "100" followed by anything. Use together with
    ``ESCAPE '\\'`` on the LIKE."""
    escaped = (term.replace("\\", "\\\\")
                   .replace("%", "\\%")
                   .replace("_", "\\_"))
    return f"%{escaped}%"


def period_list(period: Iterable[int] | None) -> list[int]:
    """Canonical form of the ``period`` query param: sorted, de-duplicated
    electoral-period numbers. An empty list means "all cycles" (no filter).

    Every period-aware endpoint takes ``period`` as a *repeatable* param
    (``?period=42&period=43``), because the site's cycle chooser lets the reader
    scope to several cycles at once; a single ``?period=43`` is the one-element
    case and behaves exactly as it did when the param was scalar.

    Bounded at ``_MAX_PERIODS`` distinct values — far beyond any real scope (the
    House has had a handful of cycles), but enough of a cap that a hand-crafted
    request can't turn the param into a thousand-term ``IN`` list, or a thousand
    distinct aggregate-cache keys.

    When the deployment serves a **window** of cycles rather than the whole
    corpus (``PARLAMONITOR_SITE_CYCLES``, §4A CYC-7), the result is clamped to
    it here — the one place every period-aware query, aggregate-cache key and
    date-range derivation passes through, so no endpoint can be forgotten. The
    clamp only ever narrows: cycles outside the window are dropped, and a
    request left with none of them — including the empty "all cycles" request —
    is answered over the whole window instead of over the corpus. It is
    idempotent (its own output is already inside the window), so applying it
    again downstream in ``period_sql``/``period_key`` changes nothing."""
    nums = sorted({int(p) for p in (period or ())})[:_MAX_PERIODS]
    window = settings.site_periods
    if not window:
        return nums
    return [n for n in nums if n in window] or list(window)


def period_in_scope(period_number: int | None) -> bool:
    """Whether one row's own cycle is inside the served window (§4A CYC-7).

    For the detail pages, which are addressed by id and so carry no ``period``
    param to clamp: a sitting/speech/bill/vote of a cycle the site does not serve
    is answered as *not found*, since inside this deployment it does not exist.
    A row with **no** cycle recorded stays in scope — the window is a statement
    about cycles, and a missing value places nothing outside it (a data gap must
    not silently unpublish a page)."""
    window = settings.site_periods
    return not window or period_number is None or int(period_number) in window


_MAX_PERIODS = 64


def period_sql(period: Iterable[int] | None, column: str) -> str:
    """SQL predicate restricting ``column`` to the selected periods, or ``""``
    when nothing is selected (all cycles).

    The numbers are inlined rather than bound: they are ints (validated by
    FastAPI, re-coerced above), so this is injection-safe, and it lets the
    fragment be spliced into any query regardless of its paramstyle — the
    period-aware queries here use named, qmark and positional binding alike."""
    nums = period_list(period)
    if not nums:
        return ""
    if len(nums) == 1:
        return f"{column} = {nums[0]}"
    return f"{column} IN ({', '.join(str(n) for n in nums)})"


def period_and(period: Iterable[int] | None, column: str) -> str:
    """``period_sql`` prefixed with ``" AND "``, for appending to a WHERE that
    already has at least one condition (``""`` when scope is all cycles)."""
    sql = period_sql(period, column)
    return f" AND {sql}" if sql else ""


def period_key(period: Iterable[int] | None) -> tuple[int, ...]:
    """Hashable canonical scope, for aggregate cache keys (``()`` = all cycles)."""
    return tuple(period_list(period))


def sentence_id_range(db: sqlite3.Connection,
                      period: Iterable[int] | None) -> tuple[int, int] | None:
    """The ``sentence.id`` span the selected cycles occupy, or ``None`` when it
    cannot be bounded (see ``period_sentence_range`` in schema.sql).

    A *hint* for the full-text search: ANDed alongside the exact
    ``speech.period_number`` predicate — never instead of it — it lets FTS5 skip
    doclist entries outside the scope rather than fetching a ``sentence`` and a
    ``speech`` row per match just to reject it. Because the exact predicate stays,
    a bound that is merely correct-but-loose costs only speed.

    Returns ``None`` — meaning "add no range clause" — when the scope is all
    cycles (nothing to narrow), when the table is absent (a DB built before it
    existed), or when **any** requested cycle has no row. That last case is the
    one that matters for correctness: a cycle with no row has an unknown span, so
    including it in a range would risk excluding its sentences. Only a scope whose
    every cycle is accounted for is bounded."""
    nums = period_list(period)
    if not nums:
        return None                       # all cycles — nothing to narrow to
    try:
        row = db.execute(
            "SELECT COUNT(*) AS n, MIN(first_id) AS lo, MAX(last_id) AS hi "
            "FROM period_sentence_range "
            f"WHERE {period_sql(nums, 'period_number')}").fetchone()
    except sqlite3.OperationalError:      # DB built before the table existed
        return None
    if not row or row["n"] != len(nums) or row["lo"] is None:
        return None                       # a cycle we cannot place — do not bound
    return int(row["lo"]), int(row["hi"])


# Office terms are stored as the **UTC instants** upstream reports (a term
# beginning on 9 May 2026 arrives as "2026-05-08T22:00:00Z" — local midnight in
# CEST), while an electoral cycle is bounded by plain **local dates**. Comparing
# the two by date prefix is off by a day for exactly the timestamps this data is
# full of: every House office begins at the first local midnight of a cycle, so a
# prefix comparison files that whole opening cohort under the *previous* cycle.
# The bounds are therefore converted to instants and compared as instants — ISO-8601
# UTC strings in one fixed format sort as the instants they denote.
_HU_TZ = "Europe/Budapest"


def local_instant(day: str, *, end_of_day: bool = False) -> str:
    """A local calendar date as the UTC instant of its first (or last) second,
    formatted like the stored timestamps: ``2026-05-09`` → ``2026-05-08T22:00:00Z``.

    Falls back to CEST (UTC+2) if the platform has no tz database — every Hungarian
    electoral cycle has begun in May, so that is the right offset for every boundary
    this actually compares, and it is only ever a fallback."""
    try:
        tz = ZoneInfo(_HU_TZ)
    except Exception:                     # no tzdata on this platform
        tz = timezone(timedelta(hours=2))
    t = time(23, 59, 59) if end_of_day else time(0, 0, 0)
    local = datetime.combine(date.fromisoformat(day), t, tzinfo=tz)
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def period_bounds(db: sqlite3.Connection,
                   periods: list[int]) -> Optional[tuple[Optional[str], Optional[str]]]:
    """The ``(first instant, last instant)`` spanned by ``periods``, in UTC.

    Office terms are dated, not numbered by cycle, so scoping them to the global
    cycle selection (§4A) means overlapping them with the cycles' span. A still-
    running cycle has no end date — returned as ``None``, i.e. open at that end;
    with no ``periods`` at all ("all cycles") both ends are open.

    Returns ``None`` — distinct from an open-ended range — when the requested
    cycles are ones this DB cannot date. Nothing can be said to overlap them, and
    the caller must answer empty rather than fall back to listing everything."""
    if not periods:
        return None, None
    rows = db.execute(
        "SELECT date_start, date_end FROM electoral_period "
        f"WHERE {period_sql(periods, 'number')}").fetchall()
    starts = [r["date_start"] for r in rows if r["date_start"]]
    if not rows or not starts:
        return None
    # An open-ended cycle in scope leaves the whole range open-ended.
    ends = [r["date_end"] for r in rows]
    return (local_instant(min(starts)),
            (local_instant(max(ends), end_of_day=True) if all(ends) else None))



def open_connection(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or settings.db_path
    if not Path(path).exists():
        raise FileNotFoundError(
            f"Database not found at {path}. Build it with "
            f"`python -m app.loader <data_dir> {path}`.")
    # mode=ro: open existing file read-only (fails rather than creating).
    uri = f"file:{Path(path).as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.create_function("fold", 1, fold_text, deterministic=True)
    # Read-path tuning: mmap the whole DB so page reads come straight from the
    # OS page cache — one shared copy across every thread and worker process —
    # and keep a modest per-connection cache on top. Both are harmless no-ops
    # on SQLite builds without mmap support.
    try:
        # mmap ceiling is env-configurable (PARLAMONITOR_SQLITE_MMAP_SIZE); the
        # default 1 GiB is below the current DB size, so raising it above the
        # file size maps the whole DB instead of read()ing its tail.
        conn.execute(f"PRAGMA mmap_size={int(settings.sqlite_mmap_size)}")
        conn.execute("PRAGMA cache_size=-8192")      # ~8 MiB per connection
    except sqlite3.Error:  # pragma: no cover
        pass
    return conn


# Warm connections are kept in a checkout pool rather than thread-locals:
# FastAPI runs a sync dependency and the endpoint body as separate threadpool
# jobs, so they routinely land on *different* threads. With thread-local
# caching, two in-flight requests could share one connection concurrently, and
# a DB swap would let one thread close() a connection another request was
# still querying — a use-after-free that can segfault the process. Checking a
# connection out per request makes each one single-user for the request's
# lifetime; superseded connections are closed only by their sole holder.
_pool_lock = threading.Lock()
_pool_ident: tuple | None = None
_pool: list[sqlite3.Connection] = []


def _db_ident() -> tuple:
    """Identity of the current DB file: the loader's atomic ``os.replace``
    gives a new inode, and an in-place ``loader --update`` a new mtime, so
    either kind of swap changes the ident and retires pooled connections. The
    stat() is a few microseconds — negligible next to reopening per request."""
    path = settings.db_path
    try:
        st = os.stat(path)
    except OSError:
        raise FileNotFoundError(
            f"Database not found at {path}. Build it with "
            f"`python -m app.loader <data_dir> {path}`.")
    return (path, st.st_dev, st.st_ino, st.st_mtime_ns)


def current_ident() -> tuple:
    """Public view of the current DB file's identity (see ``_db_ident``). Folded
    into the query cache's keys so the loader's atomic swap invalidates it
    automatically — a superseded DB's cached entries are never looked up again."""
    return _db_ident()


def get_db():
    """FastAPI dependency yielding a pooled read-only connection, checked out
    for the duration of the request (DB-4 zero-downtime swap preserved)."""
    global _pool_ident
    ident = _db_ident()
    conn = None
    with _pool_lock:
        if _pool_ident != ident:
            # DB file swapped: retire idle connections now; checked-out ones
            # are closed by their own request on return (see finally below).
            for stale in _pool:
                try:
                    stale.close()
                except sqlite3.Error:  # pragma: no cover
                    pass
            _pool.clear()
            _pool_ident = ident
        elif _pool:
            conn = _pool.pop()
    if conn is None:
        conn = open_connection(ident[0])
    try:
        yield conn
    finally:
        with _pool_lock:
            if _pool_ident == ident:
                _pool.append(conn)
                conn = None
        if conn is not None:  # superseded while we held it — safe: sole user
            try:
                conn.close()
            except sqlite3.Error:  # pragma: no cover
                pass


def release_stale_connections() -> int:
    """Close the idle pooled connections to a DB file the loader has since
    swapped out, and return how many were closed.

    ``get_db`` does this too, but only when the worker serves its next request.
    A worker that serves none after a swap keeps the old file open. That
    happens with several workers and little origin traffic, and Caddy's health
    probe does not help because it opens its own connection. While a file is
    open its blocks are not freed, so each such worker holds a whole DB's worth
    of disk that ``du`` does not show, and the next update's snapshot can fail
    with "database or disk is full". The janitor thread below calls this
    periodically so a swapped-out file is let go within a minute.
    """
    global _pool_ident
    try:
        ident = _db_ident()
    except FileNotFoundError:
        return 0
    with _pool_lock:
        if _pool_ident is None or _pool_ident == ident:
            return 0
        stale = list(_pool)
        _pool.clear()
        # Connections checked out right now see the new ident on return and
        # are closed by their holder, exactly as after a swap seen by get_db.
        _pool_ident = ident
    for conn in stale:
        try:
            conn.close()
        except sqlite3.Error:  # pragma: no cover
            pass
    return len(stale)


_janitor_stop = threading.Event()
_janitor: threading.Thread | None = None


def start_janitor(interval: float = 60.0) -> None:
    """Start this worker's thread that runs ``release_stale_connections`` every
    ``interval`` seconds. Idempotent; the thread is a daemon, so it never holds
    up shutdown."""
    global _janitor
    if _janitor is not None and _janitor.is_alive():
        return
    _janitor_stop.clear()

    def run() -> None:
        while not _janitor_stop.wait(interval):
            try:
                release_stale_connections()
            except Exception:  # pragma: no cover — never kill the thread
                logging.getLogger("parlamonitor.db").exception(
                    "releasing stale DB connections failed")

    _janitor = threading.Thread(target=run, name="db-stale-connection-janitor",
                                daemon=True)
    _janitor.start()


def stop_janitor() -> None:
    _janitor_stop.set()


# ---------------------------------------------------------------------------
# Per-request query budget (NFR-1 availability)
# ---------------------------------------------------------------------------

class QueryBudgetExceeded(Exception):
    """A query was aborted because it outran its wall-clock budget."""


# How often the budget is checked, in SQLite VM instructions. Small enough that a
# runaway query is stopped promptly — an over-budget FTS scan is cut off within a
# second or so of its deadline, the granularity being one xNext call — and large
# enough that the Python callback costs nothing measurable next to the work
# between calls (a ranked search measured the same with it and without).
_BUDGET_STEP = 20_000


@contextmanager
def query_budget(conn: sqlite3.Connection, seconds: float):
    """Abort any query running on ``conn`` inside this block once ``seconds`` of
    wall clock have passed, raising ``QueryBudgetExceeded``.

    The read path is one shared, stateless resource: a single request that scans
    a large share of the 9M-sentence corpus (a one- or two-character prefix term
    expands to millions of matches) holds a worker thread for as long as it takes,
    and enough of them together are an availability problem rather than a slow
    page. This puts a ceiling on what one request can cost, so the origin sheds
    the pathological query instead of the traffic behind it.

    A no-op when ``seconds <= 0`` (the budget is off). The handler is always
    removed on the way out, so a pooled connection never carries a stale deadline
    into the next request."""
    if seconds <= 0:
        yield
        return
    deadline = monotonic() + seconds
    tripped = False

    def _tick() -> int:
        nonlocal tripped
        if monotonic() > deadline:
            tripped = True
            return 1
        return 0

    conn.set_progress_handler(_tick, _BUDGET_STEP)
    try:
        yield
    except sqlite3.OperationalError as exc:
        # Whether *we* aborted the statement is recorded by the handler itself
        # rather than read out of the message. SQLite's wording depends on where
        # the abort lands — a plain statement reports "interrupted", but one
        # caught while FTS5 is opening its virtual table surfaces as "vtable
        # constructor failed" — and a message-sniffing check would turn that into
        # a 500. Once the handler returns 1 the statement stops immediately, so
        # `tripped` cannot be set by anything but the budget.
        if tripped:
            raise QueryBudgetExceeded(
                f"query exceeded its {seconds:g}s budget") from exc
        raise
    finally:
        conn.set_progress_handler(None, 0)
