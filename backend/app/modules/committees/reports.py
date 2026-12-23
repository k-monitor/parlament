"""The committees' reports on bills (§6F / BIZ-36) — /api/v1/committees/reports.

What a committee decided on each amendment point of a bill, from the PDF it files
(the scraper's `committee-reports` stage). Three pages read it: the bill's, the
committee's and the sitting's.

A report names its sitting by nothing but the day, so the two are joined on body
and date here, at query time, like every other cross-link of this module: neither
a committee refresh nor a bills reload touches these rows.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from ...db import get_db, period_in_scope, period_key, period_sql
from ...query_cache import cached_aggregate

router = APIRouter()

# `inadmissible`: thrown out under the House rules, with no vote on its substance.
VERDICTS = ("supported", "modified", "rejected", "inadmissible")

# The day a meeting was held on. `held_at` is a UTC instant and a report carries
# the Budapest date; two hours on is that date for every sitting but one called
# between 23:00 and midnight in winter — and covers the ones the registry times
# at local midnight, which a plain date() files under the day before.
_MEETING_DAY = "date(m.held_at, '+2 hours')"


def tables_present(db: sqlite3.Connection) -> bool:
    """Whether this DB has the reports. One loaded before them serves the rest
    of the module unchanged (EXT-6)."""
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND "
                           "name='committee_report_point_sponsor'").fetchone())


# A point the committee turned down although the bill's own side backed it (§4E /
# SPL-2): the Government agreed to it, or the bill's submitter did and the bill is
# the governing side's — tabled by the Government or by a governing group's MP.
# Of an opposition bill the submitter's word says nothing about the governing side.
SPLIT_POINT_SQL = """(p.committee_position = 'rejected' AND (
    p.government_position = 'agrees'
    OR (p.presenter_position = 'agrees' AND EXISTS (
        SELECT 1 FROM bill_sponsor bs WHERE bs.bill_id = r.bill_id AND (
            (bs.person_id IS NULL AND bs.label LIKE 'kormány%')
            OR bs.faction_id IN (
                SELECT gm.faction_id FROM committee_member gm
                  JOIN committee gc ON gc.id = gm.committee_id
                 WHERE gm.governing = 1 AND gc.period_number = r.period_number))))))"""


def _bool(value):
    return None if value is None else bool(value)


def _marks(items) -> str:
    return ",".join("?" * len(items))


def _at_page(url: str | None, page: int | None) -> str | None:
    """A PDF's address, opening on that page where it is known."""
    return f"{url}#page={page}" if url and page else url


def _heads(db: sqlite3.Connection, rows: list[sqlite3.Row]) -> list[dict]:
    """Report rows as the lists show them: the cover, what the committee says it
    did, and how many points it decided which way."""
    ids = [r["id"] for r in rows]
    if not ids:
        return []
    tally: dict[str, dict] = {}
    for t in db.execute(
            f"""SELECT report_id, COALESCE(committee_position, 'none') AS code,
                       COUNT(*) AS n
                  FROM committee_report_point WHERE report_id IN ({_marks(ids)})
                 GROUP BY report_id, code""", ids):
        tally.setdefault(t["report_id"], {})[t["code"]] = t["n"]
    days: dict[str, list] = {}
    for d in db.execute(
            f"""SELECT d.report_id, d.day,
                       (SELECT m.id FROM committee_meeting m
                         WHERE m.committee_id = d.committee_id
                           AND {_MEETING_DAY} = d.day
                         ORDER BY m.held_at, m.id LIMIT 1) AS meeting_id
                  FROM committee_report_day d WHERE d.report_id IN ({_marks(ids)})
                 ORDER BY d.day""", ids):
        days.setdefault(d["report_id"], []).append(
            {"day": d["day"], "meetingId": d["meeting_id"]})
    split = {s["id"]: s["n"] for s in db.execute(
        f"""SELECT r.id, COUNT(*) AS n FROM committee_report r
              JOIN committee_report_point p ON p.report_id = r.id
             WHERE r.id IN ({_marks(ids)}) AND {SPLIT_POINT_SQL} GROUP BY r.id""", ids)}
    out = []
    for r in rows:
        counts = tally.get(r["id"], {})
        out.append({
            "id": r["id"], "number": r["number"], "kind": r["kind"],
            "period": r["period_number"],
            "billId": r["bill_id"], "billNumber": r["bill_number"],
            "billTitle": r["bill_title"],
            # Linked only where this deployment holds the document (BIZ-11).
            "held": r["held"] is not None,
            "committeeId": r["committee_id"], "committeeName": r["committee_name"],
            "submittedDate": r["submitted_date"], "url": r["url"],
            "sittings": days.get(r["id"], []),
            "role": r["role"], "roleRef": r["role_ref"],
            "filedBy": ({"name": r["filed_by"], "role": r["filed_by_role"]}
                        if r["filed_by"] else None),
            "closedOn": r["closed_on"],
            "ownProposal": _bool(r["own_proposal"]), "proposalNote": r["proposal_note"],
            "ownMotion": _bool(r["own_motion"]),
            "overreaching": bool(r["overreaching"]),
            "noAmendments": bool(r["no_amendments"]),
            "noPosition": bool(r["no_position"]),
            "hasOpinion": bool(r["opinion"]),
            "minority": bool(r["minority"]),
            "minorityUrl": (_at_page(r["url"], r["minority_page"])
                            if r["minority_page"] else None),
            "scan": bool(r["scan"]), "unread": r["unread"] or 0, "error": r["error"],
            "points": sum(counts.values()),
            **{v: counts.get(v, 0) for v in VERDICTS},
            # Points whose decision could not be read (a scan's OCR).
            "undecided": sum(n for code, n in counts.items() if code not in VERDICTS),
            # Points turned down against the bill's own side (SPL-2).
            "split": split.get(r["id"], 0),
        })
    return out


_SELECT = """SELECT r.*, b.id AS held, b.title AS bill_title
               FROM committee_report r LEFT JOIN bill b ON b.id = r.bill_id"""


def sitting_reports(db: sqlite3.Connection, meeting_id: str) -> list[dict]:
    """The reports a committee made on one of its sittings."""
    if not tables_present(db):
        return []
    rows = db.execute(f"""{_SELECT}
        JOIN committee_report_day d ON d.report_id = r.id
        JOIN committee_meeting m ON m.committee_id = d.committee_id
                                AND {_MEETING_DAY} = d.day
       WHERE m.id = ? ORDER BY r.number_sort, r.id""", (meeting_id,)).fetchall()
    return _heads(db, rows)


def report_counts(db: sqlite3.Connection, meeting_ids: list[str]) -> dict[str, int]:
    """How many reports each of these sittings produced, by meeting id."""
    if not meeting_ids or not tables_present(db):
        return {}
    return {r["id"]: r["n"] for r in db.execute(f"""
        SELECT m.id, COUNT(*) AS n FROM committee_meeting m
          JOIN committee_report_day d ON d.committee_id = m.committee_id
                                     AND d.day = {_MEETING_DAY}
         WHERE m.id IN ({_marks(meeting_ids)}) GROUP BY m.id""", meeting_ids)}


# For the sittings list's "left something behind" filter: `m` is the meeting.
HAS_REPORT_SQL = (f"EXISTS (SELECT 1 FROM committee_report_day d "
                  f"WHERE d.committee_id = m.committee_id AND d.day = {_MEETING_DAY})")


def _faction_colors(db: sqlite3.Connection) -> dict[str, dict]:
    return {f["label"].casefold(): {"id": f["id"], "label": f["label"], "color": f["color"]}
            for f in db.execute("SELECT id, label, color FROM faction")}


def _faction_tally(db: sqlite3.Connection, where: str, params: list) -> list[dict]:
    """How the points MPs tabled fared, by the faction that tabled them, most
    points first. A point tabled across factions counts for each of them."""
    colors = _faction_colors(db)
    out: dict[str, dict] = {}
    for r in db.execute(f"""
            SELECT s.faction, p.committee_position AS code, COUNT(DISTINCT p.id) AS n
              FROM committee_report r
              JOIN committee_report_point p ON p.report_id = r.id
              JOIN committee_report_point_sponsor s ON s.point_id = p.id
             WHERE {where} AND s.faction IS NOT NULL
               AND p.committee_position IN ({_marks(VERDICTS)})
             GROUP BY s.faction COLLATE NOCASE, code""", [*params, *VERDICTS]):
        known = colors.get(r["faction"].casefold())
        row = out.setdefault((known or {}).get("label") or r["faction"], {
            "faction": known or {"id": None, "label": r["faction"], "color": None},
            "points": 0, **{v: 0 for v in VERDICTS}})
        row[r["code"]] += r["n"]
        row["points"] += r["n"]
    return sorted(out.values(), key=lambda x: (-x["points"], x["faction"]["label"]))


def _motion_urls(db: sqlite3.Connection, bill_ids: list[str]):
    """The PDFs of the bills' motions: a lookup from bill, motion number and point
    to the document's address, on the point's own page where the amendments' own
    reading (BILL-16) knows it."""
    docs = {(m["bill_id"], m["bill_number"]): m["text_url"] for m in db.execute(
        f"SELECT bill_id, bill_number, text_url FROM bill_motion "
        f"WHERE bill_id IN ({_marks(bill_ids)})", bill_ids)}
    try:
        pages = {(a["bill_id"], a["motion_number"], a["point"]): a["page"] for a in db.execute(
            f"""SELECT d.bill_id, d.motion_number, p.point, p.page FROM amendment_doc d
                  JOIN amendment_point p ON p.amendment_id = d.id
                 WHERE d.bill_id IN ({_marks(bill_ids)})""", bill_ids)}
    except sqlite3.OperationalError:            # a DB from before them (EXT-6)
        pages = {}
    return lambda bill, motion, point: _at_page(docs.get((bill, motion)),
                                                pages.get((bill, motion, point)))


def _changes(segments_json: str | None) -> list | None:
    """What a point inserts and deletes, spacing apart; None where its text could
    not be read (a scan)."""
    out = [[op, re.sub(r"\s+", "", text)] for op, text in json.loads(segments_json or "[]")
           if op != "eq" and text.strip()]
    return out or None


def _origins(db: sqlite3.Connection, rows: list[sqlite3.Row],
             filers: dict[int, set]) -> dict[int, list[tuple[int, bool]]]:
    """The MPs' points that a committee's own point came from, by its id:
    `(their point's id, whether the committee reworded it)`.

    A committee that backs an MP's amendment takes it over into the one it files
    to close the debate, and from there on it goes under the committee's name. Its
    report on the debate still has both: the MP's point and that the committee
    backed it. So a point of a committee's amendment is an MP's when the same
    committee backed theirs on the same provision with the very same change — or,
    failing that, upheld theirs "with changes". `filers` is the committees behind
    each point."""
    bills = sorted({p["bill_id"] for p in rows if filers.get(p["id"])})
    if not bills:
        return {}
    backed: dict[tuple, list] = {}
    for q in db.execute(f"""
            SELECT p.id, p.target, p.segments_json, p.committee_position AS code,
                   r.bill_id, r.committee_id
              FROM committee_report r JOIN committee_report_point p ON p.report_id = r.id
             WHERE r.bill_id IN ({_marks(bills)}) AND r.kind = 'debate'
               AND p.committee_position IN ('supported', 'modified') AND p.target IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM committee_report_point_sponsor s
                                WHERE s.point_id = p.id AND s.is_committee = 1)
             ORDER BY r.number_sort, p.ord""", bills):
        backed.setdefault((q["bill_id"], q["target"]), []).append(q)
    out: dict[int, list] = {}
    for p in rows:
        theirs = [q for q in backed.get((p["bill_id"], p["target"]), [])
                  if q["committee_id"] in filers.get(p["id"], ())]
        change = _changes(p["segments_json"]) if theirs else None
        if not change:
            continue
        same = [(q["id"], False) for q in theirs if _changes(q["segments_json"]) == change]
        out[p["id"]] = same or [(q["id"], True) for q in theirs if q["code"] == "modified"]
    return out


def _point_sponsors(db: sqlite3.Connection, ids: str) -> dict[int, list]:
    colors = _faction_colors(db)
    sponsors: dict[int, list] = {}
    for s in db.execute(f"SELECT * FROM committee_report_point_sponsor "
                        f"WHERE point_id IN {ids} ORDER BY point_id, ord"):
        faction = s["faction"]
        sponsors.setdefault(s["point_id"], []).append({
            "name": s["name"], "personId": s["person_id"],
            "committee": bool(s["is_committee"]), "committeeId": s["committee_id"],
            "faction": (colors.get(faction.casefold())
                        or {"id": None, "label": faction, "color": None}) if faction else None,
        })
    return sponsors


def _inlined(ids) -> str:
    """Point ids as an SQL list. They are the DB's own integers, and a report can
    hold a thousand — more than a statement may bind."""
    return "(" + ",".join(str(int(i)) for i in ids) + ")"


def report_points(db: sqlite3.Connection, where: str, params: tuple) -> list[dict]:
    """The amendment points matching a condition on `p` (the point) and `r` (its
    report), whole: who tabled each, what it changes and who said what to it, with
    the way back to the documents and, for a committee's point, to the MPs whose
    idea it was."""
    rows = db.execute(f"""
        SELECT p.*, r.bill_id, r.url, {SPLIT_POINT_SQL} AS split FROM committee_report_point p
          JOIN committee_report r ON r.id = p.report_id
         WHERE {where} ORDER BY r.number_sort, p.report_id, p.ord""", params).fetchall()
    if not rows:
        return []
    sponsors = _point_sponsors(db, _inlined(p["id"] for p in rows))
    origins = _origins(db, rows, {
        point: {s["committeeId"] for s in who if s["committeeId"]}
        for point, who in sponsors.items()})
    theirs = {q for found in origins.values() for q, _ in found}
    sponsors.update(_point_sponsors(db, _inlined(theirs)))
    url_of = _motion_urls(db, sorted({p["bill_id"] for p in rows}))
    refs: dict[int, list] = {}
    for r in db.execute(f"""
            SELECT f.*, r.bill_id FROM committee_report_point_ref f
              JOIN committee_report_point p ON p.id = f.point_id
              JOIN committee_report r ON r.id = p.report_id
             WHERE f.point_id IN {_inlined(theirs.union(p["id"] for p in rows))}
             ORDER BY f.point_id, f.ord"""):
        refs.setdefault(r["point_id"], []).append({
            "motion": r["motion_number"], "point": r["motion_point"],
            "url": url_of(r["bill_id"], r["motion_number"], r["motion_point"])})

    def loads(value, default):
        return json.loads(value) if value else default

    def came_from(point_id):
        """One entry per submitter: their point is in the report of each committee
        that judged it, and two of their points may have been drawn into one."""
        out: list[dict] = []
        for q, changed in origins.get(point_id, []):
            who = sponsors.get(q, [])
            entry = next((o for o in out if o["sponsors"] == who), None)
            if entry is None:
                entry = {"refs": [], "sponsors": who, "changed": changed}
                out.append(entry)
            entry["refs"] += [r for r in refs.get(q, []) if r not in entry["refs"]]
        return out

    return [{
        "reportId": p["report_id"],
        "ord": p["ord"], "point": p["point"], "target": p["target"], "kind": p["kind"],
        # The column is newer than the table (EXT-6).
        "url": _at_page(p["url"], p["page"] if "page" in p.keys() else None),
        "refs": refs.get(p["id"], []), "sponsors": sponsors.get(p["id"], []),
        "origins": came_from(p["id"]),
        "committee": p["committee_position"], "presenter": p["presenter_position"],
        "government": p["government_position"], "words": loads(p["other_json"], {}),
        "segments": loads(p["segments_json"], None),
        "notes": loads(p["notes_json"], []), "related": loads(p["related_json"], []),
        "split": bool(p["split"]),
    } for p in rows]


# The irományok this module reads, as the registry types them (the scraper's
# REPORT_TYPES).
_REPORT_TYPES = ("Bizottsági jelentés részletes vitáról", "Összegző jelentés")


def coverage(db: sqlite3.Connection, periods: list[int]) -> dict:
    """How much of the reports this DB has read, so that an empty list can be told
    from an unfinished one: they are fetched cycle by cycle, and a cycle's first
    reading may take several passes. `reportPeriods` are the cycles it holds any of;
    of those, `reportsFiled` counts what the irományok registry lists and
    `reportsRead` what was read."""
    out = {"reportPeriods": [], "reportsRead": 0, "reportsFiled": 0}
    if not periods or not tables_present(db):
        return out
    held = {r["period_number"]: r["n"] for r in db.execute(f"""
        SELECT period_number, SUM(error IS NULL) AS n FROM committee_report
         WHERE period_number IN ({_marks(periods)}) GROUP BY period_number""", periods)}
    if not held:
        return out
    unread = db.execute(f"""
        SELECT COUNT(DISTINCT m.iromany_id) FROM bill_motion m
          JOIN bill b ON b.id = m.bill_id
         WHERE b.period_number IN ({_marks(held)}) AND m.type IN ({_marks(_REPORT_TYPES)})
           AND m.text_url IS NOT NULL
           AND NOT EXISTS (SELECT 1 FROM committee_report r
                            WHERE r.id = m.iromany_id AND r.error IS NULL)""",
        [*held, *_REPORT_TYPES]).fetchone()[0]
    read = sum(held.values())
    return {"reportPeriods": sorted(held), "reportsRead": read, "reportsFiled": read + unread}


def split_reports(db: sqlite3.Connection, where: str, params: tuple) -> list[dict]:
    """The reports with a point turned down against the bill's own side, newest
    first, each with those points only."""
    if not tables_present(db):
        return []
    points: dict[str, list] = {}
    for p in report_points(db, f"{SPLIT_POINT_SQL} AND {where}", params):
        points.setdefault(p["reportId"], []).append(p)
    if not points:
        return []
    rows = db.execute(f"""{_SELECT} WHERE r.id IN ({_marks(points)})
        ORDER BY r.submitted_date DESC, r.number_sort DESC, r.id""", list(points)).fetchall()
    return [{**head, "items": points[head["id"]]} for head in _heads(db, rows)]


def _motion_outcomes(db: sqlite3.Connection, bill_id: str) -> dict[str, list]:
    """What became of each of a bill's motions in committee: for every motion
    number, the reports that judged it with how many of its points went which
    way."""
    out: dict[str, dict] = {}
    for r in db.execute("""
            SELECT f.motion_number, r.id, r.number, r.kind, r.committee_name,
                   COALESCE(p.committee_position, 'none') AS code,
                   COUNT(DISTINCT p.id) AS n
              FROM committee_report r
              JOIN committee_report_point p ON p.report_id = r.id
              JOIN committee_report_point_ref f ON f.point_id = p.id
             WHERE r.bill_id = ?
             GROUP BY f.motion_number, r.id, code
             ORDER BY r.number_sort""", (bill_id,)):
        row = out.setdefault(r["motion_number"], {}).setdefault(r["id"], {
            "reportId": r["id"], "number": r["number"], "kind": r["kind"],
            "committeeName": r["committee_name"], "points": 0, **{v: 0 for v in VERDICTS}})
        row["points"] += r["n"]
        if r["code"] in VERDICTS:
            row[r["code"]] += r["n"]
    return {number: list(rows.values()) for number, rows in out.items()}


@router.get("/reports")
def list_reports(
    db: sqlite3.Connection = Depends(get_db),
    period: Optional[List[int]] = Query(None),
    bill_id: Optional[str] = Query(None, max_length=64),
    committee_id: Optional[str] = Query(None, max_length=64),
    limit: int = Query(20, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """Committee reports on bills, newest first (§6F / BIZ-36).

    Each row says who reported, on which sitting, and how many amendment points
    it `supported`, upheld `modified` or `rejected`; the points themselves are
    `/reports/{id}`. `factions` tallies the MPs' own points of the whole
    selection by the faction that tabled them. With `bill_id`, `motions` gives
    each motion of the bill what the committees decided on it."""
    empty = {"total": 0, "limit": limit, "offset": offset, "items": [],
             "factions": [], "motions": {}}
    if not tables_present(db):
        return empty
    where, params = ["1=1"], []
    scope = period_sql(period, "r.period_number")
    if scope:
        where.append(scope)
    for column, value in (("r.bill_id", bill_id), ("r.committee_id", committee_id)):
        if value:
            where.append(f"{column} = ?")
            params.append(value)
    cond = " AND ".join(where)
    total = db.execute(f"SELECT COUNT(*) AS n FROM committee_report r WHERE {cond}",
                       params).fetchone()["n"]
    if not total:
        return empty
    rows = db.execute(f"""{_SELECT} WHERE {cond}
        ORDER BY r.submitted_date DESC, r.number_sort DESC, r.id LIMIT ? OFFSET ?""",
                      [*params, limit, offset]).fetchall()
    return {
        "total": total, "limit": limit, "offset": offset, "items": _heads(db, rows),
        "factions": cached_aggregate(
            "committee-report-factions", (period_key(period), bill_id, committee_id),
            lambda: _faction_tally(db, cond, params)),
        "motions": _motion_outcomes(db, bill_id) if bill_id else {},
    }


@router.get("/reports/{report_id}")
def get_report(report_id: str, db: sqlite3.Connection = Depends(get_db)):
    """One committee report whole: its cover, the committee's opinion, and every
    amendment point with who tabled it, what it changes (`segments`, null for a
    scanned report) and what the committee, the bill's submitter and the
    Government said to it. A position the report does not have is null.

    `url` opens the report's PDF on the point's page, a `refs` entry's `url` the
    amendment's own PDF. `origins`, for a point of a committee's amendment, are the
    MPs' points it was taken over from (`changed`: reworded by the committee)."""
    row = db.execute(f"{_SELECT} WHERE r.id = ?", (report_id,)).fetchone() \
        if tables_present(db) else None
    if not row or not period_in_scope(row["period_number"]):
        raise HTTPException(404, "Report not found")
    out = _heads(db, [row])[0]
    out["opinion"] = row["opinion"].split("\n\n") if row["opinion"] else []

    out["items"] = report_points(db, "p.report_id = ?", (report_id,))
    return out
