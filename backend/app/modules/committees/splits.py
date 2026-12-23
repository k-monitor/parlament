"""Where the governing side divided in committee (§4E / SPL) — /committees/splits.

Two readings of the committees' record, both made here at query time: the reports'
points turned down against the bill's own side (reports.py), and the votes whose
announced totals the governing side cannot have cast as one (app/splits.py, which
explains why that is a proof and not a guess). The plenary's third is the votes
module's own (/votes/splits).
"""

from __future__ import annotations

import re
import sqlite3
from typing import List, Optional

from fastapi import APIRouter, Depends, Query

from ...db import get_db, period_in_scope, period_key, period_sql
from ...query_cache import cached_aggregate
from ...splits import COMMITTEE_HEADS, governing_by_period, split_votes
from . import reports

router = APIRouter()

# A sitting's own headings, which are not what a vote was about: a clerk who left the
# first agenda point without one has its votes stand under the opening.
_OPENING = re.compile(r"^(?:az ülés |elnöki |napirend)", re.I)
_BILL_NUMBER = re.compile(r"\b([A-Z]{1,2}/\d{1,5})\b")


# The answer for a scope without a known governing side.
_NOTHING = {"heads": COMMITTEE_HEADS, "periods": [], "reportPeriods": [],
            "reportsRead": 0, "reportsFiled": 0, "reports": [], "votes": []}


def _minutes_present(db: sqlite3.Connection) -> bool:
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                           "AND name = 'committee_speech'").fetchone())


def _room(db: sqlite3.Connection, side: dict[int, dict], where: str,
          params: tuple) -> dict[str, list[int]]:
    """Votes in the room by sitting: [the governing side's, everybody else's]. A
    member has one vote however many lists name them (as chair and as present, say);
    one whose group the minutes do not give counts among the others, and once for
    every line, since such a line may name no one ("nemzetiségi szószólónak")."""
    out: dict[str, list[int]] = {}
    for r in db.execute(f"""
            SELECT pp.meeting_id, m.period_number, pp.faction_name,
                   CASE WHEN pp.faction_name IS NULL THEN COUNT(*)
                        ELSE COUNT(DISTINCT pp.name) END AS n
              FROM committee_minutes_person pp
              JOIN committee_meeting m ON m.id = pp.meeting_id
             WHERE pp.role IN ('chair', 'present', 'proxy') AND {where}
             GROUP BY pp.meeting_id, pp.faction_name""", params):
        folded = side.get(r["period_number"], {}).get("folded", ())
        governing = (r["faction_name"] or "").casefold() in folded
        out.setdefault(r["meeting_id"], [0, 0])[0 if governing else 1] += r["n"]
    return out


def _subject(db: sqlite3.Connection, meeting_id: str, period: int, section: Optional[int]) -> dict:
    """The agenda point a speech falls under, and the bill it is about: the one the
    heading itself numbers, or the agenda gives under the same title."""
    head = db.execute("""
        SELECT title FROM committee_minutes_section
         WHERE meeting_id = ? AND ord <= ? AND level = 0 ORDER BY ord DESC LIMIT 1""",
        (meeting_id, section if section is not None else -1)).fetchone()
    title = (head["title"] or "").strip() if head else ""
    if _OPENING.match(title):
        title = ""
    number = _BILL_NUMBER.search(title)
    bill = None
    if number:
        bill = db.execute("SELECT id, bill_number, title FROM bill WHERE period_number = ? "
                          "AND bill_number = ?", (period, number.group(1))).fetchone()
    if bill is None and title:
        bill = db.execute("""
            SELECT b.id, b.bill_number, b.title FROM committee_minutes_item i
              JOIN bill b ON b.id = i.bill_id
             WHERE i.meeting_id = ? AND substr(i.title, 1, 60) = substr(?, 1, 60)""",
            (meeting_id, title)).fetchone()
    return {"item": title or None,
            "billId": bill["id"] if bill else None,
            "billNumber": bill["bill_number"] if bill else None,
            "billTitle": bill["title"] if bill else None}


def _votes(db: sqlite3.Connection, where: str, params: tuple = ()) -> list[dict]:
    """The committee votes the governing side was not one on, newest sitting first.
    `where` is a condition on `m`, the meeting."""
    side = governing_by_period(db)
    if not side or not _minutes_present(db):
        return []
    room = _room(db, side, where, params)
    spoken: dict[str, list] = {}
    for r in db.execute(f"""
            SELECT cs.meeting_id, cs.ord, cs.section_ord, cs.text
              FROM committee_speech cs JOIN committee_meeting m ON m.id = cs.meeting_id
             WHERE cs.text LIKE '%szavaz%' AND {where} ORDER BY cs.meeting_id, cs.ord""", params):
        spoken.setdefault(r["meeting_id"], []).append(r)
    found = {}
    for meeting_id, rows in spoken.items():
        votes = split_votes(((r["ord"], r["text"]) for r in rows), *room.get(meeting_id, (0, 0)))
        if votes:
            sections = {r["ord"]: r["section_ord"] for r in rows}
            found[meeting_id] = [{**v, "section": sections[v["ord"]]} for v in votes]
    if not found:
        return []
    out = []
    for m in db.execute(f"""
            SELECT m.id, m.period_number, m.held_at, cm.held_on, c.id AS committee_id, c.name
              FROM committee_meeting m JOIN committee c ON c.id = m.committee_id
              LEFT JOIN committee_minutes cm ON cm.meeting_id = m.id
             WHERE m.id IN ({",".join("?" * len(found))})
             ORDER BY m.held_at DESC, m.id""", list(found)):
        for v in found[m["id"]]:
            section = v.pop("section")
            out.append({**v, "meetingId": m["id"], "period": m["period_number"],
                        "heldOn": m["held_on"] or (m["held_at"] or "")[:10],
                        "committeeId": m["committee_id"], "committeeName": m["name"],
                        **_subject(db, m["id"], m["period_number"], section)})
    return out


def sitting_splits(db: sqlite3.Connection, meeting_id: str) -> list[dict]:
    """One sitting's divided votes, for its own page."""
    return _votes(db, "m.id = ?", (meeting_id,))


@router.get("/splits")
def committee_splits(
    period: Optional[List[int]] = Query(None),
    bill_id: Optional[str] = Query(None, max_length=64),
    db: sqlite3.Connection = Depends(get_db),
):
    """Where the governing side divided in committee, newest first (§4E / SPL).

    `reports`: the reports with an amendment point the committee turned down though
    the bill's own side backed it, with those points. `votes`: the votes whose
    announced totals prove that at least `dissent` of the governing side's votes —
    `heads` at the least — went another way than the rest of them; the minutes never
    say whose. `periods` are the cycles in scope whose governing side is on record.
    `reportPeriods` are those of them whose reports are being read, `reportsRead` of
    the `reportsFiled` so far.
    With `bill_id`, only what concerns that bill."""
    if bill_id:
        # Only the sittings that had the bill on the agenda, not a whole cycle's.
        bill = db.execute("SELECT period_number, bill_number FROM bill WHERE id = ?",
                          (bill_id,)).fetchone()
        if not bill or not period_in_scope(bill["period_number"]):
            return dict(_NOTHING)
        periods = [p for p in governing_by_period(db) if p == bill["period_number"]]
        votes = _votes(db, """m.period_number = ? AND m.id IN (
            SELECT meeting_id FROM committee_minutes_item WHERE bill_id = ?
            UNION SELECT meeting_id FROM committee_minutes_section
                   WHERE level = 0 AND instr(title, ?))""",
            (bill["period_number"], bill_id, bill["bill_number"] or "?")) if periods else []
        return {"heads": COMMITTEE_HEADS, "periods": periods,
                **reports.coverage(db, periods),
                "reports": reports.split_reports(db, "r.bill_id = ?", (bill_id,)),
                "votes": [v for v in votes if v["billId"] == bill_id]}

    def _compute():
        periods = sorted(p for p in governing_by_period(db)
                         if period_in_scope(p) and (not period or p in period))
        if not periods:
            return dict(_NOTHING)
        return {"heads": COMMITTEE_HEADS, "periods": periods,
                **reports.coverage(db, periods),
                "reports": reports.split_reports(db, period_sql(periods, "r.period_number"), ()),
                "votes": _votes(db, period_sql(periods, "m.period_number"))}

    return cached_aggregate("committee-splits", period_key(period), _compute)
