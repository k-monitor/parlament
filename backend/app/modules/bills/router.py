"""Bills module API (§7 / EXT-1) — /api/v1/bills.

A self-contained slice over the `bill` / `bill_sponsor` tables. Sponsorship is
expressed through the shared `person`/`faction` core entities (EXT-2): a sponsor
who is a known MP links to their profile, while government/committee submitters
keep their display label. The list is filterable and paginated; every bill links
back to its parlament.hu source text (LEGAL-1).
"""

from __future__ import annotations

import json
import re
import sqlite3
import zlib
from datetime import date
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from ... import lawtext, parlacap
from ... import portfolios as portfolio_map
from ...analytics import search_analytics
from ...db import (get_db, like_contains, local_instant, period_and,
                   period_in_scope, period_key, period_list, period_sql)
from ...media import per_speech_clip
from ...parlament_links import bill_page_url
from ...query_cache import cached_aggregate
from ...textdiff import word_diff
from ...vote_stats import (NO_ATTENDANCE, NO_CROSSVOTING, attendance_for,
                           crossvoting_for, governing_splits)

router = APIRouter(prefix="/bills", tags=["bills"])

# A question-type iromány (kérdés / interpelláció / azonnali kérdés) is answered
# orally in plenary by the responsible minister or state secretary; that answer
# is a recorded plenary speech. These event names mark that oral answer (written
# answers — "kérdés írásban megválaszolva" — carry no speech and are excluded),
# so the bill page can embed the answer video (VIE-9).
_ANSWER_EVENTS = ("kérdés megválaszolva", "interpelláció szóban megválaszolva")

# The written counterpart: a question answered on paper instead of from the
# floor. It carries no speech (hence its exclusion above) but it *is* an answer,
# so it counts wherever the question asked is "was this answered at all" — the
# Kérdések list's answer filter (BILL-13) and the Sankey's answerer column
# (BILL-11), which both read the two kinds together.
_WRITTEN_ANSWER_EVENT = "kérdés írásban megválaszolva"
_ALL_ANSWER_EVENTS = _ANSWER_EVENTS + (_WRITTEN_ANSWER_EVENT,)

# The asking MP's verdict on that oral answer, recorded as its own bill event.
# In practice only interpellációk carry it (the House then votes on an answer the
# MP rejected), and a question gets at most one of the two — so they make a clean
# two-way filter on the documents list: did the MP who asked accept the reply?
_VERDICT_EVENTS = {"accepted": "képviselő elfogadta a választ",
                   "rejected": "képviselő elutasította a választ"}

# Debate brackets: a plenary debate is opened and closed by a pair of bill
# events, each tied (via the shared speech UUID, EXT-2) to the plenary speech
# that announced it. The speeches *between* those two anchors are the debate
# itself, surfaced as a panel on the bill page. Only the two debate kinds whose
# events actually resolve to plenary speeches are bracketed here (általános /
# összevont vita); committee-phase "részletes vita" events carry no speech link.
_DEBATE_STARTS = {
    "általános vita megkezdve": {"end": "általános vita lezárva", "label": "általános vita"},
    "összevont vita megkezdve": {"end": "összevont vita lezárva", "label": "összevont vita"},
}


# ---------------------------------------------------------------------------
# CAP policy topics for irományok (TOPIC-8)
# ---------------------------------------------------------------------------

def _has_bill_topics(db: sqlite3.Connection) -> bool:
    """Whether the (regenerable) DB carries the iromány topic table — false on one
    built before this feature, or whose build had neither a document mirror nor a
    shipped cache to replay."""
    return parlacap.has_topics(db, "bill")


def _topics_for(db: sqlite3.Connection, bill_ids: list[str]) -> dict[str, dict]:
    """Document-level topics for a batch of irományok, ``{bill_id: topic}``.

    Aggregated **on read**, through the very same :func:`parlacap.topics_for` the
    speech list uses, for the very same reason: the confidence threshold that
    decides which blocks count is an operator setting that must be retunable with
    a restart rather than a reclassification (TOPIC-6). The payload shape is
    identical too, so one badge component renders both.

    An iromány with no confident block is simply absent from the result and ends
    up with ``topic: null`` — which is the honest answer for the ~10 % of cycle-43
    documents whose text is too short, too procedural or too scanned to place.
    """
    return parlacap.topics_for(db, bill_ids, "bill")


def _any_of(where: list, params: dict, column: str, values: list[str], prefix: str) -> None:
    """Restrict ``column`` to any of ``values``, in-place on a WHERE/params pair.

    Blank entries are dropped and an empty list adds no condition at all, so a
    multi-value filter left unset (``?type=`` or simply omitted) means "all"
    rather than "nothing" — the same "empty selection is the whole set" rule the
    cycle scope follows."""
    vals = [v for v in values if v]
    if not vals:
        return
    keys = [f"{prefix}{i}" for i in range(len(vals))]
    where.append(f"{column} IN (" + ",".join(":" + k for k in keys) + ")")
    params.update(dict(zip(keys, vals)))


def _main_type_where(where: list, params: dict, prefix: str, *,
                     main_type: Optional[str] = None,
                     main_type_not: Optional[str] = None,
                     main_type_in: Optional[str] = None,
                     main_type_not_in: Optional[str] = None) -> None:
    """The fotipus scope, applied in-place to a WHERE/params pair.

    This is what tells the three iromány browse pages apart over the one list
    endpoint: ``main_type=T`` for törvényjavaslatok (BILL-1), ``main_type_in=A,I,K``
    for kérdések (BILL-13), and no scope at all for the all-irományok page
    (BILL-9). The include/exclude forms combine, so a page can ask for "every
    type except these".

    ``prefix`` namespaces the bind names, so the same predicate can be built
    twice within one statement — the facet query builds it for the list itself
    and again inside the topic sub-select.
    """
    if main_type:
        where.append(f"b.main_type = :{prefix}mt")
        params[f"{prefix}mt"] = main_type
    if main_type_not:
        where.append(f"(b.main_type IS NULL OR b.main_type != :{prefix}mtn)")
        params[f"{prefix}mtn"] = main_type_not
    if main_type_in:
        _any_of(where, params, "b.main_type",
                [c.strip() for c in main_type_in.split(",")], f"{prefix}mti")
    if main_type_not_in:
        codes = [c.strip() for c in main_type_not_in.split(",") if c.strip()]
        if codes:
            keys = [f"{prefix}mtni{i}" for i in range(len(codes))]
            where.append("(b.main_type IS NULL OR b.main_type NOT IN ("
                         + ",".join(":" + k for k in keys) + "))")
            params.update(dict(zip(keys, codes)))


def _has_portfolios(db: sqlite3.Connection) -> bool:
    """Whether the loader has derived the §6C portfolio tables into this DB."""
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                           "AND name='portfolio_bill'").fetchone())


def _has_updated_date(db: sqlite3.Connection) -> bool:
    """Whether irományok carry their last update (BILL-17) — false on a DB from
    before the column, until the loader's next pass adds it."""
    return any(r["name"] == "updated_date"
               for r in db.execute("PRAGMA table_info(bill)"))


def _has_committees(db: sqlite3.Connection) -> bool:
    """Whether the §6F committee tables are in this DB (they are ingested only for
    the cycles the registry covers, and are absent from a DB built before them)."""
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                           "AND name='committee_document'").fetchone())


def _committee_sponsors(db: sqlite3.Connection,
                        bill_ids: list[str]) -> dict[tuple[str, str], dict]:
    """The committee behind a committee-tabled iromány, keyed by ``(bill_id, label)``.

    A sponsor that is a committee carries no `person_id` — the label is all the
    iromány itself says (BIZ-28). Rather than re-resolve that free text against the
    committee registry, this reads the link the committees module already holds:
    `committee_document` records the irományok a committee **tabled** ('own' /
    'motion'), so a name that matches there is a committee whose page exists and
    that lists this iromány back. Names that only look like one — Házbizottság, the
    NVB, the MNB's supervisory board — are absent from it and stay plain text.
    """
    if not bill_ids:
        return {}
    marks = ",".join("?" * len(bill_ids))
    rows = db.execute(
        f"""SELECT cd.bill_id, c.name, MIN(c.id) AS id
              FROM committee_document cd
              JOIN committee c ON c.id = cd.committee_id
             WHERE cd.role IN ('own', 'motion') AND cd.bill_id IN ({marks})
             GROUP BY cd.bill_id, c.name""", bill_ids).fetchall()
    return {(r["bill_id"], r["name"]): {"id": r["id"], "name": r["name"]}
            for r in rows}


def _source_url(b: sqlite3.Row) -> Optional[str]:
    """The bill's adatlap on parlament.hu, built per request from its id so a
    fixed link reaches every loaded bill at once; the stored URL (PDF, legacy
    archive page or portal search) only where upstream has no adatlap for it."""
    return bill_page_url(b["id"]) or b["source_url"]


def _texts(b: sqlite3.Row) -> list[dict]:
    """The files of a text published in parts (a budget bill and its volumes),
    the bill itself first; empty for the usual single file. A DB the loader has
    not touched since the column was added has no such column."""
    raw = b["texts_json"] if "texts_json" in b.keys() else None
    try:
        return json.loads(raw) if raw else []
    except ValueError:
        return []


def _stages(stages_json: Optional[str]) -> list[dict]:
    """Parse the stored legislative-stage diagram and flag the current stage
    (the furthest reached) so the UI can split the timeline into past/future."""
    try:
        stages = json.loads(stages_json) if stages_json else []
    except (ValueError, TypeError):
        return []
    last_done = -1
    for i, s in enumerate(stages):
        if s.get("done"):
            last_done = i
    for i, s in enumerate(stages):
        s["current"] = (i == last_done)
    return stages


def _sponsors_for(db: sqlite3.Connection, bill_ids: list[str]) -> dict[str, list]:
    """Sponsor rows grouped by bill id (one query for a page of bills).

    Each row carries whichever way in it has: an MP's ``person_id`` (EXT-2), the
    ``portfolio`` the label names for the government's own irományok (§6C), and the
    ``committee`` that tabled it where a committee is the submitter (BIZ-28).
    """
    if not bill_ids:
        return {}
    placeholders = ",".join("?" * len(bill_ids))
    # §6C: a sponsor with no person behind it is the government submitting *through
    # a tárca* — "kormány (pénzügyminiszter)" names the ministry, not a submitter
    # the reader can click. `portfolio_bill` already holds that reading as a
    # `submitted` link (MIN-2), so joining it — rather than re-resolving the free-
    # text label here — keeps this link and the tárca's own iromány panel answering
    # to the same rows: what it points at is a page that exists and that lists this
    # iromány (MIN-7). Dropped entirely on a DB built before the module, which then
    # simply names the sponsor without linking it (EXT-6).
    if _has_portfolios(db):
        pf_select = ", pf.slug AS portfolio_slug, pf.name AS portfolio_name"
        pf_join = """
            LEFT JOIN portfolio_bill pb ON pb.bill_id = bs.bill_id
                 AND pb.role = 'submitted' AND pb.label = bs.label
            LEFT JOIN portfolio pf ON pf.slug = pb.portfolio_slug"""
    else:
        pf_select = ", NULL AS portfolio_slug, NULL AS portfolio_name"
        pf_join = ""
    rows = db.execute(
        f"""SELECT bs.bill_id, bs.person_id, bs.label, bs.ord,
                   p.label AS person_label,
                   f.id AS faction_id, f.label AS faction_label, f.color AS faction_color
                   {pf_select}
            FROM bill_sponsor bs
            LEFT JOIN person p ON p.person_id = bs.person_id
            LEFT JOIN faction f ON f.id = bs.faction_id{pf_join}
            WHERE bs.bill_id IN ({placeholders})
            ORDER BY bs.bill_id, bs.ord""", bill_ids).fetchall()
    committees = _committee_sponsors(db, bill_ids) if _has_committees(db) else {}
    out: dict[str, list] = {}
    for r in rows:
        out.setdefault(r["bill_id"], []).append({
            "person_id": r["person_id"],
            "label": r["label"],
            "name": r["person_label"] or r["label"],
            "faction": {"id": r["faction_id"], "label": r["faction_label"],
                        "color": r["faction_color"]} if r["faction_label"] else None,
            "portfolio": {"slug": r["portfolio_slug"], "name": r["portfolio_name"]}
                         if r["portfolio_slug"] else None,
            # Only where no person is behind the label: an MP who happens to share a
            # name with a body is a person first.
            "committee": committees.get((r["bill_id"], r["label"]))
                         if not r["person_id"] else None,
        })
    return out


def _responders_for(db: sqlite3.Connection, bill_ids: list[str]) -> dict[str, dict]:
    """Who *answered* each question-type iromány, grouped by bill id (one query
    for a page). The responder is the speaker of the oral answer speech, resolved
    from the answer event through the shared speech UUID (EXT-2) — the same
    person the bill page's answer video shows. A question answered only in
    writing names a responding portfolio upstream but no person, so it gets no
    entry; neither does a non-question iromány."""
    if not bill_ids:
        return {}
    ph = ",".join("?" * len(bill_ids))
    aph = ",".join("?" * len(_ANSWER_EVENTS))
    rows = db.execute(
        f"""SELECT e.bill_id, s.person_id, s.speaker_label, s.speaker_office,
                   p.label AS person_label,
                   f.label AS faction_label, f.color AS faction_color
            FROM bill_event e
            JOIN speech s ON s.speech_uuid = e.speech_id
            LEFT JOIN person p ON p.person_id = s.person_id
            LEFT JOIN faction f ON f.id = s.faction_id
            WHERE e.bill_id IN ({ph}) AND e.name IN ({aph})
            ORDER BY e.bill_id, e.ord, s.speech_index""",
        (*bill_ids, *_ANSWER_EVENTS)).fetchall()
    out: dict[str, dict] = {}
    for r in rows:
        name = r["person_label"] or r["speaker_label"]
        if not name or r["bill_id"] in out:   # first answer event per bill wins
            continue
        out[r["bill_id"]] = {
            "person_id": r["person_id"],
            "name": name,
            "office": r["speaker_office"],
            "faction": {"label": r["faction_label"], "color": r["faction_color"]}
                       if r["faction_label"] else None,
        }
    return out


def _topic_filter(db: sqlite3.Connection, where: list, params: dict,
                  topics: list[str] | None, period: Optional[List[int]]) -> bool:
    """Restrict the list to irományok whose **dominant** topic is one of ``topics``.

    Not "has a block labelled X": that would return a document whose chip says
    something else, which is the one thing a filter next to a visible label must
    never do. The dominant topic is resolved by the same rule
    (:data:`parlacap.DOMINANT_TOPIC_SQL`) that produces the chip, at the same
    read-time threshold — so filtering by Egészségügy returns exactly the rows
    showing the Egészségügy chip, and retuning the threshold moves both together.

    The subquery is scoped by cycle wherever the request is (which, with the
    global cycle selector, is nearly always), so it walks an index rather than
    every block in the corpus. Returns False when the filter cannot be honoured —
    a DB with no topic table — so the caller can answer "no matches" rather than
    silently ignoring the filter and returning everything.
    """
    wanted = [t for t in (topics or []) if t]
    if not wanted:
        return True
    if not _has_bill_topics(db):
        return False
    scope = ""
    per_sql = period_sql(period, "period_number")
    if per_sql:
        scope = f"AND {per_sql}"
    keys = [f"topic{i}" for i in range(len(wanted))]
    where.append(
        "b.id IN (SELECT bill_id FROM ("
        + parlacap.dominant_topic_sql(scope)
        + ") WHERE label IN (" + ",".join(":" + k for k in keys) + "))")
    params.update(parlacap.topic_params())
    params.update(dict(zip(keys, wanted)))
    return True


@router.get("")
def list_bills(
    q: Optional[str] = None,
    period: Optional[List[int]] = Query(
        None, description="Electoral period number(s); repeat to scope to several cycles"),
    main_type: Optional[str] = None,
    main_type_not: Optional[str] = None,     # exclude a fotipus, e.g. T (bills)
    main_type_in: Optional[str] = None,      # include any of these fotipusok (CSV)
    main_type_not_in: Optional[str] = None,  # exclude any of these fotipusok (CSV)
    type: Optional[List[str]] = Query(
        None, description="Iromány type (category); repeat to match any of several"),
    status: Optional[List[str]] = Query(
        None, description="Status; repeat to match any of several"),
    topic: Optional[List[str]] = Query(
        None, description="CAP major topic name (the model's English label, e.g. "
                          "`Health`); repeat to match any of several. Matches an "
                          "iromány's *dominant* topic — the one its chip shows"),
    sponsor: Optional[str] = None,           # person_id — bills by this MP
    portfolio: Optional[str] = None,         # portfolio slug (§6C) — see below
    portfolio_role: str = Query(
        "any", pattern="^(any|answered|submitted)$",
        description="With `portfolio`: irományok the tárca answered, ones the "
                    "government submitted through it, or either"),
    portfolio_period: Optional[List[int]] = Query(
        None, description="With `portfolio`: scope by the cycle the tárca *acted* "
                          "in (answered / submitted), rather than the cycle the "
                          "iromány itself is filed under — see §6C"),
    answer_verdict: Optional[str] = Query(
        None, pattern="^(accepted|rejected)$",
        description="Question-type irományok where the asking MP accepted / "
                    "rejected the answer given to them"),
    answer_state: Optional[str] = Query(
        None, pattern="^(answered|unanswered|oral|written)$",
        description="Question-type irományok by whether and how they were "
                    "answered: at all, not at all, from the floor, or in writing"),
    date_from: Optional[str] = Query(
        None, description="Submitted on or after this local date (YYYY-MM-DD)"),
    date_to: Optional[str] = Query(
        None, description="Submitted on or before this local date (YYYY-MM-DD)"),
    sort: str = Query(
        "number", pattern="^(number|date|date_asc|updated)$",
        description="`number` (newest first), `date` / `date_asc` by submission, "
                    "or `updated` — most recently updated first"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: sqlite3.Connection = Depends(get_db),
):
    """Browsable, filterable bill list. Filters combine."""
    where = ["1=1"]
    params: dict = {}
    # The submission date range — the site search's date filter applied to its
    # documents scope (SEA-14). `submitted_date` is the UTC instant of a Budapest
    # midnight ("2026-05-09" arrives as "2026-05-08T22:00:00Z"), so the bounds are
    # compared as instants: a date prefix would file every iromány a day early.
    try:
        if date_from:
            where.append("b.submitted_date >= :df")
            params["df"] = local_instant(date_from)
        if date_to:
            where.append("b.submitted_date <= :dt")
            params["dt"] = local_instant(date_to, end_of_day=True)
    except ValueError:
        raise HTTPException(422, "Invalid date")
    if q:
        # Readers look an iromány up by its number ("T/438") as often as by
        # title, so the free-text filter matches both (BILL-1) — as the votes
        # list already does for its bill numbers.
        where.append("(fold(b.title) LIKE fold(:q) ESCAPE '\\' "
                     "OR fold(b.bill_number) LIKE fold(:q) ESCAPE '\\')")
        params["q"] = like_contains(q.strip())
    per_sql = period_sql(period, "b.period_number")
    if per_sql:
        where.append(per_sql)
    # A topic filter this DB cannot honour (no topic table) must return nothing,
    # not everything: silently dropping a filter is worse than an empty page.
    if not _topic_filter(db, where, params, topic, period):
        where.append("0=1")
    _main_type_where(where, params, "", main_type=main_type,
                     main_type_not=main_type_not, main_type_in=main_type_in,
                     main_type_not_in=main_type_not_in)
    # Type and status are multi-value: the documents list lets a reader tick
    # several categories at once (kérdés *and* interpelláció), and each arrives
    # as a repeated query param. A single value still works unchanged.
    if type:
        _any_of(where, params, "b.type", type, "ty")
    if status:
        _any_of(where, params, "b.status", status, "st")
    if sponsor:
        where.append("EXISTS (SELECT 1 FROM bill_sponsor bs WHERE bs.bill_id=b.id "
                     "AND bs.person_id=:sp)"); params["sp"] = sponsor
    if portfolio:
        # The tárca filter (MIN-7). Resolved through the loader's derived link
        # table rather than by matching the free-text office labels here, so the
        # list and the portfolio pages can never disagree about what belongs to a
        # ministry. On a DB built before §6C the table is absent — the filter then
        # matches nothing rather than erroring, exactly as a disabled module's
        # metric is hidden rather than faked (EXT-6).
        if _has_portfolios(db):
            role_sql = "" if portfolio_role == "any" else " AND role = :pfrole"
            # `portfolio_period` scopes by the cycle the tárca *acted* in, which is
            # not always the cycle the iromány is filed under: parlament.hu
            # re-lists an iromány still in progress under the new cycle, so a bill
            # submitted in 2024 comes back as a cycle-43 row. The tárca pages count
            # by the link's own cycle, and this is how their document lists stay
            # the same set as their counts (cf. VOTE-6).
            per_sql = period_sql(portfolio_period, "period_number")
            where.append("b.id IN (SELECT bill_id FROM portfolio_bill "
                         f"WHERE portfolio_slug = :pfslug{role_sql}"
                         + (f" AND {per_sql}" if per_sql else "") + ")")
            params["pfslug"] = portfolio
            if portfolio_role != "any":
                params["pfrole"] = portfolio_role
        else:
            where.append("1=0")
    if answer_verdict:
        # `IN (subquery)` rather than a correlated EXISTS: the verdict events are
        # a thin slice of bill_event with no index on `name`, so one scan of the
        # small table beats an index probe per candidate bill (~5× here).
        where.append("b.id IN (SELECT bill_id FROM bill_event WHERE name = :av)")
        params["av"] = _VERDICT_EVENTS[answer_verdict]
    if answer_state:
        # Whether a question was answered is the presence of an answer event, so
        # "unanswered" is the absence of one — the same sub-select negated, which
        # is sound here because `bill_event.bill_id` is NOT NULL (a NULL in a
        # `NOT IN` list would silently match nothing). Same sub-select shape as
        # the verdict above, and for the same reason.
        names = {"oral": _ANSWER_EVENTS,
                 "written": (_WRITTEN_ANSWER_EVENT,)}.get(
                     answer_state, _ALL_ANSWER_EVENTS)
        keys = [f"as{i}" for i in range(len(names))]
        where.append(
            f"b.id {'NOT IN' if answer_state == 'unanswered' else 'IN'} "
            "(SELECT bill_id FROM bill_event WHERE name IN ("
            + ",".join(":" + k for k in keys) + "))")
        params.update(dict(zip(keys, names)))
    where_sql = " AND ".join(where)

    # number_sort restarts every cycle, so rank by period first — otherwise an
    # unscoped list pages through the previous cycle's high numbers before any
    # current-cycle bill appears.
    by_number = "b.period_number DESC, b.number_sort DESC"
    # A DB without the column yet falls back to the submission date, which is the
    # update date of everything nothing has happened to since.
    has_updated = _has_updated_date(db)
    updated_col = "b.updated_date" if has_updated else "b.submitted_date"
    order = {"number": by_number,
             "date": "b.submitted_date DESC",
             # SQLite sorts NULL first ascending; an undated iromány is not the oldest.
             "date_asc": "b.submitted_date IS NULL, b.submitted_date ASC",
             # Whole batches share an instant (a cycle's closing, one vote on many
             # bills), so the number settles ties and keeps the pages stable.
             "updated": f"{updated_col} DESC, {by_number}"}[sort]
    if q:
        # A reader who typed a whole iromány number wants *that* iromány first,
        # not the longer numbers it is a prefix of ("T/438" before "T/4388").
        order = "(fold(b.bill_number) = fold(:q_exact)) DESC, " + order
        params["q_exact"] = q.strip()

    total = db.execute(f"SELECT COUNT(*) AS c FROM bill b WHERE {where_sql}",
                       params).fetchone()["c"]

    # Privacy-respecting analytics (PRIV-2): count the typed keyword and the
    # filters it was combined with. A no-keyword browse of the list records
    # nothing. The bills page and the "egyéb irományok" page are this one
    # endpoint under different main_type filters — those filters are part of the
    # key, so the two stay distinguishable in the aggregates.
    search_analytics.record(
        source="bills", query=q, period=period_list(period), sort=sort,
        date_from=date_from, date_to=date_to, main_type=main_type, main_type_not=main_type_not,
        main_type_in=main_type_in, main_type_not_in=main_type_not_in,
        type=type, status=status, topic=topic, sponsor=sponsor,
        portfolio=portfolio, portfolio_role=portfolio_role,
        portfolio_period=portfolio_period,
        answer_verdict=answer_verdict, answer_state=answer_state,
        results=total, offset=offset)

    rows = db.execute(
        f"""SELECT b.id, b.bill_number, b.title, b.type, b.main_type, b.status,
                   b.submitted_date, b.text_url, b.source_url, b.period_number,
                   {'b.updated_date' if has_updated else 'NULL'} AS updated_date
            FROM bill b WHERE {where_sql}
            ORDER BY {order} LIMIT :limit OFFSET :offset""",
        {**params, "limit": limit, "offset": offset}).fetchall()
    sponsors = _sponsors_for(db, [r["id"] for r in rows])
    responders = _responders_for(db, [r["id"] for r in rows])
    topics = _topics_for(db, [r["id"] for r in rows])
    return {
        "total": total, "limit": limit, "offset": offset,
        "bills": [
            {
                "id": r["id"], "bill_number": r["bill_number"], "title": r["title"],
                "type": r["type"], "main_type": r["main_type"], "status": r["status"],
                "submitted_date": r["submitted_date"],
                "updated_date": r["updated_date"], "text_url": r["text_url"],
                "source_url": _source_url(r), "period_number": r["period_number"],
                "sponsors": sponsors.get(r["id"], []),
                "responder": responders.get(r["id"]),
                "topic": topics.get(r["id"]),
            } for r in rows
        ],
    }


def _topic_facet(db: sqlite3.Connection, period: Optional[List[int]],
                 sponsor: Optional[str], **main_type_scope) -> list[dict]:
    """The CAP topics actually present in this slice, with how many irományok
    carry each — ``[{"label", "code", "count"}]``, commonest first.

    Counted over *dominant* topics, so the numbers are the sizes of the filter's
    own result sets rather than a block tally that would not add up to anything
    the reader can see. Offering only the topics that occur keeps the picker from
    listing 21 options where a cycle used nine, and the count tells a reader
    which of them is worth opening (a facet with 1 hit rarely is).

    It rebuilds the sibling filters here instead of reusing the caller's WHERE:
    that one binds positionally and the topic SQL binds by name, and SQLite
    refuses to mix the two styles in one statement.

    Empty on a DB with no topic table, which is what makes the control disappear
    rather than render a dead dropdown."""
    if not _has_bill_topics(db):
        return []
    scope = ""
    inner_period = period_sql(period, "period_number")
    if inner_period:
        scope = f"AND {inner_period}"

    where = ["1=1"]
    params: dict = dict(parlacap.topic_params())
    outer_period = period_sql(period, "b.period_number")
    if outer_period:
        where.append(outer_period)
    _main_type_where(where, params, "f_", **main_type_scope)
    if sponsor:
        where.append("EXISTS (SELECT 1 FROM bill_sponsor bs "
                     "WHERE bs.bill_id = b.id AND bs.person_id = :f_sp)")
        params["f_sp"] = sponsor

    rows = db.execute(
        "SELECT t.label AS label, COUNT(*) AS c FROM ("
        + parlacap.dominant_topic_sql(scope)
        + ") t JOIN bill b ON b.id = t.bill_id WHERE " + " AND ".join(where)
        + " GROUP BY t.label ORDER BY c DESC, t.label", params).fetchall()
    return [{"label": r["label"], "code": parlacap.CAP_CODES.get(r["label"]),
             "count": r["c"]} for r in rows]


@router.get("/topics")
def bill_topic_mix(period: Optional[List[int]] = Query(
                       None, description="Electoral period number(s)"),
                   db: sqlite3.Connection = Depends(get_db)):
    """The topic mix of what is *submitted* to the House — the Témák page's
    document half (TOPIC-9), the counterpart of ``/proceedings/topics``.

    The same shape, out of the same folding function (``parlacap.topic_mix``), so
    the page can put the two agendas side by side: what the House talks about and
    what is put in front of it are not the same list, and the gap between them is
    the reason this page shows both.

    ``coverage`` is worth more here than on the speech side, because the pass
    covers a *subset by construction*: only an iromány whose document was mirrored
    and could be read as text has anything to classify (TOPIC-8), so a reader is
    told how many irományok that was before reading a share of them.
    """
    if not _has_bill_topics(db):
        raise HTTPException(
            status_code=503,
            detail="No iromány topic classification in this database (TOPIC-8).")

    def compute():
        params = parlacap.topic_params()
        per = period_sql(period, "t.period_number")
        # Cut by the year the iromány was *submitted*, not by the cycle: a cycle
        # is four years of agenda and the point of the trend is what moved inside
        # it. `bill_topic` carries the cycle but not the date, hence the join.
        rows = db.execute(
            f"""SELECT substr(b.submitted_date, 1, 4) AS y, t.label AS label,
                       t.score >= :topic_threshold AS conf,
                       SUM(t.words) AS words, COUNT(*) AS blocks
                FROM bill_topic t
                JOIN bill b ON b.id = t.bill_id
                {('WHERE ' + per) if per else ''}
                GROUP BY y, label, conf""", params).fetchall()

        scope = ""
        inner_period = period_sql(period, "period_number")
        if inner_period:
            scope = f"AND {inner_period}"
        dominant = dict(db.execute(
            "SELECT label, COUNT(*) FROM ("
            + parlacap.dominant_topic_sql(scope) + ") GROUP BY label",
            params).fetchall())
        classified = db.execute(
            "SELECT COUNT(DISTINCT bill_id) FROM bill_topic"
            + (f" WHERE {inner_period}" if inner_period else "")).fetchone()[0]

        bill_period = period_sql(period, "period_number")
        where = f" WHERE {bill_period}" if bill_period else ""
        total, with_text = db.execute(
            "SELECT COUNT(*), SUM(text_url IS NOT NULL) FROM bill" + where).fetchone()

        return parlacap.topic_mix(
            [(r["y"], r["label"], r["conf"], r["words"] or 0, r["blocks"])
             for r in rows],
            dominant,
            {"bills": total or 0, "with_text": with_text or 0,
             "classified": classified, "labelled": sum(dominant.values())})

    # The threshold is in the key, not just the payload: it is a read-time policy
    # an operator can retune (TOPIC-6), and a cache that outlived the change would
    # serve a mix the chips no longer agree with. Read through `topic_params` so it
    # is literally the value the queries bind.
    return cached_aggregate(
        "bill_topic_mix",
        (period_key(period), parlacap.topic_params()["topic_threshold"]), compute)


@router.get("/facets")
def bill_facets(period: Optional[List[int]] = Query(
                    None, description="Electoral period number(s)"),
                main_type: Optional[str] = None,
                main_type_not: Optional[str] = None,
                main_type_in: Optional[str] = None,      # CSV, as on the list
                main_type_not_in: Optional[str] = None,  # CSV, as on the list
                sponsor: Optional[str] = None,       # restrict to one MP's irományok
                db: sqlite3.Connection = Depends(get_db)):
    """Distinct statuses and types for filter controls (optionally scoped to a
    period, a fotipus include/exclude — ``main_type=T`` for the bills page,
    ``main_type_in=A,I,K`` for the kérdések page, nothing for the all-irományok
    page — and a sponsor, so a profile can list only the document types that MP
    actually submitted).

    The fotipus params mirror the list endpoint's exactly, so a page asks for the
    facets of the very slice it is showing: offering a type or a status that
    matches nothing in the list below is a dead end dressed as a choice."""
    # Distinct-value scan over the whole bill table; static per deploy and hit by
    # every filter UI, so memoize per filter-combination (invalidated on DB swap).
    scope = {"main_type": main_type, "main_type_not": main_type_not,
             "main_type_in": main_type_in, "main_type_not_in": main_type_not_in}
    key = (period_key(period), main_type, main_type_not, main_type_in,
           main_type_not_in, sponsor)

    def _compute():
        where, params = ["1=1"], {}
        per_sql = period_sql(period, "b.period_number")
        if per_sql:
            where.append(per_sql)
        _main_type_where(where, params, "", **scope)
        if sponsor:
            where.append("EXISTS (SELECT 1 FROM bill_sponsor bs "
                         "WHERE bs.bill_id=b.id AND bs.person_id=:sp)")
            params["sp"] = sponsor
        where_sql = "WHERE " + " AND ".join(where)
        statuses = [r["status"] for r in db.execute(
            f"SELECT DISTINCT b.status FROM bill b {where_sql} "
            f"AND b.status IS NOT NULL ORDER BY b.status", params)]
        types = [{"main_type": r["main_type"], "type": r["type"]} for r in db.execute(
            f"SELECT DISTINCT b.main_type, b.type FROM bill b {where_sql} "
            f"ORDER BY b.main_type, b.type", params)]
        return {"statuses": statuses, "types": types,
                "topics": _topic_facet(db, period, sponsor, **scope)}

    return cached_aggregate("bill_facets", key, _compute)


# Question-type irományok (kérdés / interpelláció / azonnali kérdés) and the
# events that record how each was answered. The Kérdések sub-page (BILL-11) turns
# these into a three-column Sankey — question type → asker faction → answerer —
# where the answerer is the responding portfolio (both oral and written answer
# events carry it in `related_label`), or an "unanswered" node when the question
# drew no answer.
# The three fotipusok that ARE a question, and so the scope of both the Sankey
# and the Kérdések browse page (BILL-13) — which reaches this endpoint as
# `main_type_in=A,I,K`, the same way the bills page reaches it as `main_type=T`.
_QUESTION_TYPES = ("A", "I", "K")
# The oral answer events, under the name this section reads them by (they are
# the same events the answer video is resolved through — see the top of the file).
_ORAL_ANSWER_EVENTS = _ANSWER_EVENTS
# Colours for the question-type column of the Sankey (§6A). Muted tones distinct
# from the faction palette; the type node colours its outgoing (stage-1) ribbons.
_TYPE_COLORS = {
    "I": "#6b7fb0",   # interpelláció
    "K": "#8a9b6e",   # kérdés (answered orally)
    "A": "#c08a55",   # azonnali kérdés
    "W": "#9d84a8",   # írásbeli kérdés (answered in writing)
}


def _refine_type(main_type: Optional[str], type_str: Optional[str]) -> str:
    """The Sankey type-column code for a question. A written question — an
    ``írásbeli kérdés`` (main_type K answered in writing rather than orally) — is
    split out from the plain ``kérdés`` into its own ``W`` category."""
    if main_type == "K" and "írásbeli" in (type_str or "").lower():
        return "W"
    return main_type or ""


def _classify_questions(db: sqlite3.Connection, period: Optional[List[int]], top: int,
                        expand_other: bool = False):
    """Shared engine for the Kérdések Sankey and its drill-down: classify every
    question-type iromány in scope by asker faction, by question type and by
    answerer, applying the same top-``top`` ministry ranking so the diagram and
    the per-flow list agree. With ``expand_other`` the ranking is dropped and
    every named responder keeps its own node ("ungroup the other bucket").

    Returns ``(order_ids, factions, faction_key, type_key, answerer_key)`` where
    ``order_ids`` is the question bill ids newest-first, ``faction_key(bid)`` is
    the asker's faction id (or ``None``), ``type_key(bid)`` is the question's
    ``main_type`` code (A/I/K), and ``answerer_key(bid)`` is a ``(kind, label)``
    tuple (``label`` empty for the non-ministry nodes)."""
    from collections import Counter

    qph = ",".join("?" * len(_QUESTION_TYPES))
    where = [f"b.main_type IN ({qph})"]
    params: list = list(_QUESTION_TYPES)
    per_sql = period_sql(period, "b.period_number")
    if per_sql:
        where.append(per_sql)
    where_sql = " AND ".join(where)

    order_ids: list[str] = []
    bill_type: dict[str, str] = {}   # bill -> refined type code (A/I/K/W)
    for r in db.execute(
        f"SELECT b.id, b.main_type, b.type FROM bill b WHERE {where_sql} "
        f"ORDER BY b.period_number DESC, b.number_sort DESC",  # number_sort is per-cycle
        params):
        order_ids.append(r["id"])
        bill_type[r["id"]] = _refine_type(r["main_type"], r["type"])
    factions = {r["id"]: r for r in
                db.execute("SELECT id, label, color FROM faction")}

    # Asker = the primary (lowest-ord) sponsor's faction, one per question.
    asker_faction: dict[str, Optional[int]] = {}
    for r in db.execute(
        f"""SELECT bs.bill_id, bs.faction_id FROM bill_sponsor bs
            JOIN bill b ON b.id = bs.bill_id
            WHERE {where_sql} ORDER BY bs.bill_id, bs.ord""", params):
        asker_faction.setdefault(r["bill_id"], r["faction_id"])

    # Answer classification from the bill's answer events. A question is answered
    # either orally in plenary or in writing, and BOTH kinds of event name the
    # responding portfolio in `related_label` (the same label strings are reused
    # for oral and written answers), so every answered question resolves to its
    # actual responder — there is no separate "answered in writing" bucket. Oral
    # wins per bill when both events exist (the plenary answer is the substantive
    # one).
    answer_events = _ALL_ANSWER_EVENTS
    aph = ",".join("?" * len(answer_events))
    oral_ministry: dict[str, Optional[str]] = {}     # bill -> responder label (or None)
    written_ministry: dict[str, Optional[str]] = {}  # bill -> responder label (or None)
    slug_of: dict[str, Optional[str]] = {}           # responder label -> tárca slug
    for r in db.execute(
        f"""SELECT e.bill_id, e.name, e.related_label
            FROM bill_event e JOIN bill b ON b.id = e.bill_id
            WHERE {where_sql} AND e.name IN ({aph})""",
        params + list(answer_events)):
        target = oral_ministry if r["name"] in _ORAL_ANSWER_EVENTS else written_ministry
        # The responder is named by *office*, so one ministry arrives under
        # several labels — "Emberi Erőforrások Minisztériumának államtitkára" and
        # "emberi erőforrások minisztere" are the same tárca answering, and left
        # raw they occupy two nodes and split one ministry's flow in half. Collate
        # them through the portfolio table (§6C), which is also what makes a node
        # clickable through to that tárca's page (MIN-7). A label the table does
        # not cover keeps its own node under its own name (MIN-3).
        label = r["related_label"]
        if label:
            tarca = portfolio_map.resolve(label)
            label = tarca.name if tarca else portfolio_map.normalize_label(label)
            slug_of.setdefault(label, tarca.slug if tarca else None)
        # mark the bill as answered, keeping the first non-empty responder label
        # seen for it (None until/unless one appears)
        if not target.get(r["bill_id"]):
            target[r["bill_id"]] = label

    def responder_label(bid: str) -> Optional[str]:
        """The responding portfolio for an answered question: the oral answer's
        label when it was answered in plenary, else the written answer's."""
        return oral_ministry[bid] if bid in oral_ministry else written_ministry.get(bid)

    # Rank responders (oral and written together) so only the busiest keep their
    # own node; the rest pool into "other". `expand_other` keeps every responder.
    ministry_totals: Counter = Counter()
    for bid in oral_ministry.keys() | written_ministry.keys():
        m = responder_label(bid)
        if m:
            ministry_totals[m] += 1
    # Tie-break by name, not by `most_common`'s insertion order: ministries with
    # equal counts are common in a short scope, and insertion order here is the
    # order SQLite happened to return the answer events in. Left to chance, which
    # of two tied ministries keeps its own node and which is pooled into "other"
    # can differ between two identical requests — a diagram that reshuffles on
    # reload, and a drill-down that disagrees with the diagram it was clicked from.
    ranked = sorted(ministry_totals.items(), key=lambda kv: (-kv[1], kv[0]))
    top_ministries = (set(ministry_totals) if expand_other
                      else {m for m, _ in ranked[:top]})

    def faction_key(bid: str) -> Optional[int]:
        fid = asker_faction.get(bid)
        return fid if (fid is not None and fid in factions) else None

    def type_key(bid: str) -> str:
        """The question's refined type code (A/I/K/W) — the first Sankey column;
        W is a written question split out from the plain kérdés (K)."""
        return bill_type.get(bid, "")

    def answerer_key(bid: str) -> tuple[str, str]:
        """(kind, label) for the answerer side; label is '' for special nodes."""
        answered_orally = bid in oral_ministry
        if not answered_orally and bid not in written_ministry:
            return ("unanswered", "")
        m = responder_label(bid)
        if not m:
            # answered, but the responder isn't named upstream: keep the
            # "answered orally" node for plenary answers; pool the (rare)
            # unnamed written answers into "other" — with the pool ungrouped
            # they are all that would be left in it, so name them for what they
            # are ("unnamed") instead of "other ministry".
            if answered_orally:
                return ("oral", "")
            return ("unnamed", "") if expand_other else ("other", "")
        return ("ministry", m) if m in top_ministries else ("other", "")

    return order_ids, factions, faction_key, type_key, answerer_key, slug_of


@router.get("/questions/sankey")
def questions_sankey(
    period: Optional[List[int]] = Query(
        None, description="Electoral period number(s); repeat to scope to several cycles"),
    limit: int = Query(12, ge=1, le=40),   # top-N responding ministries, rest pooled
    include_type: bool = True,             # prepend the question-type column
    expand_other: bool = False,            # ungroup the pool: one node per responder
    db: sqlite3.Connection = Depends(get_db),
):
    """Sankey data for the Kérdések page (BILL-11): every question-type iromány
    flows from its asker's faction to whoever answered it (the responding
    portfolio whether the answer came orally in plenary or in writing, both
    naming the responder in `related_label`, or an "unanswered" node otherwise).
    Faction colours (§4.1) carry through the faction → answerer stage, so the
    right half stays split by party. When ``include_type`` is set (the default) a
    question-type column (interpelláció / kérdés / azonnali kérdés / írásbeli) is
    prepended, giving type → faction → answerer; clearing it collapses the
    diagram to just faction → answerer. Derived at query time from the shared
    bill / bill_event / bill_sponsor data (EXT-2); honours the global cycle
    (§4A). Only the top-``limit`` ministries stay glanceable — the rest are
    pooled into one "other" node; ``expand_other`` ungroups that pool, giving
    every responder its own node (a taller but complete answerer column). Each
    node carries the identity a click needs to drill into ``/questions/list``
    (asker nodes their ``faction_id``, type nodes their ``main_type``, ministry
    nodes their label)."""
    from collections import Counter

    bill_ids, factions, faction_key, type_key, answerer_key, slug_of = _classify_questions(
        db, period, limit, expand_other)
    if not bill_ids:
        return {"period": period_list(period), "total": 0, "nodes": [], "links": []}

    def asker_of(bid):
        fid = faction_key(bid)
        if fid is not None:
            return (f"f{fid}", {"side": "asker", "kind": "faction", "faction_id": fid,
                                "label": factions[fid]["label"],
                                "color": factions[fid]["color"]})
        return ("__nofaction__", {"side": "asker", "kind": "nofaction",
                                  "faction_id": None, "label": None, "color": None})

    # The faction → answerer stage is always present. The question-type stage
    # (type → faction) is prepended only when include_type is set, shifting the
    # faction and answerer columns one to the right.
    fa: Counter = Counter()   # (asker_key, answerer_key) -> count  [faction → answerer]
    tf: Counter = Counter()   # (type_code, asker_key) -> count     [type → faction]
    asker_meta: dict[str, dict] = {}
    for bid in bill_ids:
        akey, meta = asker_of(bid)
        asker_meta[akey] = meta
        fa[(akey, answerer_key(bid))] += 1
        if include_type:
            tf[(type_key(bid), akey)] += 1

    # Column volumes drive node ordering (busiest first) within each column.
    type_vol: Counter = Counter()
    asker_vol: Counter = Counter()
    answerer_vol: Counter = Counter()
    for (ak, ans), n in fa.items():
        asker_vol[ak] += n; answerer_vol[ans] += n
    for (tc, ak), n in tf.items():
        type_vol[tc] += n

    faction_col = 1 if include_type else 0
    answerer_col = faction_col + 1

    nodes: list[dict] = []
    index: dict = {}
    if include_type:
        for tc, _ in type_vol.most_common():
            index[("t", tc)] = len(nodes)
            nodes.append({"column": 0, "side": "type", "kind": "type",
                          "main_type": tc, "label": None,
                          "color": _TYPE_COLORS.get(tc)})
    for ak, _ in asker_vol.most_common():
        index[("a", ak)] = len(nodes)
        nodes.append({"column": faction_col, **asker_meta[ak]})
    for ans, _ in answerer_vol.most_common():
        kind, label = ans
        index[("s", ans)] = len(nodes)
        nodes.append({"column": answerer_col, "side": "answerer", "kind": kind,
                      "label": label or None, "color": None,
                      # A named tárca links through to its own page (§6C / MIN-7);
                      # the pooled and unanswered nodes have nowhere to go.
                      "slug": slug_of.get(label) if kind == "ministry" else None})

    # Type → faction ribbons take the question type's colour; faction → answerer
    # ribbons take the asking faction's colour, so the right half stays split and
    # coloured by party.
    links: list[dict] = []
    if include_type:
        links += [{
            "source": index[("t", tc)], "target": index[("a", ak)], "value": n,
            "color": _TYPE_COLORS.get(tc),
        } for (tc, ak), n in tf.items()]
    links += [{
        "source": index[("a", ak)], "target": index[("s", ans)], "value": n,
        "color": asker_meta[ak]["color"],
    } for (ak, ans), n in fa.items()]

    return {"period": period_list(period), "total": len(bill_ids),
            "nodes": nodes, "links": links}


@router.get("/questions/list")
def questions_list(
    period: Optional[List[int]] = Query(
        None, description="Electoral period number(s); repeat to scope to several cycles"),
    faction: Optional[str] = None,     # asker faction id, or "none" for the no-faction node
    main_type: Optional[str] = None,   # question type code (A/I/K) for the middle column
    answerer: Optional[str] = None,    # ministry | oral | other | unnamed | unanswered
    ministry: Optional[str] = None,    # the ministry label when answerer == "ministry"
    top: int = Query(12, ge=1, le=40),  # MUST match the Sankey's `limit` so nodes agree
    expand_other: bool = False,        # MUST match the Sankey's `expand_other`
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: sqlite3.Connection = Depends(get_db),
):
    """The individual questions behind one Sankey flow or node (BILL-11): the
    question-type irományok whose asker faction is ``faction``, whose question
    type is ``main_type`` and/or whose answerer is ``answerer`` (a specific
    ``ministry`` when ``answerer == "ministry"``). A clicked stage-1 ribbon fixes
    faction+type, a stage-2 ribbon fixes type+answerer, a node fixes just itself.
    Uses the same classification as the diagram (same ``top`` ranking and
    ``expand_other`` setting) so a clicked flow lists exactly its questions.
    Paginated, newest-first; each links back to its detail view. Omitting the
    filters lists every question."""
    order_ids, _factions, faction_key, type_key, answerer_key, _slugs = _classify_questions(
        db, period, top, expand_other)

    want = (answerer, ministry or "") if answerer == "ministry" else (answerer, "")

    def fmatch(bid: str) -> bool:
        fk = faction_key(bid)
        if faction == "none":
            return fk is None
        if faction is None:
            return True
        return fk is not None and str(fk) == str(faction)

    matched = [bid for bid in order_ids
               if fmatch(bid)
               and (main_type is None or type_key(bid) == main_type)
               and (answerer is None or answerer_key(bid) == want)]
    total = len(matched)
    page_ids = matched[offset:offset + limit]
    if not page_ids:
        return {"total": total, "limit": limit, "offset": offset, "bills": []}

    ph = ",".join("?" * len(page_ids))
    rows = {r["id"]: r for r in db.execute(
        f"""SELECT id, bill_number, title, type, main_type, status, submitted_date
            FROM bill WHERE id IN ({ph})""", page_ids)}
    sponsors = _sponsors_for(db, page_ids)
    responders = _responders_for(db, page_ids)
    bills = [{
        "id": r["id"], "bill_number": r["bill_number"], "title": r["title"],
        "type": r["type"], "main_type": r["main_type"], "status": r["status"],
        "submitted_date": r["submitted_date"], "sponsors": sponsors.get(bid, []),
        "responder": responders.get(bid),
    } for bid in page_ids if (r := rows.get(bid))]
    return {"total": total, "limit": limit, "offset": offset, "bills": bills}


# ---------------------------------------------------------------------------
# What the House decided in a date range: the home page's week digest (HOME-4)
# ---------------------------------------------------------------------------

# A digest, not a search: a sitting week, or at most a month of them.
_DECISIONS_MAX_DAYS = 31

# How an iromány's own votes are told apart from the procedural votes on the way
# to them (amendments, urgency, departures from the standing orders): by the vote's
# own wording (`oka`, kept as `bill_vote.subject`). That wording has been stable
# since cycle 41; before it the House labelled its votes differently
# ("Határozathozatal módosítókról", or not at all), so an older week reports no
# decisions rather than a guess at them. The outcome is always read off `result`,
# never off the wording — the two disagree on at least one vote.
_DECISIVE_PREFIXES = ("önálló indítvány ",   # the final vote (or one of its parts)
                      "mentelmi jog ")        # immunity waived / kept
_DECISIVE_PHRASES = ("interpellációs választ",          # see below
                     "tiszteletdíjának csökkentését")    # a disciplinary fine upheld
# Taking a motion onto the agenda (or refusing to) decides only that stage: it is
# reported as its own decision, since "not even debated" is not "voted down".
_AGENDA_PHRASE = "tárgysorozat"
# When part of a law needs a two-thirds majority its final vote is split in two
# ("…minősített / egyszerű többséget igénylő része…"). Both halves are one decision,
# and the tally reported is the first, the qualified part.
_PART_PHRASE = "többséget igénylő része"
_DECIDED = ("Elfogadva", "Elutasítva")      # a quorum failure decides nothing

# Grouped by what was decided, in the order the digest lists them.
_DECISION_CATEGORIES = ("law", "resolution", "personnel", "immunity",
                        "discipline", "interpellation")


def _decisive_stage(subject: Optional[str]) -> Optional[str]:
    """``"final"`` for a vote that settles the iromány itself, ``"agenda"`` for one
    that settles whether the House takes it up, None for a procedural vote."""
    s = (subject or "").strip().lower()
    if _AGENDA_PHRASE in s:
        return "agenda"
    if s.startswith(_DECISIVE_PREFIXES) or any(p in s for p in _DECISIVE_PHRASES):
        return "final"
    return None


def _decision_category(main_type: Optional[str], type_: Optional[str]) -> str:
    t = (type_ or "").lower()
    if t == "mentelmi":
        return "immunity"
    if "fegyelmi" in t:
        return "discipline"
    return {"T": "law", "S": "personnel", "I": "interpellation"}.get(
        main_type or "", "resolution")      # H, P, B, V, Ü: resolutions and the like


@router.get("/decisions")
def bill_decisions(
    date_from: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    date_to: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    db: sqlite3.Connection = Depends(get_db),
):
    """What the House decided between two dates (inclusive): one entry per iromány
    whose own vote fell in the range — the laws it passed or voted down, its
    resolutions, elections, immunity cases, disciplinary cases, and the
    interpellation answers it voted on.

    Built for the home page's week digest (HOME-4), where "36 votes" says nothing
    about what was decided. Read off the bill's own vote tally (`bill_vote`), which
    links every vote to its iromány — the votes' own subject links do not for a
    law, whose final vote names only the document it was cast on.

    Each entry carries `outcome` — `adopted`, `rejected`, or `mixed` when one
    iromány took several decisive votes that went both ways (an election, one vote
    per nominee) — with the counts behind it, and a `tally` when a single vote
    decided it. An interpellation answer is voted on only when the MP who asked
    rejected it, so every `interpellation` entry is one of those. Cycle-less, like
    the week itself: the range is a date span, not a cycle."""
    try:
        start, end = date.fromisoformat(date_from), date.fromisoformat(date_to)
    except ValueError:
        raise HTTPException(422, "Invalid date")
    if end < start or (end - start).days >= _DECISIONS_MAX_DAYS:
        raise HTTPException(
            422, f"The range must be 1 to {_DECISIONS_MAX_DAYS} days, in order")

    def compute():
        sql = """SELECT bv.bill_id, bv.vote_date, bv.subject, bv.yes, bv.no,
                        bv.abstain, bv.result, {vote_ref} AS vote_ref,
                        b.bill_number, b.number_sort, b.title, b.type,
                        b.main_type, b.status
                 FROM bill_vote bv JOIN bill b ON b.id = bv.bill_id
                 WHERE substr(bv.vote_date, 1, 10) BETWEEN ? AND ?{scope}
                 ORDER BY bv.vote_date, bv.ord"""
        scope = period_and(None, "b.period_number")
        args = (date_from, date_to)
        try:
            rows = db.execute(sql.format(
                vote_ref="(SELECT v.id FROM vote v WHERE v.id = bv.vote_id)",
                scope=scope), args).fetchall()
        except sqlite3.OperationalError:
            # A DB without the Votes module's tables: the tallies stay, unlinked.
            rows = db.execute(sql.format(vote_ref="NULL", scope=scope), args).fetchall()

        groups: dict[tuple, list] = {}
        for r in rows:
            stage = _decisive_stage(r["subject"])
            if stage and r["result"] in _DECIDED:
                groups.setdefault((r["bill_id"], stage), []).append(r)

        decisions = []
        for (bill_id, stage), votes in groups.items():
            b = votes[0]
            adopted = sum(v["result"] == "Elfogadva" for v in votes)
            outcome = ("adopted" if adopted == len(votes)
                       else "rejected" if adopted == 0 else "mixed")
            parts = all(_PART_PHRASE in (v["subject"] or "") for v in votes)
            first = votes[0]
            tally = ({"yes": first["yes"], "no": first["no"],
                      "abstain": first["abstain"], "vote_ref": first["vote_ref"]}
                     if outcome != "mixed" and (len(votes) == 1 or parts) else None)
            decisions.append({
                "bill_id": bill_id, "bill_number": b["bill_number"],
                "title": b["title"], "type": b["type"],
                "category": _decision_category(b["main_type"], b["type"]),
                "stage": stage, "outcome": outcome,
                "date": (votes[-1]["vote_date"] or "")[:10],
                "votes": len(votes), "adopted": adopted,
                "rejected": len(votes) - adopted,
                "tally": tally, "status": b["status"],
                "_sort": b["number_sort"] or 0,
            })
        decisions.sort(key=lambda d: (_DECISION_CATEGORIES.index(d["category"]),
                                      d["date"], d["_sort"], d["bill_number"] or ""))
        for d in decisions:
            del d["_sort"]
        return {"date_from": date_from, "date_to": date_to, "decisions": decisions}

    return cached_aggregate("bill_decisions", (date_from, date_to), compute)


# ---------------------------------------------------------------------------
# What the House is about to vote on and debate: the home page's bills (HOME-5)
# ---------------------------------------------------------------------------

# A motion is numbered after its iromány ("T/816/2" is the urgency motion on
# T/816). The order paper's procedural decisions name the motion; the reader wants
# the bill it is about.
_MOTION_CODE_RE = re.compile(r"^([A-ZÁÉÍÓÖŐÚÜŰ]/\d+)/\d+$")
# Now and then the number stays at the head of an item's title instead of in the
# gutter it is printed in ("T/668/10 A köztársasági elnök által …").
_TITLE_CODE_RE = re.compile(r"^([A-ZÁÉÍÓÖŐÚÜŰ]/\d+)(?:/\d+)?\.?\s")
_DEBATE_RE = re.compile(r"\bvit[aá]")
# The order paper's flags that say how the *iromány* is handled, in the order a
# reader weighs them. The rest describe the item's slot on the day ("quorum
# needed", "nationality agenda item") and stay on the order paper's own card.
_BILL_FLAGS = ("exceptional", "urgent", "derogation", "two_thirds", "four_fifths",
               "cardinal", "secret_vote")


def _agenda_step_kind(stage: Optional[str], section: Optional[str]) -> tuple[str, bool]:
    """What an order-paper item will do to its iromány: ``vote``, ``debate``,
    ``procedure`` (a decision on how it is handled — urgency, exceptional
    procedure, a late addition to the agenda) or ``other``; and whether the vote
    is the final one.

    Read off the stage line the napirend prints ("Általános vita a lezárásig",
    "Döntés az összegző módosító javaslatról és a zárószavazás"), or, where it
    prints none, off the heading the item stands under."""
    s = (stage or "").strip().lower()
    sec = (section or "").strip().lower()
    if "zárószavazás" in s:
        return "vote", True
    if s.startswith(("döntés", "határozathozatal", "a határozathozatal",
                     "tárgyalás és döntés")):
        return "vote", False
    if _DEBATE_RE.search(s):
        return "debate", False
    if not s:
        if sec.startswith("döntések"):      # "Döntések, határozathozatalok"
            return "vote", False
        if sec.startswith("döntés"):        # "Döntés sürgős tárgyalásról", …
            return "procedure", False
        if _DEBATE_RE.search(sec):          # "Az általános viták a lezárásig"
            return "debate", False
    return "other", False


@router.get("/upcoming")
def upcoming_bills(db: sqlite3.Connection = Depends(get_db)):
    """The irományok the coming sitting's order paper will vote on or debate, one
    entry per iromány, each with where it stands — the home page's highlight of
    what the House is about to decide (HOME-5).

    The order paper (NR-5) lists *items* per day; this turns them round to the
    bills: every item that names an iromány we hold becomes a ``step`` of that
    iromány (its date, what it will do — ``vote`` / ``debate`` / ``procedure`` /
    ``other`` — and the stage as the napirend prints it), and the iromány brings
    its upstream status and stage diagram (BILL-4). A procedural decision names
    the motion it is taken on (``T/816/2``), so it is counted to the bill that
    motion belongs to.

    Like the order paper this is a **plan**, so the response carries the document
    and the moment it was issued. It serves the whole document: the caller drops
    the days already behind it, on its own calendar, as the order paper's card
    does — which keeps this cacheable across midnight."""
    empty = {"agenda": None, "bills": []}

    def compute():
        try:
            agenda = db.execute(
                """SELECT slug, url, label, status_label, status_at, first_date,
                          last_date
                     FROM agenda_doc WHERE kind = 'agenda'
                    ORDER BY ord LIMIT 1""").fetchone()
        except sqlite3.OperationalError:     # a DB built before the order paper
            return empty
        if not agenda:
            return empty
        items = db.execute(
            """SELECT i.id, i.day_ord, i.ordinal, i.bill_code, i.bill_id,
                      i.section, i.title, i.stage, i.flags,
                      COALESCE(d.date, i.date) AS date, d.weekday
                 FROM agenda_doc_item i
                 LEFT JOIN agenda_doc_day d
                   ON d.doc_slug = i.doc_slug AND d.ord = i.day_ord
                WHERE i.doc_slug = ?
                ORDER BY i.day_ord, i.id""", (agenda["slug"],)).fetchall()

        # The number each unlinked item is really about: its motion's bill, or a
        # number its title starts with. Resolved like the loader resolves the
        # linked ones — the latest cycle holding that number.
        def wanted(r) -> Optional[str]:
            if r["bill_id"]:
                return None
            code = (r["bill_code"] or "").strip()
            m = _MOTION_CODE_RE.match(code) if code else _TITLE_CODE_RE.match(r["title"] or "")
            return m.group(1) if m else None

        codes = {c for r in items if (c := wanted(r))}
        by_code: dict[str, str] = {}
        if codes:
            ph = ",".join("?" * len(codes))
            for r in db.execute(
                    f"""SELECT bill_number, id FROM bill WHERE bill_number IN ({ph})
                         ORDER BY period_number""", sorted(codes)):
                by_code[r["bill_number"]] = r["id"]     # the latest cycle wins

        steps_by_bill: dict[str, list] = {}
        flags_by_bill: dict[str, set] = {}
        for r in items:
            bill_id = r["bill_id"] or by_code.get(wanted(r) or "")
            if not bill_id:
                continue
            kind, final = _agenda_step_kind(r["stage"], r["section"])
            label = ((r["stage"] or "").strip() if kind in ("vote", "debate")
                     else (r["section"] or "").strip() if kind == "procedure"
                     else "") or None
            steps = steps_by_bill.setdefault(bill_id, [])
            step = {"date": r["date"], "weekday": r["weekday"],
                    "ordinal": r["ordinal"], "kind": kind, "final": final,
                    "label": label, "code": r["bill_code"]}
            # One item continued under a second heading is still one step.
            if not any((s["date"], s["kind"], s["label"])
                       == (step["date"], kind, label) for s in steps):
                steps.append(step)
            flags_by_bill.setdefault(bill_id, set()).update(
                f for f in (r["flags"] or "").split(",") if f)

        ids = list(steps_by_bill)               # in order of their first step
        if not ids:
            return {"agenda": _agenda_ref(agenda), "bills": []}
        ph = ",".join("?" * len(ids))
        rows = {r["id"]: r for r in db.execute(
            f"""SELECT id, bill_number, title, type, main_type, status,
                       stages_json
                  FROM bill WHERE id IN ({ph})""", ids)}
        sponsors = _sponsors_for(db, ids)
        topics = _topics_for(db, ids)
        bills = [{
            "bill_id": bid, "bill_number": r["bill_number"], "title": r["title"],
            "type": r["type"], "main_type": r["main_type"],
            "category": _decision_category(r["main_type"], r["type"]),
            "status": r["status"], "stages": _stages(r["stages_json"]),
            "topic": topics.get(bid), "sponsors": sponsors.get(bid, []),
            "flags": [f for f in _BILL_FLAGS if f in flags_by_bill.get(bid, ())],
            "steps": steps_by_bill[bid],
        } for bid in ids if (r := rows.get(bid))]
        return {"agenda": _agenda_ref(agenda), "bills": bills}

    return cached_aggregate("bills_upcoming", (), compute)


def _agenda_ref(agenda: sqlite3.Row) -> dict:
    """The order paper a claim about the coming sitting was read off (TRUST-1)."""
    return {"slug": agenda["slug"], "url": agenda["url"], "label": agenda["label"],
            "status_label": agenda["status_label"], "status_at": agenda["status_at"],
            "first_date": agenda["first_date"], "last_date": agenda["last_date"]}


def _rows(db: sqlite3.Connection, sql: str, bill_id: str) -> list[dict]:
    return [dict(r) for r in db.execute(sql, (bill_id,)).fetchall()]


def _motions_for(db: sqlite3.Connection, bill_id: str) -> list[dict]:
    """The bill's non-self-standing motions, each with its submitters grouped in
    (MP sponsors linked to their profile via person_id, EXT-2)."""
    motions = [dict(r) for r in db.execute(
        """SELECT id, iromany_id, bill_number, main_type, type, submitted_date,
                  text_url, text_caption, no_text, has_vote, note
           FROM bill_motion WHERE bill_id = ? ORDER BY ord""", (bill_id,)).fetchall()]
    if not motions:
        return []
    by_id = {m["id"]: m for m in motions}
    for m in motions:
        m["no_text"] = bool(m["no_text"])
        m["has_vote"] = bool(m["has_vote"])
        m["sponsors"] = []
    rows = db.execute(
        f"""SELECT ms.motion_id, ms.person_id, ms.label,
                   p.label AS person_label,
                   f.id AS faction_id, f.label AS faction_label, f.color AS faction_color
            FROM bill_motion_sponsor ms
            LEFT JOIN person p ON p.person_id = ms.person_id
            LEFT JOIN faction f ON f.id = ms.faction_id
            WHERE ms.motion_id IN ({",".join("?" * len(motions))})
            ORDER BY ms.motion_id, ms.ord""",
        [m["id"] for m in motions]).fetchall()
    for r in rows:
        by_id[r["motion_id"]]["sponsors"].append({
            "person_id": r["person_id"],
            "label": r["label"],
            "name": r["person_label"] or r["label"],
            "faction": {"id": r["faction_id"], "label": r["faction_label"],
                        "color": r["faction_color"]} if r["faction_label"] else None,
        })
    # Which motions can be shown as a diff of the bill (BILL-16).
    try:
        amend = {r["motion_number"]: r for r in db.execute(
            """SELECT ad.motion_number, ad.scan,
                      (SELECT COUNT(*) FROM amendment_point ap
                       WHERE ap.amendment_id = ad.id) AS points
               FROM amendment_doc ad WHERE ad.bill_id = ?""", (bill_id,))}
    except sqlite3.OperationalError:
        amend = {}
    for m in motions:
        m.pop("id", None)
        a = amend.get(m["bill_number"])
        m["amendment"] = ({"points": a["points"], "scan": bool(a["scan"])}
                          if a else None)
    return motions


def _vote_motions(db: sqlite3.Connection, bill_id: str,
                  vote_ids: list[str]) -> dict[str, list]:
    """Which of the bill's own motions each of its votes decided, by vote id.

    The bill's vote tally only says "összegző módosító javaslat elfogadva"; the
    vote's subjects (Votes module) name the motion — by number alone ("779/4"), as
    the bill's motion list numbers it. Matching within this bill's motions keeps
    the lookup on idx_bill_motion_bill. A vote the Votes module hasn't ingested
    has no subjects, so it simply names no motion."""
    if not vote_ids:
        return {}
    ph = ",".join("?" * len(vote_ids))
    rows = db.execute(
        f"""SELECT vs.vote_id, bm.bill_number, bm.type
            FROM vote_subject vs
            JOIN bill_motion bm ON bm.bill_id = ? AND bm.bill_number = vs.bill_number
            WHERE vs.vote_id IN ({ph})
            ORDER BY vs.vote_id, vs.ord""", [bill_id, *vote_ids]).fetchall()
    out: dict[str, list] = {}
    for r in rows:
        out.setdefault(r["vote_id"], []).append(
            {"bill_number": r["bill_number"], "type": r["type"]})
    return out


def _debate_speeches(db: sqlite3.Connection, start: sqlite3.Row,
                     end: sqlite3.Row, session_ids: list[str]) -> list[dict]:
    """The plenary speeches from the debate-opening anchor through the closing
    one (inclusive), in proceedings order, restricted to the sittings that
    actually record a debate event for this bill (the anchors' sittings plus
    any "… folytatása" continuation days). A date-only window would sweep in
    whole unrelated sittings falling between the anchors and interleave two
    sittings sharing a calendar date. Each speaker who is a known MP links to
    their profile via the shared `person` entity (EXT-2)."""
    ph = ",".join("?" * len(session_ids))
    rows = db.execute(
        f"""SELECT sp.uid, sp.speech_index, sp.speaker_label, sp.person_id,
                  sp.speaker_status, sp.duration, sp.has_text,
                  p.label AS person_label, p.photo_uri,
                  f.label AS faction_label, f.color AS faction_color,
                  ss.date AS session_date, ss.sitting
           FROM speech sp
           JOIN session ss ON ss.id = sp.session_id
           LEFT JOIN person p ON p.person_id = sp.person_id
           LEFT JOIN faction f ON f.id = sp.faction_id
           WHERE sp.session_id IN ({ph})
             AND (sp.session_id <> ? OR sp.speech_index >= ?)
             AND (sp.session_id <> ? OR sp.speech_index <= ?)
           ORDER BY ss.date, ss.id, sp.speech_index""",
        [*session_ids,
         start["session_id"], start["speech_index"],
         end["session_id"], end["speech_index"]]).fetchall()
    return [{
        "uid": r["uid"],
        "speaker": {"person_id": r["person_id"],
                    "label": r["person_label"] or r["speaker_label"],
                    "photo_uri": r["photo_uri"], "status": r["speaker_status"]},
        "faction": {"label": r["faction_label"], "color": r["faction_color"]}
                   if r["faction_label"] else None,
        "duration": r["duration"], "has_text": bool(r["has_text"]),
        "date": r["session_date"], "sitting": r["sitting"],
    } for r in rows]


def _debates_for(db: sqlite3.Connection, bill_id: str) -> list[dict]:
    """Reconstruct each plenary debate as the run of speeches between its
    opening and closing events (BILL-10). Events come in chronological order;
    a debate start is matched to the next event with its paired closing name.
    A bracket whose anchors don't both resolve to ingested speeches is skipped
    (graceful degradation, SCR-5)."""
    evs = db.execute(
        """SELECT e.ord, e.name, e.event_date, e.speech_number,
                  s.uid AS speech_uid, s.speech_index, s.session_id,
                  ss.date AS sdate
           FROM bill_event e
           LEFT JOIN speech s ON s.uid = (
               SELECT s2.uid FROM speech s2 WHERE s2.speech_uuid = e.speech_id
               ORDER BY s2.speech_index LIMIT 1)
           LEFT JOIN session ss ON ss.id = s.session_id
           WHERE e.bill_id = ? ORDER BY e.ord""", (bill_id,)).fetchall()

    pending: dict[str, tuple] = {}   # closing-event name -> (start row, label, start name)
    debates: list[dict] = []
    for e in evs:
        info = _DEBATE_STARTS.get(e["name"])
        if info:
            pending[info["end"]] = (e, info["label"], e["name"])
            continue
        match = pending.pop(e["name"], None)
        if not match:
            continue
        start, label, start_name = match
        if start["speech_uid"] is None or e["speech_uid"] is None:
            continue
        # The debate's sittings: the anchors' own, plus any day the source
        # marks as a continuation ("<phase> folytatása") between them. A
        # multi-day debate resumed on a later sitting still reads end to end,
        # but sittings that merely fall between the anchor dates stay out.
        cont_name = f"{label} folytatása"
        session_ids = {start["session_id"], e["session_id"]}
        session_ids.update(
            ev["session_id"] for ev in evs
            if start["ord"] < ev["ord"] < e["ord"]
            and ev["name"] == cont_name and ev["session_id"] is not None)
        speeches = _debate_speeches(db, start, e, sorted(session_ids))
        if not speeches:
            continue
        debates.append({
            "label": label,
            "start_event": start_name, "end_event": e["name"],
            "start_date": start["event_date"], "end_date": e["event_date"],
            "start_speech_uid": start["speech_uid"],
            "end_speech_uid": e["speech_uid"],
            "speeches": speeches,
        })
    return debates


def _video_answer(db: sqlite3.Connection, bill_id: str) -> Optional[dict]:
    """The oral answer to a question-type iromány, with a per-speech video clip
    ready to embed (VIE-9). Resolves the first answer event (`_ANSWER_EVENTS`)
    to its plenary speech via the shared speech UUID, then crops the day stream
    to that speech. Returns ``None`` for a written-only answer (no speech) or a
    bill with no answer event — the bill page then shows no player."""
    ph = ",".join("?" * len(_ANSWER_EVENTS))
    row = db.execute(
        f"""SELECT e.name AS event_name, e.related_label, e.event_date,
                   s.uid, s.speaker_label, s.person_id, s.speaker_status,
                   s.video_start, s.video_end, s.has_text, s.duration,
                   p.label AS person_label, p.photo_uri,
                   f.label AS faction_label, f.color AS faction_color,
                   ss.video_uri AS day_uri, ss.video_playseq AS day_playseq,
                   ss.date AS session_date, ss.sitting
            FROM bill_event e
            JOIN speech s ON s.uid = (
                SELECT s2.uid FROM speech s2 WHERE s2.speech_uuid = e.speech_id
                ORDER BY s2.speech_index LIMIT 1)
            JOIN session ss ON ss.id = s.session_id
            LEFT JOIN person p ON p.person_id = s.person_id
            LEFT JOIN faction f ON f.id = s.faction_id
            WHERE e.bill_id = ? AND e.name IN ({ph})
            ORDER BY e.ord LIMIT 1""",
        (bill_id, *_ANSWER_EVENTS)).fetchone()
    if not row:
        return None
    clip = per_speech_clip(row["day_uri"], row["day_playseq"],
                           row["video_start"], row["video_end"])
    video_uri = clip["video_uri"] if clip else row["day_uri"]
    if not video_uri:
        return None
    return {
        "speech_uid": row["uid"],
        "event_name": row["event_name"],
        "responder_label": row["related_label"],
        "speaker": {"person_id": row["person_id"],
                    "label": row["person_label"] or row["speaker_label"],
                    "photo_uri": row["photo_uri"], "status": row["speaker_status"]},
        "faction": {"label": row["faction_label"], "color": row["faction_color"]}
                   if row["faction_label"] else None,
        "video_uri": video_uri,
        "video_playseq": clip["video_playseq"] if clip else row["day_playseq"],
        "using_clip": bool(clip),
        "has_text": bool(row["has_text"]),
        "duration": row["duration"],
        "date": row["session_date"], "sitting": row["sitting"],
    }


# ---------------------------------------------------------------------------
# What a bill changes (BILL-14..16)
# ---------------------------------------------------------------------------

# How many changed provisions one /changes response carries with their diffs.
# An omnibus bill (a renaming across 176 laws) runs to well over a thousand; the
# laws past this budget come back as counts, and the page fetches each one's
# provisions (`?law=`) when the reader opens it.
_CHANGE_BUDGET = 120
# How many of the bill's changed sections (BILL-15) the first response carries;
# the rest come with `?part=evolution` when the reader asks for all of them.
# An omnibus bill's consolidated text differs from the bill in well over a
# hundred sections, each of them a whole § on both sides.
_EVOLUTION_HEAD = 8


def _law_change_head(db: sqlite3.Connection, bill_id: str) -> Optional[sqlite3.Row]:
    try:
        return db.execute("SELECT * FROM law_change_bill WHERE bill_id = ?",
                          (bill_id,)).fetchone()
    except sqlite3.OperationalError:     # a DB built before the feature
        return None


def _law_change_summary(db: sqlite3.Connection, bill_id: str) -> Optional[dict]:
    """The counts the bill page needs to decide which sections to show, or None
    when there is nothing to show at all."""
    head = _law_change_head(db, bill_id)
    if not head:
        return None
    one = lambda sql: db.execute(sql, (bill_id,)).fetchone()[0]  # noqa: E731
    laws = one("SELECT COUNT(*) FROM law_change_law WHERE bill_id = ?")
    changes = one("SELECT COUNT(*) FROM law_change WHERE bill_id = ?")
    unresolved = one("SELECT COUNT(*) FROM law_change_unresolved WHERE bill_id = ?")
    evolution = one("SELECT COUNT(*) FROM bill_evolution WHERE bill_id = ?")
    points = one("SELECT COUNT(*) FROM amendment_point ap JOIN amendment_doc ad "
                 "ON ad.id = ap.amendment_id WHERE ad.bill_id = ?")
    if not (laws or unresolved or evolution or points):
        return None
    methods = [r[0] for r in db.execute(
        "SELECT DISTINCT method FROM law_change_law WHERE bill_id = ?", (bill_id,))]
    return {"laws": laws, "changes": changes, "unresolved": unresolved,
            "evolution": evolution, "amendment_points": points,
            "method": methods[0] if len(methods) == 1 else ("mixed" if methods else None),
            "act": head["act_label"], "scan": bool(head["scan"])}


def _change_kind(before: Optional[str], after: Optional[str]) -> str:
    if not before:
        return "new"
    if not after:
        return "repealed"
    return "modified"


def _law_rows(db: sqlite3.Connection, bill_id: str, law: Optional[str]) -> list[dict]:
    sql = "SELECT * FROM law_change_law WHERE bill_id = ?"
    args: list = [bill_id]
    if law:
        sql += " AND doc_id = ?"
        args.append(law)
    laws = []
    for r in db.execute(sql + " ORDER BY ord", args):
        laws.append({
            "id": r["id"], "doc_id": r["doc_id"], "title": r["title"], "abbr": r["abbr"],
            "url": r["url"], "method": r["method"],
            "base": {"version": r["base_version"], "from": r["base_from"],
                     "to": r["base_to"]} if r["base_version"] is not None else None,
            "target": {"version": r["target_version"], "from": r["target_from"],
                       "to": r["target_to"]} if r["target_version"] is not None else None,
            # computed: the bills Parliament passed that njt does not carry yet,
            # applied to `base` before this one (a DB loaded before: none)
            "includes": json.loads(r["includes_json"])
            if "includes_json" in r.keys() and r["includes_json"] else [],
        })
    return laws


def _law_text_row(db: sqlite3.Connection, doc_id: str,
                  version: Optional[int]) -> Optional[sqlite3.Row]:
    """The njt state a law's changes were read against, whole — when the
    loader has it (a DB built before the full-law view has no table)."""
    if version is None:
        return None
    try:
        return db.execute("SELECT title, units FROM law_text WHERE doc_id = ? AND version = ? "
                          "ORDER BY period_number DESC LIMIT 1", (doc_id, version)).fetchone()
    except sqlite3.OperationalError:
        return None


def _with_full_text(db: sqlite3.Connection, laws: list[dict]) -> None:
    """Mark the laws whose whole text can be shown with the changes in place."""
    try:
        have = {(r[0], r[1]) for r in db.execute(
            "SELECT doc_id, version FROM law_text WHERE doc_id IN (%s)"
            % ",".join("?" * len(laws)), [l["doc_id"] for l in laws])} if laws else set()
    except sqlite3.OperationalError:
        have = set()
    for item in laws:
        item["full_text"] = (item["doc_id"], (item["base"] or {}).get("version")) in have


def _changes_of(db: sqlite3.Connection, law_id: int) -> list[dict]:
    out = []
    for c in db.execute("SELECT * FROM law_change WHERE law_id = ? ORDER BY ord", (law_id,)):
        out.append({"jh": c["jh"], "ref": c["ref"],
                    "ops": [o for o in (c["ops"] or "").split(",") if o],
                    "provisions": json.loads(c["provisions"] or "[]"),
                    "kind": _change_kind(c["before_text"], c["after_text"]),
                    "url": c["url"], "diff": word_diff(c["before_text"], c["after_text"])})
    return out


def _evolution(db: sqlite3.Connection, head: sqlite3.Row, bill_id: str,
               limit: Optional[int]) -> Optional[dict]:
    if not head["evolution_to"]:
        return None
    total = db.execute("SELECT COUNT(*) FROM bill_evolution WHERE bill_id = ?",
                       (bill_id,)).fetchone()[0]
    sql = ("SELECT provision, provision_from, before_text, after_text FROM bill_evolution "
           "WHERE bill_id = ? ORDER BY ord")
    rows = db.execute(sql + (f" LIMIT {int(limit)}" if limit else ""), (bill_id,)).fetchall()
    return {
        "from": {"number": head["evolution_from"], "url": head["evolution_from_url"]},
        "to": {"number": head["evolution_to"], "url": head["evolution_to_url"]},
        "unchanged": head["evolution_unchanged"], "total": total,
        "provisions": [{"provision": r["provision"], "from": r["provision_from"],
                        "kind": _change_kind(r["before_text"], r["after_text"]),
                        "diff": word_diff(r["before_text"], r["after_text"])}
                       for r in rows]}


@router.get("/{bill_id}/changes")
def bill_changes(bill_id: str, law: Optional[str] = Query(
                     None, description="one amended law (njt id) — its provisions only"),
                 part: Optional[str] = Query(
                     None, description="`evolution`: every changed section of the bill"),
                 db: sqlite3.Connection = Depends(get_db)):
    """What a bill changes (BILL-14..16).

    * `laws` — each law the bill amends, with every changed provision as a word
      diff. `method` says where the new text comes from: `njt` (the bill became
      law and njt.hu's own time states are compared, exact) or `computed` (the
      bill's amending instructions applied to njt's newest state). Past
      `_CHANGE_BUDGET` provisions, a law comes back with `changes: null` and
      `truncated: true`; ask for it with `?law=<doc_id>`.
    * `unresolved` — instructions that could not be applied, in the bill's words.
    * `evolution` — the bill as submitted against its egységes javaslat: the
      first `_EVOLUTION_HEAD` changed sections and their `total`; all of them
      with `?part=evolution`.
    * `amendments` — the bill's módosító javaslatok and how many points each has
      (the points themselves: `/amendments?number=`)."""
    b = db.execute("SELECT id, period_number FROM bill WHERE id = ?", (bill_id,)).fetchone()
    if not b or not period_in_scope(b["period_number"]):
        raise HTTPException(404, "Bill not found")
    head = _law_change_head(db, bill_id)
    if not head:
        return {"available": False}
    if part == "evolution":
        return {"available": True, "evolution": _evolution(db, head, bill_id, None)}
    laws = _law_rows(db, bill_id, law)
    counts = {r[0]: r[1] for r in db.execute(
        "SELECT law_id, COUNT(*) FROM law_change WHERE bill_id = ? GROUP BY law_id",
        (bill_id,))}
    spent = 0
    for item in laws:
        n = counts.get(item["id"], 0)
        item["count"] = n
        if law or spent + n <= _CHANGE_BUDGET or spent == 0:
            item["changes"] = _changes_of(db, item["id"])
            item["truncated"] = False
            spent += n
        else:
            item["changes"] = None
            item["truncated"] = True
        item.pop("id")
    _with_full_text(db, laws)
    if law:
        return {"available": True, "laws": laws}

    unresolved = [dict(r) for r in db.execute(
        """SELECT provision, doc_id, reason, text FROM law_change_unresolved
           WHERE bill_id = ? ORDER BY ord""", (bill_id,))]
    evolution = _evolution(db, head, bill_id, _EVOLUTION_HEAD)
    amendments = [dict(r) | {"scan": bool(r["scan"]), "marked": bool(r["marked"])}
                  for r in db.execute(
        """SELECT ad.motion_number AS number, ad.type, ad.url, ad.scan, ad.marked,
                  ad.error, (SELECT COUNT(*) FROM amendment_point ap
                             WHERE ap.amendment_id = ad.id) AS points
           FROM amendment_doc ad WHERE ad.bill_id = ? ORDER BY ad.ord""", (bill_id,))]
    stats = json.loads(head["stats_json"]) if head["stats_json"] else {}
    return {
        "available": True,
        "source": {"number": head["source_number"], "url": head["source_url"],
                   "kind": head["source_kind"]} if head["source_number"] else None,
        "scan": bool(head["scan"]),
        "act": {"label": head["act_label"], "doc_id": head["act_doc"],
                "url": head["act_url"]} if head["act_label"] else None,
        "computed_at": head["computed_at"], "stats": stats,
        "laws": laws, "unresolved": unresolved, "evolution": evolution,
        "amendments": amendments,
    }


@router.get("/{bill_id}/changes/full")
def bill_law_full(bill_id: str,
                  law: str = Query(..., description="the amended law (njt id)"),
                  db: sqlite3.Connection = Depends(get_db)):
    """One law a bill amends, whole, with the bill's changes in place (BILL-14).

    `blocks` is the law in reading order: `{unit}` for text the bill leaves
    alone (`jh`, `cls`, `label`, `text`), `{change, units}` for the bill's
    `change`-th change of this law (as `changes` lists them, each as in
    `/changes`), its units each `eq` / `mod` / `ins` / `del` with its text as
    diff segments. The text is the njt state the changes were read against
    (`law.base`); `available: false` when the site does not hold it. A unit a
    bill of `law.includes` rewrote shows the change from its text as that bill
    left it; that bill's other changes are not in the text."""
    b = db.execute("SELECT id, period_number FROM bill WHERE id = ?", (bill_id,)).fetchone()
    if not b or not period_in_scope(b["period_number"]):
        raise HTTPException(404, "Bill not found")
    if not _law_change_head(db, bill_id):
        raise HTTPException(404, "Law not found")
    laws = _law_rows(db, bill_id, law)
    if not laws:
        raise HTTPException(404, "Law not found")
    item = laws[0]
    text = _law_text_row(db, item["doc_id"], (item["base"] or {}).get("version"))
    rows = db.execute("SELECT * FROM law_change WHERE law_id = ? ORDER BY ord",
                      (item.pop("id"),)).fetchall()
    if not text:
        return {"available": False, "law": item}
    changes = [{"jh": r["jh"], "before_text": r["before_text"], "after_text": r["after_text"],
                "after_units": json.loads(r["after_units"]) if r["after_units"] else None,
                "before_units": json.loads(r["before_units"])
                if "before_units" in r.keys() and r["before_units"] else None,
                "anchor": r["anchor"]} for r in rows]
    blocks = lawtext.merge(json.loads(zlib.decompress(text["units"])), changes)
    return {"available": True, "law": item,
            "changes": [{"jh": r["jh"], "ref": r["ref"],
                         "ops": [o for o in (r["ops"] or "").split(",") if o],
                         "provisions": json.loads(r["provisions"] or "[]"),
                         "kind": _change_kind(r["before_text"], r["after_text"]),
                         "url": r["url"]} for r in rows],
            "blocks": blocks}


@router.get("/{bill_id}/amendments")
def bill_amendment(bill_id: str,
                   number: str = Query(..., description='the motion number, e.g. "438/2"'),
                   db: sqlite3.Connection = Depends(get_db)):
    """One módosító javaslat of a bill, point by point, each point the bill
    provision it changes with its insertions and deletions (BILL-16)."""
    b = db.execute("SELECT id, period_number FROM bill WHERE id = ?", (bill_id,)).fetchone()
    if not b or not period_in_scope(b["period_number"]):
        raise HTTPException(404, "Bill not found")
    try:
        doc = db.execute("SELECT * FROM amendment_doc WHERE bill_id = ? AND motion_number = ?",
                         (bill_id, number)).fetchone()
    except sqlite3.OperationalError:
        doc = None
    if not doc:
        raise HTTPException(404, "Amendment not found")
    points = [{"point": p["point"], "target": p["target"], "kind": p["kind"],
               "segments": json.loads(p["segments_json"] or "[]")}
              for p in db.execute("SELECT * FROM amendment_point WHERE amendment_id = ? "
                                  "ORDER BY ord", (doc["id"],))]
    return {"number": doc["motion_number"], "type": doc["type"], "url": doc["url"],
            "scan": bool(doc["scan"]), "marked": bool(doc["marked"]),
            "error": doc["error"], "points": points}


@router.get("/{bill_id}")
def get_bill(bill_id: str, db: sqlite3.Connection = Depends(get_db)):
    """A single bill with its full sponsor list and detail sections (events,
    votes, committees, deadlines, documents, non-self-standing motions).

    Each vote carries the same derived figures the Votes list shows on its cards:
    attendance (`present` / `seats` / `attendance`) and cross-voting (`defectors`,
    `defector_share`, `defector_factions`), for the votes the Votes module has
    ingested (`vote_ref`), and the bill's own motions it decided (`motions`)."""
    b = db.execute("SELECT * FROM bill WHERE id = ?", (bill_id,)).fetchone()
    # An iromány of a cycle this deployment does not serve (CYC-7) is not found here.
    if not b or not period_in_scope(b["period_number"]):
        raise HTTPException(404, "Bill not found")
    sponsors = _sponsors_for(db, [bill_id]).get(bill_id, [])
    topic = _topics_for(db, [bill_id]).get(bill_id)

    events = _rows(db,
        """SELECT e.event_date, e.name, e.person_id, e.related_label,
                  e.speech_number, e.vote_id, e.remark, p.label AS person_name,
                  (SELECT s.uid FROM speech s WHERE s.speech_uuid = e.speech_id
                   ORDER BY s.speech_index LIMIT 1) AS speech_uid
           FROM bill_event e LEFT JOIN person p ON p.person_id = e.person_id
           WHERE e.bill_id = ? ORDER BY e.ord""", bill_id)
    committee_events = _rows(db,
        """SELECT c.event_date, c.name, c.committee, c.person_id, c.person_label,
                  c.amendment, c.overreaching_amendment, c.report,
                  p.label AS person_name
           FROM bill_committee_event c LEFT JOIN person p ON p.person_id = c.person_id
           WHERE c.bill_id = ? ORDER BY c.ord""", bill_id)
    # Each bill vote carries the upstream szavazasId (vote_id). Where the Votes
    # module has ingested that vote, resolve a `vote_ref` so the bill page can
    # link into the full roll call (EXT-2); otherwise it stays a plain tally.
    try:
        votes = _rows(db,
            """SELECT bv.vote_date, bv.subject, bv.yes, bv.no, bv.abstain,
                      bv.result, bv.vote_id,
                      (SELECT v.id FROM vote v WHERE v.id = bv.vote_id) AS vote_ref
               FROM bill_vote bv WHERE bv.bill_id = ? ORDER BY bv.ord""", bill_id)
    except sqlite3.OperationalError:
        # Pre-votes-migration DB: the `vote` table may not exist (the other
        # consumers guard the same way) — degrade to plain tallies, no links.
        votes = _rows(db,
            """SELECT bv.vote_date, bv.subject, bv.yes, bv.no, bv.abstain,
                      bv.result, bv.vote_id, NULL AS vote_ref
               FROM bill_vote bv WHERE bv.bill_id = ? ORDER BY bv.ord""", bill_id)
    # Attendance and cross-voting for the votes the Votes module has ingested, so
    # a bill's tallies read like the cards in that list (same numbers, same
    # source). A vote we hold no per-faction breakdown for keeps the null shape.
    _ingested = [v["vote_ref"] for v in votes if v["vote_ref"]]
    _attendance = attendance_for(db, _ingested)
    _crossvoting = crossvoting_for(db, _ingested)
    _divided = governing_splits(db, _ingested)
    _motions = _vote_motions(db, bill_id, _ingested)
    for v in votes:
        v.update(_attendance.get(v["vote_ref"], NO_ATTENDANCE))
        v.update(_crossvoting.get(v["vote_ref"], NO_CROSSVOTING))
        v["governing_split"] = _divided.get(v["vote_ref"], [])
        v["motions"] = _motions.get(v["vote_ref"], [])
    deadlines = _rows(db,
        "SELECT name, deadline, reference, remark FROM bill_deadline "
        "WHERE bill_id = ? ORDER BY ord", bill_id)
    committees = _rows(db,
        "SELECT committee, role, reference, parts FROM bill_committee "
        "WHERE bill_id = ? ORDER BY ord", bill_id)
    documents = _rows(db,
        "SELECT kind, title, url, doc_date, published FROM bill_document "
        "WHERE bill_id = ? ORDER BY ord", bill_id)
    motion_summary = _rows(db,
        "SELECT type, valid, withdrawn, total FROM bill_motion_summary "
        "WHERE bill_id = ? ORDER BY ord", bill_id)
    motions = _motions_for(db, bill_id)
    debates = _debates_for(db, bill_id)
    video_answer = _video_answer(db, bill_id)

    return {
        "id": b["id"], "bill_number": b["bill_number"], "title": b["title"],
        "type": b["type"], "main_type": b["main_type"], "status": b["status"],
        "submitted_date": b["submitted_date"],
        # The latest dated entry on the record (BILL-17); derived by the loader.
        "updated_date": b["updated_date"] if "updated_date" in b.keys() else None,
        "text_url": b["text_url"],
        "text_caption": b["text_caption"], "texts": _texts(b),
        "source_url": _source_url(b),
        "no_text": bool(b["no_text"]), "period_number": b["period_number"],
        "stages": _stages(b["stages_json"]),
        "sponsors": sponsors,
        # What the model read the iromány's own document text as being about
        # (TOPIC-8); null where it had nothing confident to say.
        "topic": topic,
        # extra header fields from the detail sheet
        "subtype": b["subtype"], "character": b["character"],
        "negotiation_mode": b["negotiation_mode"], "status_type": b["status_type"],
        "current_event": b["current_event"],
        "promulgation_number": b["promulgation_number"], "mk_number": b["mk_number"],
        "promulgation_date": b["promulgation_date"], "remark": b["remark"],
        "last_modifier": b["last_modifier"],
        "kozlony_url": b["kozlony_url"], "kozlony_doc_url": b["kozlony_doc_url"],
        # detail sections
        "events": events, "committee_events": committee_events, "votes": votes,
        "deadlines": deadlines, "committees": committees, "documents": documents,
        "motion_summary": motion_summary, "motions": motions,
        "debates": debates, "video_answer": video_answer,
        # What it changes (BILL-14..16): counts only; the diffs are /changes.
        "law_changes": _law_change_summary(db, bill_id),
    }
