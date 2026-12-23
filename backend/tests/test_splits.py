"""Where the governing side did not vote as one (§4E / SPL): the arithmetic on
announced results, the three lists, and the marks on the pages they come from."""

from __future__ import annotations

import json
import sqlite3

import pytest

from app import splits
from app.config import Settings, settings
from app.vote_stats import PRESENCE_CHECK_MODE
from tests.conftest import _committee_minutes_registry, _votes_registry
from tests.test_committee_reports import _registry as _reports_registry

BALLOT = "Ki az, aki támogatja? (Szavazás.) "


# --- reading a result ----------------------------------------------------------

@pytest.mark.parametrize("text, totals", [
    ("Megállapítom, hogy a bizottság 11 igen szavazattal, 3 nem szavazat ellenében "
     "és 7 tartózkodás mellett támogatta.", (11, 3, 7)),
    ("Három igen, egy nem szavazattal, 5 tartózkodás mellett nem támogatta.", (3, 1, 5)),
    ("A bizottság 9 igen szavazattal, ellenszavazat nélkül támogatta.", (9, 0, 0)),
    ("Tizenkilenc igen, tíz ellenszavazat.", (19, 10, 0)),
])
def test_a_result_is_read_from_the_chairs_sentence(text, totals):
    [vote] = splits.announced(BALLOT + text)
    assert (vote["yes"], vote["no"], vote["abstain"]) == totals
    assert vote["text"] == text      # the sentence itself, no stage direction


def test_a_sentence_does_not_end_at_an_abbreviation_or_an_ordinal():
    text = "Megállapítom, hogy a 14. pontot dr. Teszt Elek javaslatára 4 igen, 3 nem " \
           "mellett támogatta a T/404. számú javaslatról."
    [vote] = splits.announced(f"Köszönöm. {BALLOT}{text} Következik a 15. pont.")
    assert vote["text"] == text


def test_only_a_ballot_taken_in_the_same_speech_gives_a_result():
    # Recalled from an earlier sitting, and announced before anybody voted.
    assert splits.announced("A múlt héten 4 igen, 3 nem mellett döntöttünk.") == []
    assert splits.announced("4 igen, 3 nem volt akkor. " + BALLOT + "Köszönöm.") == []
    assert splits.announced("") == splits.announced(None) == []


def test_a_corrected_result_replaces_the_first_one():
    votes = splits.announced(BALLOT + "4 igen, 3 nem. Bocsánat, 7 igen, 0 nem.")
    assert [(v["yes"], v["no"]) for v in votes] == [(7, 0)]


# --- the proof -------------------------------------------------------------------

@pytest.mark.parametrize("totals, others, dissent", [
    ((11, 3, 7), 7, 3),     # ten votes off the majority, seven people to cast them
    ((4, 0, 4), 0, 4),      # nobody but the governing side in the room
    ((8, 5, 0), 5, 0),      # exactly the opposition
    ((8, 5, 0), 9, 0),      # some of the opposition did not vote
    ((9, 0, 0), 0, 0),
])
def test_forced_dissent_counts_only_what_the_others_cannot_explain(totals, others, dissent):
    assert splits.forced_dissent(*totals, others) == dissent


def _divided(*texts, governing=8, others=0):
    return splits.split_votes(enumerate(texts), governing, others)


def test_a_divided_vote_is_found_with_its_figures():
    [vote] = _divided("Köszöntöm.", BALLOT + "Megállapítom: 4 igen, 4 tartózkodás.")
    assert (vote["ord"], vote["yes"], vote["no"], vote["abstain"]) == (1, 4, 0, 4)
    assert (vote["dissent"], vote["governing"], vote["others"]) == (4, 8, 0)


@pytest.mark.parametrize("text, room", [
    # One vote off could be a miscounted hand.
    ("7 igen, 1 tartózkodás.", (8, 0)),
    # More votes than members: the attendance list is short and proves nothing.
    ("6 igen, 4 nem.", (8, 0)),
    # The committee's own housekeeping.
    ("A bizottság 5 igen, 3 tartózkodás mellett előadónak jelölte.", (8, 0)),
    # No governing member on record in the room.
    ("4 igen, 4 nem.", (0, 8)),
])
def test_what_proves_nothing_is_left_out(text, room):
    assert _divided(BALLOT + text, governing=room[0], others=room[1]) == []


def test_a_ballot_taken_again_has_no_first_result():
    first = BALLOT + "4 igen, 4 nem."
    assert _divided(first, "Kérem, ismételjük meg a szavazást.") == []
    # Asked for in the same breath, too, but not by a sitting's later business.
    assert _divided(first + " Szavazzunk újra!") == []
    later = ["…"] * splits._REDO_WITHIN + ["Szavazzunk újra!"]
    assert len(_divided(first, *later)) == 1


# --- the lists -------------------------------------------------------------------

@pytest.fixture
def data_dir(data_dir):
    """Sitting ules-1 has five Fidesz members (the fixture's governing group) and two
    others, and votes 3–2–2 on T/100. In the plenary's v-1 ten of fifty Fidesz votes
    went off the rest. The report turned down a point the Government agreed to."""
    processed = data_dir / "processed"

    minutes = _committee_minutes_registry()
    sitting = minutes["data"][0]
    sitting["participants"]["present"] += [
        {"name": f"Teszt {n}", "faction": "Fidesz", "role": None}
        for n in ("Aladár", "Berta", "Cecil", "Dóra")]
    sitting["speeches"][1]["text"] = (
        BALLOT + "Megállapítom, hogy 3 igen, 2 nem és 2 tartózkodás mellett támogatta.")
    (processed / "committee-minutes-43.json").write_text(json.dumps(minutes))

    votes = _votes_registry()
    first = votes["data"][0]
    first["detail"]["factionStats"] = [
        {"factionName": "Fidesz", "factionId": 7, "againstFaction": "0 fő", "total": 55,
         "yes": 40, "no": 2, "abstain": 8, "absent": 5, "notVoting": 0},
        # An opposition group's split is no matter of the governing side's.
        {"factionName": "TISZA", "factionId": None, "againstFaction": "0 fő", "total": 40,
         "yes": 20, "no": 20, "abstain": 0, "absent": 0, "notVoting": 0}]
    # The same tally on a quorum check says nothing.
    votes["data"].append({**json.loads(json.dumps(first)), "voteId": "v-3",
                          "votingMode": PRESENCE_CHECK_MODE, "subjects": []})
    (processed / "votes-43.json").write_text(json.dumps(votes))

    # A sitting that left a report but no minutes.
    committees = json.loads((processed / "committees-43.json").read_text())
    committees["meetings"].append({
        "meetingId": "ules-3", "committeeId": "biz-1",
        "committeeName": "Költségvetési Bizottság", "number": 3,
        "numberInYear": "3/2026", "datetime": "2026-05-12T08:00:00Z",
        "kind": "nyilvános", "quorum": "Határozatképes", "durationS": 3600,
        "minutesUrl": None})
    (processed / "committees-43.json").write_text(json.dumps(committees))

    reports = _reports_registry()
    reports["data"][0]["points"][0]["positions"]["government"] = {"code": "agrees"}
    (processed / "committee-reports-43.json").write_text(json.dumps(reports))
    return data_dir


def _get(client, path, **params):
    r = client.get(f"/api/v1/{path}", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_committee_votes_are_listed_with_their_subject(client):
    out = _get(client, "committees/splits", period=43)
    assert (out["periods"], out["heads"]) == ([43], splits.COMMITTEE_HEADS)
    [vote] = out["votes"]
    assert (vote["yes"], vote["no"], vote["abstain"]) == (3, 2, 2)
    # The chair is listed as present too, and has one vote.
    assert (vote["governing"], vote["others"], vote["dissent"]) == (5, 2, 2)
    assert (vote["meetingId"], vote["ord"], vote["heldOn"]) == ("ules-1", 1, "2026-06-10")
    assert (vote["billId"], vote["billNumber"]) == ("bill-uuid-1", "T/100")


def test_unnamed_proxies_are_counted_line_by_line(db_path, client):
    """Two lines saying only "nemzetiségi szószólónak" are two people: taking them
    for one would find a split that the numbers do not force."""
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE committee_minutes_person SET faction_name = NULL, "
                   "name = 'nemzetiségi szószólónak' "
                   "WHERE meeting_id = 'ules-1' AND name IN ('Teszt Dóra', 'Teszt Cecil')")
    assert _get(client, "committees/splits")["votes"] == []


def test_reports_are_listed_with_the_points_turned_down(client):
    out = _get(client, "committees/splits", period=43)
    assert out["reportPeriods"] == [43]
    [report] = out["reports"]
    assert (report["number"], report["split"]) == ("100/7", 1)
    assert [(p["point"], p["split"]) for p in report["items"]] == [("1", True)]


def test_the_submitters_word_counts_only_for_the_governing_sides_bills(db_path, client):
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE committee_report_point SET government_position = 'absent', "
                   "presenter_position = 'agrees' WHERE committee_position = 'rejected'")
    assert len(_get(client, "committees/splits", bill_id="bill-uuid-1")["reports"]) == 1
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE bill_sponsor SET faction_id = NULL, label = 'Nagy Anna (TISZA)' "
                   "WHERE bill_id = 'bill-uuid-1'")
    assert _get(client, "committees/splits", bill_id="bill-uuid-1")["reports"] == []


def test_reports_not_read_are_told_from_none_found(db_path, client):
    with sqlite3.connect(db_path) as db:
        db.execute("DELETE FROM committee_report")
    out = _get(client, "committees/splits")
    assert (out["periods"], out["reportPeriods"], out["reports"]) == ([43], [], [])
    assert (out["reportsRead"], out["reportsFiled"]) == (0, 0)


def test_an_unfinished_reading_says_how_far_it_got(db_path, client):
    """A cycle's first reading can take more than one pass: "none" would then speak
    for reports nobody has read. One that failed is not read either."""
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE bill_motion SET type = 'Összegző jelentés', text_url = 'https://x/1.pdf' "
                   "WHERE bill_id = 'bill-uuid-1'")
        db.execute("UPDATE bill_motion SET iromany_id = 'rep-1' WHERE iromany_id = 'mot-1'")
    out = _get(client, "committees/splits", period=43)
    # Read: rep-1 and rep-2. Not read: the other motion, and rep-3, which only
    # another bill's registry entry would list.
    assert (out["reportsRead"], out["reportsFiled"]) == (2, 3)


def test_a_bill_gets_only_its_own(client):
    own = _get(client, "committees/splits", bill_id="bill-uuid-1")
    assert (len(own["votes"]), len(own["reports"])) == (1, 1)
    for other in ("bill-uuid-2", "nincs-ilyen"):
        out = _get(client, "committees/splits", bill_id=other)
        assert (out["votes"], out["reports"]) == ([], [])


def test_plenary_votes_that_divided_a_governing_group(client):
    out = _get(client, "votes/splits", period=43)
    assert (out["share"], out["heads"]) == (splits.PLENARY_SHARE, splits.PLENARY_HEADS)
    [vote] = out["votes"]
    assert vote["id"] == "v-1" and vote["subjects"][0]["bill_id"] == "bill-uuid-1"
    [group] = vote["governing_split"]
    assert (group["name"], group["against"], group["share"]) == ("Fidesz", 10, 0.2)
    assert (group["yes"], group["no"], group["abstain"]) == (40, 2, 8)


@pytest.mark.parametrize("yes, no, listed", [
    (45, 5, True), (46, 4, False),      # five heads at least…
    (95, 5, False), (90, 10, True),     # …and a tenth of the votes
])
def test_the_plenary_threshold_wants_heads_and_share(db_path, client, yes, no, listed):
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE vote_faction_stat SET yes = ?, no = ?, abstain = 0 "
                   "WHERE vote_id = 'v-1' AND faction_name = 'Fidesz'", (yes, no))
    assert bool(_get(client, "votes/splits")["votes"]) is listed


def test_no_known_governing_side_means_no_list(db_path, client):
    """A cycle the committee registry does not cover: `periods` is empty, which the
    page says, rather than claiming a side that was always united."""
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE committee_member SET governing = 0")
    committee, plenary = _get(client, "committees/splits"), _get(client, "votes/splits")
    assert committee["periods"] == committee["votes"] == committee["reports"] == []
    assert committee["reportPeriods"] == []
    assert plenary["periods"] == plenary["votes"] == []


def test_a_db_without_the_committee_tables_still_answers(db_path, client):
    with sqlite3.connect(db_path) as db:
        db.execute("PRAGMA foreign_keys = OFF")
        for table in ("committee_report_point", "committee_report", "committee_speech",
                      "committee_member"):
            db.execute(f"DROP TABLE {table}")
    assert _get(client, "votes/splits")["votes"] == []
    assert _get(client, "committees/splits")["periods"] == []
    assert _get(client, "votes/v-1")["governing_split"] == []


# --- the marks -------------------------------------------------------------------

def test_the_pages_carry_the_mark(client):
    sitting = _get(client, "committees/meetings/ules-1/minutes")
    assert [(v["ord"], v["dissent"]) for v in sitting["splits"]] == [(1, 2)]

    assert _get(client, "votes/v-1")["governing_split"][0]["name"] == "Fidesz"
    assert _get(client, "votes/v-3")["governing_split"] == []
    marked = {v["id"]: bool(v["governing_split"]) for v in _get(client, "votes")["votes"]}
    assert marked["v-1"] and not marked["v-2"] and not marked["v-3"]

    [vote] = _get(client, "bills/bill-uuid-1")["votes"]
    assert vote["governing_split"][0]["against"] == 10

    report = _get(client, "committees/reports/rep-1")
    assert report["split"] == 1
    assert [p["split"] for p in report["items"]] == [True, False]


def test_a_sitting_without_minutes_has_the_same_shape(client):
    assert _get(client, "committees/meetings/ules-3/minutes")["splits"] == []


# --- the operator's switch (SPL-7) -------------------------------------------------

def test_the_feature_can_be_taken_off_the_site(client, monkeypatch):
    """The SPA is told to hide it; the lists behind it keep answering."""
    assert _get(client, "meta")["features"]["government_splits"] is True
    monkeypatch.setattr(settings, "splits_ui", False)
    assert _get(client, "meta")["features"]["government_splits"] is False
    assert _get(client, "committees/splits")["reports"]
    assert _get(client, "votes/splits")["votes"]


@pytest.mark.parametrize("value, shown", [
    (None, True), ("", True), ("1", True), ("0", False), ("off", False), ("False", False)])
def test_the_switch_is_on_unless_turned_off(monkeypatch, value, shown):
    if value is None:
        monkeypatch.delenv("PARLAMONITOR_SPLITS_UI", raising=False)
    else:
        monkeypatch.setenv("PARLAMONITOR_SPLITS_UI", value)
    assert Settings().splits_ui is shown
