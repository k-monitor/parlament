"""The committees' reports on bills (§6F / BIZ-36): the loader's tables, the
joins made when served — bill by id, sitting by body and day — and the API."""

from __future__ import annotations

import json
import os
import sqlite3

import pytest

from app import loader
from app.modules.committees import reports
from tests.test_og import og_client  # noqa: F401 — the share-card app


def _registry():
    """Two reports on T/100: the detailed debate's, made on the sitting of
    2026-05-12 (which left no minutes), and a scanned summary one of a body this
    DB does not hold."""
    mps = [{"name": "Dr. Kovács Béla", "faction": "Fidesz", "personID": "k001"},
           {"name": "Idegen Ödön", "faction": "KDNP", "personID": "x999"}]
    return {"meta": {"cycle": 43, "source": "parlament-hu-bizottsagi-jelentes"}, "data": [
        {"reportId": "rep-1", "billId": "bill-uuid-1", "billNumber": "T/100",
         "number": "100/7", "numberSort": 100007, "kind": "debate",
         "committeeId": "biz-1", "committeeName": "Költségvetési Bizottság",
         "submittedDate": "2026-05-12T12:00:00Z",
         "url": "https://www.parlament.hu/irom43/00100/00100-0007.pdf",
         "role": "Kijelölt bizottság", "roleRef": "32. § (1) bekezdés",
         "filedBy": {"name": "Kovács Béla", "role": "elnök"},
         "sittingDates": ["2026-05-12"], "closedOn": "2026-05-12",
         "ownProposal": False, "proposalNote": None, "ownMotion": True,
         "overreaching": False, "noAmendments": False, "noPosition": False,
         "opinion": "Első bekezdés.\n\nMásodik bekezdés.", "minority": True,
         "minorityPage": 5, "scan": False, "unread": 0,
         "points": [
             {"n": "1", "refs": [["T/100/3", "1"]], "submitters": mps,
              "target": "2. §", "kind": "módosítás", "related": ["2"],
              "segments": [["eq", "a határidő "], ["del", "harminc"], ["ins", "hatvan"]],
              "positions": {"committee": {"code": "rejected"},
                            "presenter": {"code": "disagrees"},
                            "government": {"code": "absent"}}},
             {"n": "2", "refs": [["T/100/3", "2"]], "submitters": mps[:1],
              "target": "3. §", "kind": "elhagyás", "notes": ["Megjegyzés"],
              "segments": [["del", "3. §"]],
              "positions": {"committee": {"code": "supported"},
                            "presenter": {"code": "other", "text": "tartózkodik"}}}]},
        {"reportId": "rep-2", "billId": "bill-uuid-1", "billNumber": "T/100",
         "number": "100/9", "numberSort": 100009, "kind": "summary",
         "committeeId": "biz-tab", "committeeName": "Törvényalkotási Bizottság",
         "submittedDate": "2026-05-20T12:00:00Z", "url": "https://x/9.pdf",
         "sittingDates": ["2026-05-20"], "scan": True, "unread": 3,
         "points": [
             {"n": "1", "refs": [["T/100/8", "1"]],
              "submitters": [{"name": "Költségvetési Bizottság", "committee": True,
                              "committeeId": "biz-1"}],
              "target": None, "kind": "módosítás",
              "positions": {"committee": {"code": "modified"}}}]},
        {"reportId": "rep-3", "billId": "bill-elsewhere", "billNumber": "T/999",
         "number": "999/2", "numberSort": 999002, "kind": "debate",
         "committeeId": "biz-1", "committeeName": "Költségvetési Bizottság",
         "submittedDate": "2026-05-01T12:00:00Z", "url": "https://x/2.pdf",
         "error": "HTTP 404"},
    ]}


def _write(data_dir, registry):
    (data_dir / "processed" / "committee-reports-43.json").write_text(
        json.dumps(registry, ensure_ascii=False))


@pytest.fixture
def data_dir(data_dir):
    committees = data_dir / "processed" / "committees-43.json"
    reg = json.loads(committees.read_text())
    # Called for midnight, so the registry's UTC instant is of the day before.
    reg["meetings"].append({
        "meetingId": "ules-3", "committeeId": "biz-1",
        "committeeName": "Költségvetési Bizottság", "number": 3,
        "numberInYear": "3/2026", "datetime": "2026-05-11T22:00:00Z",
        "kind": "nyilvános", "quorum": "Határozatképes", "durationS": 3600,
        "minutesUrl": None})
    committees.write_text(json.dumps(reg, ensure_ascii=False))
    _write(data_dir, _registry())
    return data_dir


def _get(client, path, **params):
    r = client.get(f"/api/v1/committees/{path}", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_a_bills_reports_newest_first(client):
    out = _get(client, "reports", bill_id="bill-uuid-1")
    assert [r["number"] for r in out["items"]] == ["100/9", "100/7"]
    head = out["items"][1]
    assert (head["points"], head["supported"], head["modified"], head["rejected"]) == (2, 1, 0, 1)
    assert head["held"] is True and head["billTitle"]
    assert head["ownProposal"] is False and head["ownMotion"] is True
    assert head["hasOpinion"] is True and "opinion" not in head
    assert head["minorityUrl"].endswith("00100-0007.pdf#page=5")
    scan = out["items"][0]
    assert scan["scan"] is True and scan["unread"] == 3
    # A statement the report does not make is not a "no".
    assert scan["ownProposal"] is None


def test_the_sitting_is_found_by_body_and_local_day(client):
    items = {r["id"]: r for r in _get(client, "reports", bill_id="bill-uuid-1")["items"]}
    assert items["rep-1"]["sittings"] == [{"day": "2026-05-12", "meetingId": "ules-3"}]
    assert items["rep-2"]["sittings"] == [{"day": "2026-05-20", "meetingId": None}]


def test_what_became_of_each_motion(client):
    motions = _get(client, "reports", bill_id="bill-uuid-1")["motions"]
    assert set(motions) == {"T/100/3", "T/100/8"}
    [seen] = motions["T/100/3"]
    assert (seen["reportId"], seen["points"], seen["supported"], seen["rejected"]) == (
        "rep-1", 2, 1, 1)
    # Per bill only: over a committee's whole list it would be the whole table.
    assert _get(client, "reports", committee_id="biz-1")["motions"] == {}


def test_a_committees_reports_and_how_each_faction_fared(client):
    out = _get(client, "reports", committee_id="biz-1")
    assert [r["id"] for r in out["items"]] == ["rep-1", "rep-3"]
    assert out["items"][1]["error"] == "HTTP 404" and out["items"][1]["held"] is False
    tally = {f["faction"]["label"]: f for f in out["factions"]}
    # A point two factions tabled together counts for both.
    assert (tally["Fidesz"]["supported"], tally["Fidesz"]["rejected"]) == (1, 1)
    assert (tally["KDNP"]["points"], tally["KDNP"]["rejected"]) == (1, 1)
    assert tally["Fidesz"]["faction"]["color"]
    assert _get(client, "biz-1")["counts"]["reports"] == 2


def test_paging_does_not_change_the_tally(client):
    out = _get(client, "reports", committee_id="biz-1", limit=1, offset=1)
    assert [r["id"] for r in out["items"]] == ["rep-3"] and out["total"] == 2
    assert out["factions"]


def test_one_report_point_by_point(client):
    out = _get(client, "reports/rep-1")
    assert out["opinion"] == ["Első bekezdés.", "Második bekezdés."]
    first, second = out["items"]
    assert first["refs"] == [{"motion": "T/100/3", "point": "1",
                              "url": "https://www.parlament.hu/irom43/00100/00100-0003.pdf"}]
    assert first["origins"] == []                                 # an MP's own point
    assert [(s["name"], s["personId"]) for s in first["sponsors"]] == [
        ("Dr. Kovács Béla", "k001"), ("Idegen Ödön", None)]       # nobody we hold (SCR-5)
    assert (first["committee"], first["presenter"], first["government"]) == (
        "rejected", "disagrees", "absent")
    assert first["segments"][1] == ["del", "harminc"] and first["related"] == ["2"]
    assert second["government"] is None
    assert second["presenter"] == "other" and second["words"] == {"presenter": "tartózkodik"}
    scanned = _get(client, "reports/rep-2")["items"][0]
    assert scanned["segments"] is None
    assert scanned["sponsors"][0] == {"name": "Költségvetési Bizottság", "personId": None,
                                      "committee": True, "committeeId": "biz-1", "faction": None}
    assert client.get("/api/v1/committees/reports/nope").status_code == 404


def _with_the_committees_own(change=("hatvan", "supported"), **own):
    """The registry with rep-1's committee having backed (or reworded) the MPs'
    first point, and a summary report on the committee's own amendment."""
    reg = _registry()
    ins, code = change
    first, second = reg["data"][0]["points"]
    first["positions"]["committee"]["code"] = code
    first.update(page=3)
    reg["data"][1].update(scan=False, points=[{
        **json.loads(json.dumps(first)), "n": "7", "page": 9, "refs": [["100/8", "1"]],
        "submitters": [{"name": "Költségvetési Bizottság", "committee": True,
                        "committeeId": "biz-1"}],
        # The same words, broken into other lines.
        "segments": [["eq", "a határidő\n"], ["del", "harminc "], ["ins", ins]],
        "positions": {"committee": {"code": "rejected"}}, **own}])
    return reg


@pytest.mark.parametrize("own, names, changed", [
    ({}, ["Dr. Kovács Béla", "Idegen Ödön"], False),
    # Another provision, or another committee's amendment: not known to be theirs.
    ({"target": "4. §"}, None, None),
    ({"submitters": [{"name": "Másik Bizottság", "committee": True, "committeeId": "biz-9"}]},
     None, None),
    # Another change on the same provision counts only if the committee says it
    # upheld the MPs' "with changes".
    ({"change": ("ötven", "supported")}, None, None),
    ({"change": ("ötven", "modified")}, ["Dr. Kovács Béla", "Idegen Ödön"], True),
    # What they never backed did not become theirs, and a scan cannot be compared.
    ({"change": ("hatvan", "rejected")}, None, None),
    ({"segments": None}, None, None),
])
def test_a_committees_point_leads_back_to_the_mp(conn, own, names, changed):
    loader.load_committee_reports(conn, _with_the_committees_own(**own))
    [p] = reports.report_points(conn, "p.report_id = ?", ("rep-2",))
    if names is None:
        assert p["origins"] == []
        return
    [origin] = p["origins"]
    assert [s["name"] for s in origin["sponsors"]] == names and origin["changed"] is changed
    assert origin["sponsors"][0]["personId"] == "k001"
    assert [r["motion"] for r in origin["refs"]] == ["T/100/3"]
    # Whose the point is on paper stays what the report says.
    assert [s["committeeId"] for s in p["sponsors"]] == ["biz-1"]


def test_an_mp_is_named_once_for_a_point(conn):
    """Though two committees judged theirs, and two of theirs went into it."""
    reg = _with_the_committees_own()
    again = json.loads(json.dumps(reg["data"][0]))
    again.update(reportId="rep-1b", number="100/6", numberSort=100006, committeeId="biz-2")
    reg["data"].append(again)
    reg["data"][1]["points"][0]["submitters"].append(
        {"name": "Másik Bizottság", "committee": True, "committeeId": "biz-2"})
    loader.load_committee_reports(conn, reg)
    [p] = reports.report_points(conn, "p.report_id = ?", ("rep-2",))
    assert [len(o["refs"]) for o in p["origins"]] == [1]
    reg = _with_the_committees_own(change=("ötven", "modified"))
    reg["data"][0]["points"][1].update(target="2. §", submitters=reg["data"][0]["points"][0][
        "submitters"], positions={"committee": {"code": "modified"}})
    loader.load_committee_reports(conn, reg)
    [p] = reports.report_points(conn, "p.report_id = ?", ("rep-2",))
    assert [[r["point"] for r in o["refs"]] for o in p["origins"]] == [["1", "2"]]


def test_a_point_opens_its_documents_on_its_page(conn):
    loader.load_committee_reports(conn, _with_the_committees_own())
    pdf = "https://www.parlament.hu/irom43/00100/00100-0008.pdf"
    conn.execute("INSERT INTO bill_motion(bill_id, bill_number, text_url) "
                 "VALUES ('bill-uuid-1', '100/8', ?)", (pdf,))

    def point():
        [p] = reports.report_points(conn, "p.report_id = ?", ("rep-2",))
        return p
    assert point()["url"] == "https://x/9.pdf#page=9"
    assert point()["refs"][0]["url"] == pdf                       # its page not known yet
    loader.load_law_changes(conn, {"meta": {"cycle": 43}, "data": [{
        "billId": "bill-uuid-1", "amendments": [{
            "number": "100/8", "type": "Módosító javaslat", "url": pdf,
            "points": [{"n": "1", "target": "2. §", "page": 4, "segments": []}]}]}]})
    assert point()["refs"][0]["url"] == pdf + "#page=4"
    # A DB loaded before the pages were kept, and one before the amendments.
    conn.execute("ALTER TABLE committee_report_point DROP COLUMN page")
    conn.execute("DROP TABLE amendment_point")
    assert point()["url"] == "https://x/9.pdf" and point()["refs"][0]["url"] == pdf
    loader.load_committee_reports(conn, _with_the_committees_own())
    assert point()["url"] == "https://x/9.pdf#page=9"


def test_a_sitting_opens_on_its_reports_alone(client):
    """No minutes, no recording: the report is filed the same day and is what
    there is to show for the sitting."""
    sitting = _get(client, "meetings/ules-3/minutes")
    assert sitting["hasMinutes"] is False and sitting["videos"] == []
    assert [r["id"] for r in sitting["reports"]] == ["rep-1"]
    # A sitting with minutes simply has none.
    assert _get(client, "meetings/ules-1/minutes")["reports"] == []


def test_the_share_card_of_a_sitting_with_only_reports(og_client):
    """The page exists, so a crawler and a link preview are not told 404 — nor
    promised a jegyzőkönyv nobody has published."""
    r = og_client.get("/representatives/committees/meetings/ules-3")
    assert r.status_code == 200
    assert "Költségvetési Bizottság – ülés" in r.text
    assert "ülésének jelentései: 1 jelentés törvényjavaslatról" in r.text
    assert "A bizottság jelentései" in r.text and "/bills/bill-uuid-1" in r.text
    assert "nem támogatott" in r.text
    assert "jegyzőkönyv" not in r.text.lower()


def test_the_meeting_lists_count_them(client):
    rows = {m["id"]: m for m in _get(client, "biz-1/meetings")["items"]}
    assert rows["ules-3"]["reports"] == 1 and rows["ules-1"]["reports"] == 0
    listed = {m["id"]: m for m in _get(client, "meetings", available=True)["meetings"]}
    assert listed["ules-3"]["reports"] == 1


def test_reload_replaces_and_survives_the_parents_reload(conn):
    held = conn.execute("SELECT COUNT(*) FROM committee_report_point").fetchone()[0]
    loader.load_committee_reports(conn, _registry())
    assert conn.execute("SELECT COUNT(*) FROM committee_report_point").fetchone()[0] == held
    one = _registry()
    one["data"] = one["data"][:1]
    loader.load_committee_reports(conn, one)
    for table, n in (("committee_report", 1), ("committee_report_point", 2),
                     ("committee_report_point_ref", 2), ("committee_report_day", 1),
                     ("committee_report_point_sponsor", 3)):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == n, table


def test_incremental_update_lands_on_a_db_built_before_the_reports(data_dir, db_path):
    """Neither the missing tables nor a reload of the bills and committees the
    reports point at may stop an `--update` (the FK trap)."""
    tables = ("committee_report_point_sponsor", "committee_report_point_ref",
              "committee_report_point", "committee_report_day", "committee_report")
    with sqlite3.connect(db_path) as c:
        for t in tables:
            c.execute(f"DROP TABLE {t}")
        c.execute("DELETE FROM load_state WHERE name = 'committee-reports-43.json'")
    c.close()
    assert loader.update_database(data_dir, db_path, skip_wordcloud=True) is True

    def count():
        db = sqlite3.connect(db_path)
        try:
            return db.execute("SELECT COUNT(*) FROM committee_report").fetchone()[0]
        finally:
            db.close()

    assert count() == 3
    for name in ("bills-43.json", "committees-43.json"):
        f = data_dir / "processed" / name
        os.utime(f, (f.stat().st_atime, f.stat().st_mtime + 10))
    assert loader.update_database(data_dir, db_path, skip_wordcloud=True) is True
    assert count() == 3


def test_a_db_without_the_tables_serves_the_rest(client, db_path):
    with sqlite3.connect(db_path) as c:
        c.execute("DROP TABLE committee_report_point_sponsor")
    c.close()
    assert _get(client, "reports", bill_id="bill-uuid-1")["total"] == 0
    assert _get(client, "biz-1")["counts"]["reports"] == 0
    assert _get(client, "biz-1/meetings")["items"][0]["reports"] == 0
    assert client.get("/api/v1/committees/meetings/ules-3/minutes").status_code == 404
