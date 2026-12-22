"""Committees module (§6F): the loader's tables and the API over them.

Covers the two things the domain gets wrong most easily — that a committee's
membership comes from two sources that must be merged rather than concatenated,
and that an iromány reference resolves to a held bill only when we hold it.
"""

from __future__ import annotations


def test_bodies_loaded_with_parent_link(conn):
    rows = {r["id"]: r for r in conn.execute("SELECT * FROM committee")}
    assert set(rows) == {"biz-1", "biz-1a"}
    assert rows["biz-1"]["parent_id"] is None
    assert rows["biz-1"]["kind"] == "állandó"
    assert rows["biz-1"]["standing_code"] == "KTB"
    # A subcommittee is just a committee with a parent — same table, no kind.
    assert rows["biz-1a"]["parent_id"] == "biz-1"
    assert rows["biz-1a"]["kind"] is None
    # Upstream's own aggregates ride along on the body.
    assert (rows["biz-1"]["meetings"], rows["biz-1"]["total_minutes"]) == (4, 300)


def test_member_person_link_resolves_only_for_known_people(conn):
    seats = {r["name"]: r for r in conn.execute(
        "SELECT * FROM committee_member WHERE committee_id = 'biz-1'")}
    assert seats["Kovács Béla"]["person_id"] == "k001"
    assert seats["Kovács Béla"]["faction_id"] is not None       # shared faction
    # Not in the roster: the seat keeps its label and links nowhere (SCR-5).
    assert seats["Külső Elek"]["person_id"] is None


def test_committee_list_hides_subcommittees_by_default(client):
    r = client.get("/api/v1/committees", params={"period": 43})
    assert r.status_code == 200
    body = r.json()
    assert body["tablesReady"] is True
    assert [c["name"] for c in body["items"]] == ["Költségvetési Bizottság"]
    assert body["items"][0]["memberCount"] == 2
    assert body["items"][0]["chairs"] == [
        {"personId": "k001", "name": "Kovács Béla", "faction": "Fidesz"}]
    assert body["kinds"] == [{"kind": "állandó", "count": 1}]

    both = client.get("/api/v1/committees",
                      params={"period": 43, "include_subcommittees": True}).json()
    names = {c["name"]: c for c in both["items"]}
    assert set(names) == {"Költségvetési Bizottság", "Ellenőrző Albizottság"}
    assert names["Ellenőrző Albizottság"]["parentId"] == "biz-1"
    assert names["Ellenőrző Albizottság"]["isSubcommittee"] is True


def test_committee_list_filters(client):
    assert client.get("/api/v1/committees",
                      params={"q": "költség"}).json()["total"] == 1
    assert client.get("/api/v1/committees",
                      params={"q": "nincs ilyen"}).json()["total"] == 0
    assert client.get("/api/v1/committees",
                      params={"kind": "állandó"}).json()["total"] == 1
    assert client.get("/api/v1/committees",
                      params={"kind": "vizsgáló"}).json()["total"] == 0
    assert client.get("/api/v1/committees", params={"kind": "nope"}).status_code == 400
    assert client.get("/api/v1/committees", params={"sort": "nope"}).status_code == 400


def test_committee_sheet_separates_current_and_former_members(client):
    r = client.get("/api/v1/committees/biz-1")
    assert r.status_code == 200
    c = r.json()
    assert c["name"] == "Költségvetési Bizottság"
    # The parlament.hu adatlap link; null only because "biz-1" is a placeholder.
    assert "parlamentUrl" in c and c["parlamentUrl"] is None
    # Roster in seniority order, chair first.
    assert [(m["role"], m["name"]) for m in c["members"]] == [
        ("chair", "Kovács Béla"), ("member", "Külső Elek")]
    # Nagy Anna's seat ended and she is on no current roster, so she is a former
    # member — the case a snapshot alone cannot report.
    assert [(f["name"], f["reason"]) for f in c["formerMembers"]] == [
        ("Nagy Anna", "lemondott")]
    assert [s["name"] for s in c["subcommittees"]] == ["Ellenőrző Albizottság"]
    assert c["counts"] == {"meetings": 2, "minutes": 1, "discussed": 2, "tabled": 1,
                           "reports": 0}


def test_the_roster_carries_the_portrait_the_person_row_holds(conn, client):
    """The roster is drawn as faces, so a seat that resolved to a person carries
    that person's portrait — the same `person.photo_uri` the minutes' speaker
    list takes. A seat that resolved to nobody (SCR-5) carries none and the
    page falls back to its placeholder."""
    conn.execute("UPDATE person SET photo_uri = '/media/photos/k001.jpg' "
                 "WHERE person_id = 'k001'")
    conn.execute("UPDATE person SET photo_uri = '/media/photos/n002.jpg' "
                 "WHERE person_id = 'n002'")
    conn.commit()
    c = client.get("/api/v1/committees/biz-1").json()
    assert {m["name"]: m["photoUri"] for m in c["members"]} == {
        "Kovács Béla": "/media/photos/k001.jpg", "Külső Elek": None}
    # A former member is a person too: the block that dates their departure
    # shows them the same way.
    assert [f["photoUri"] for f in c["formerMembers"]] == \
        ["/media/photos/n002.jpg"]


def test_an_officers_two_terms_are_one_seat(client):
    """Upstream records a chair twice — a `membership` span carrying no title
    (so it reads as plain "member") and an `office` span. Keyed by role those
    come back as two seats on one committee, one of them a past "member" the
    person never stopped being."""
    items = client.get("/api/v1/committees/representative/k001").json()["items"]
    assert [i["committeeId"] for i in items] == ["biz-1", "biz-1a"]
    seat = items[0]
    # The office term describes the seat; the membership term dates it.
    assert (seat["role"], seat["roleLabel"]) == ("chair", "elnök")
    assert seat["dateStart"] == "2026-05-09T12:00:00Z"


def test_a_resigned_chairmanship_does_not_relabel_the_whole_seat(conn, client):
    """An MP who gave up the chair but stayed a member left as a member.
    Labelling the seat "elnök" for its whole span asserts an office they
    resigned."""
    conn.execute("UPDATE committee SET date_end = '2026-06-19' WHERE id = 'biz-1'")
    # The chairmanship ends early; the membership runs on to the end of term.
    conn.execute("""UPDATE committee_term SET date_end = '2026-05-30T12:00:00Z',
                        reason = 'lemondott'
                     WHERE person_id = 'k001' AND kind = 'office'""")
    conn.execute("""INSERT INTO committee_term(committee_id, person_id, name,
                        kind, role, role_label, date_start, date_end)
                    VALUES ('biz-1','k001','Kovács Béla','membership','member',
                            NULL,'2026-05-09T12:00:00Z','2026-06-19T12:00:00Z')""")
    conn.commit()
    seat = next(i for i in
                client.get("/api/v1/committees/representative/k001").json()["items"]
                if i["committeeId"] == "biz-1")
    assert seat["current"] is False
    assert seat["role"] == "member"
    # The span is still the whole seat, not just the chairmanship.
    assert (seat["dateStart"], seat["dateEnd"]) == (
        "2026-05-09T12:00:00Z", "2026-06-19T12:00:00Z")


def test_a_chairmanship_held_to_the_end_still_labels_the_seat(conn, client):
    """The converse: both terms end together, so the office is what the seat
    was — the fix must not demote every past chair to "member"."""
    conn.execute("UPDATE committee SET date_end = '2026-06-19' WHERE id = 'biz-1'")
    conn.execute("""UPDATE committee_term SET date_end = '2026-06-19T12:00:00Z'
                     WHERE person_id = 'k001' AND kind = 'office'""")
    conn.execute("""INSERT INTO committee_term(committee_id, person_id, name,
                        kind, role, role_label, date_start, date_end)
                    VALUES ('biz-1','k001','Kovács Béla','membership','member',
                            NULL,'2026-05-09T12:00:00Z','2026-06-19T12:00:00Z')""")
    conn.commit()
    seat = next(i for i in
                client.get("/api/v1/committees/representative/k001").json()["items"]
                if i["committeeId"] == "biz-1")
    assert (seat["role"], seat["roleLabel"]) == ("chair", "elnök")


def test_former_members_include_an_office_only_departure(conn, client):
    """The registry records a departing chair as an office term often enough;
    filtering to `membership` dropped them from the committee page while their
    own profile went on reporting the seat."""
    conn.execute("""INSERT INTO committee_term(committee_id, person_id, name,
                        kind, role, role_label, faction_name, date_start,
                        date_end, reason)
                    VALUES ('biz-1','x321','Volt Elnök','office','chair',
                            'elnök','Fidesz','2026-05-09T12:00:00Z',
                            '2026-05-20T12:00:00Z','lemondott')""")
    conn.commit()
    former = client.get("/api/v1/committees/biz-1").json()["formerMembers"]
    by_name = {f["name"]: f for f in former}
    assert "Volt Elnök" in by_name
    assert by_name["Volt Elnök"]["roleLabel"] == "elnök"
    # Still one row per person, newest departure first.
    assert [f["name"] for f in former] == ["Nagy Anna", "Volt Elnök"]


def test_former_members_report_a_person_once(conn, client):
    """A departure recorded as both a membership and an office term is one
    person leaving, not two."""
    conn.execute("""INSERT INTO committee_term(committee_id, person_id, name,
                        kind, role, role_label, date_start, date_end, reason)
                    VALUES ('biz-1','n002','Nagy Anna','office','deputy-chair',
                            'alelnök','2026-05-09T12:00:00Z',
                            '2026-06-01T12:00:00Z','lemondott')""")
    conn.commit()
    former = client.get("/api/v1/committees/biz-1").json()["formerMembers"]
    assert [f["name"] for f in former] == ["Nagy Anna"]


def test_upcoming_meetings(client):
    items = client.get("/api/v1/committees/upcoming").json()["items"]
    assert [i["name"] for i in items] == [
        "Költségvetési Bizottság", "a Médiatanács tagjait jelölő eseti bizottság"]
    assert items[0]["committeeId"] == "biz-1"
    assert items[0]["time"] == "10:30"
    # A body the registry does not hold is listed but links nowhere (SCR-5)…
    assert items[1]["committeeId"] is None
    # …and a called-off sitting is kept and flagged, not dropped.
    assert items[1]["cancelled"] is True


def test_upcoming_orders_by_the_clock_not_by_the_string(conn, client):
    """The time is stored as published — "9:00", not "09:00" — so a plain
    string sort puts the 9am sitting after the half-twelve one."""
    day = client.get("/api/v1/committees/upcoming").json()["items"][0]["date"]
    conn.execute("UPDATE committee_upcoming SET starts_on = ?, starts_at = '9:00' "
                 "WHERE id = 'next-2'", (day,))
    conn.commit()
    items = client.get("/api/v1/committees/upcoming").json()["items"]
    assert [i["time"] for i in items] == ["9:00", "10:30"]


def test_upcoming_drops_meetings_already_past(conn, client):
    conn.execute("UPDATE committee_upcoming SET starts_on = '2020-01-01' "
                 "WHERE id = 'next-1'")
    conn.commit()
    items = client.get("/api/v1/committees/upcoming").json()["items"]
    assert [i["id"] for i in items] == ["next-2"]


def test_upcoming_is_not_taken_for_a_committee_id(client):
    """The static segment is declared before `/{committee_id}`."""
    assert client.get("/api/v1/committees/upcoming").status_code == 200


def test_meeting_paging_is_stable_across_a_tie(conn, client):
    """Two meetings on the same day with the same number would otherwise page
    unstably — the same row twice, or one never shown."""
    conn.execute("UPDATE committee_meeting SET held_at = '2026-06-10T09:00:00Z', "
                 "number = 2")
    conn.commit()
    first = client.get("/api/v1/committees/biz-1/meetings",
                       params={"limit": 1, "offset": 0}).json()["items"]
    second = client.get("/api/v1/committees/biz-1/meetings",
                        params={"limit": 1, "offset": 1}).json()["items"]
    assert first[0]["id"] != second[0]["id"]


def test_unknown_committee_is_404(client):
    assert client.get("/api/v1/committees/nope").status_code == 404
    assert client.get("/api/v1/committees/nope/meetings").status_code == 404


def test_meetings_keep_rows_without_minutes(client):
    items = client.get("/api/v1/committees/biz-1/meetings").json()["items"]
    # Newest first, and the meeting that published nothing is still listed.
    assert [m["numberInYear"] for m in items] == ["2/2026", "1/2026"]
    assert items[0]["minutesUrl"].endswith("1.pdf")
    assert items[1]["minutesUrl"] is None
    assert items[1]["quorum"] == "Határozatképtelen"


def test_documents_report_whether_the_bill_is_held(client):
    disc = client.get("/api/v1/committees/biz-1/documents",
                      params={"role": "discussed"}).json()
    assert disc["total"] == 2
    held = {d["billNumber"]: d["held"] for d in disc["items"]}
    assert held == {"T/100": True, "H/9": False}
    by_num = {d["billNumber"]: d for d in disc["items"]}
    assert by_num["T/100"]["sponsors"] == [
        {"personID": "k001", "name": "Kovács Béla"}]

    tabled = client.get("/api/v1/committees/biz-1/documents",
                        params={"role": "tabled"}).json()
    assert [d["billNumber"] for d in tabled["items"]] == ["100/3"]
    assert tabled["items"][0]["docType"] == "Összegző jelentés"
    assert client.get("/api/v1/committees/biz-1/documents",
                      params={"role": "nope"}).status_code == 422


def test_representative_seats_merge_the_two_membership_sources(client):
    items = client.get("/api/v1/committees/representative/k001").json()["items"]
    # Two current seats (the committee's chair and the subcommittee's member),
    # each reported once even though the chair also has a term row.
    assert [(i["name"], i["role"], i["current"]) for i in items] == [
        ("Költségvetési Bizottság", "chair", True),
        ("Ellenőrző Albizottság", "member", True)]
    # …and that term's start date is folded onto the seat the roster gave.
    assert items[0]["dateStart"] == "2026-05-09T12:00:00Z"
    assert items[1]["parentName"] == "Költségvetési Bizottság"


def test_representative_seats_include_seats_already_left(client):
    items = client.get("/api/v1/committees/representative/n002").json()["items"]
    assert [(i["name"], i["current"], i["reason"]) for i in items] == [
        ("Költségvetési Bizottság", False, "lemondott")]
    assert items[0]["dateEnd"] == "2026-06-01T12:00:00Z"


def test_a_closed_committee_is_not_a_current_seat(conn, client):
    """The roster is a snapshot: for a cycle that is over it records the seats
    as they stood on its last day, so reporting them as still held would make
    every archive seat read as current."""
    conn.execute("UPDATE committee SET date_end = '2026-06-19' WHERE id = 'biz-1'")
    conn.commit()
    items = client.get("/api/v1/committees/representative/k001").json()["items"]
    by_name = {i["name"]: i for i in items}
    closed = by_name["Költségvetési Bizottság"]
    assert closed["current"] is False
    # …and the seat is dated to the day the committee itself ended, rather than
    # left open next to a body that no longer exists.
    assert closed["dateEnd"] == "2026-06-19"
    # The subcommittee is still running, so its seat is untouched.
    assert by_name["Ellenőrző Albizottság"]["current"] is True


def test_end_of_term_is_not_reported_as_a_reason(conn, client):
    """Two thirds of the registry's "reasons" are the Assembly's own term
    ending, which the end date already says; printed, they bury the ones that
    distinguish a departure."""
    conn.execute("UPDATE committee_term SET reason = 'az Országgyűlés "
                 "megbízatása megszűnt' WHERE person_id = 'n002'")
    conn.commit()
    seat = client.get("/api/v1/committees/representative/n002").json()["items"][0]
    assert seat["reason"] is None
    # The date it ended on is untouched — only the empty restatement is dropped.
    assert seat["dateEnd"] == "2026-06-01T12:00:00Z"
    former = client.get("/api/v1/committees/biz-1").json()["formerMembers"]
    assert [f["reason"] for f in former] == [None]


def test_seats_are_cycle_scoped(client):
    assert client.get("/api/v1/committees/representative/k001",
                      params={"period": 42}).json()["items"] == []
    assert client.get("/api/v1/committees",
                      params={"period": 42}).json()["total"] == 0


def test_reingesting_a_cycle_replaces_it(conn, data_dir, db_path):
    """ING-4: loading the same cycle again must not double its rows."""
    import json
    from app import loader
    registry = json.loads((data_dir / "processed" / "committees-43.json").read_text())
    before = conn.execute("SELECT COUNT(*) FROM committee_member").fetchone()[0]
    loader.load_committees(conn, registry)
    after = conn.execute("SELECT COUNT(*) FROM committee_member").fetchone()[0]
    assert before == after == 3
    assert conn.execute("SELECT COUNT(*) FROM committee").fetchone()[0] == 2


def test_minutes_url_missing_its_slash_is_repaired(conn, data_dir):
    """Cycle 40-41 registries carry `https://www.parlament.hubiz40/…` minutes
    links (a host that does not resolve); the loader puts the slash back."""
    import json
    from app import loader
    registry = json.loads((data_dir / "processed" / "committees-43.json").read_text())
    registry["meetings"][0]["minutesUrl"] = \
        "https://www.parlament.hubiz40/bizjkv40/TAB/1802191.pdf"
    loader.load_committees(conn, registry)
    urls = {r[0] for r in conn.execute("SELECT minutes_url FROM committee_meeting")}
    assert "https://www.parlament.hu/biz40/bizjkv40/TAB/1802191.pdf" in urls
    assert not any(u and u.startswith("https://www.parlament.hubiz") for u in urls)


def test_a_registry_inconsistent_with_itself_is_reported(data_dir, conn, caplog):
    """A detail row naming a body the registry's own listing does not hold is
    the `albizottsagId`/`bizottsagId` trap showing up. It cannot be loaded (the
    FK), so it must at least be shouted about — and the counts logged must be
    what landed, not what the file claimed."""
    import json
    import logging
    from app import loader
    registry = json.loads((data_dir / "processed" / "committees-43.json").read_text())
    registry["meetings"].append(
        {"meetingId": "ules-x", "committeeId": "biz-nonexistent",
         "number": 9, "datetime": "2026-06-12T09:00:00Z"})
    with caplog.at_level(logging.WARNING, logger="parlamonitor.loader"):
        loader.load_committees(conn, registry)
    assert any("does not hold" in r.getMessage() for r in caplog.records)
    # The orphan is genuinely absent rather than loaded against a missing body.
    assert conn.execute("SELECT COUNT(*) FROM committee_meeting "
                        "WHERE id = 'ules-x'").fetchone()[0] == 0


def test_seats_report_which_cycles_the_registry_covers(client):
    """The scraper runs per cycle, so the module can hold 40–43 while the
    corpus goes back to 34. A profile that swapped its career-wide biography
    list for this one would silently lose the earlier seats, so the answer says
    whether it covers what was asked."""
    whole = client.get("/api/v1/committees/representative/k001").json()
    assert whole["coverage"] == [43]
    assert whole["covers_scope"] is True
    # A scope reaching into a cycle the registry was never run for still
    # answers for the cycle it does hold — but says the answer is partial, so
    # the profile can fall back to its career-wide biography list instead of
    # presenting a convincing subset.
    gap = client.get("/api/v1/committees/representative/k001",
                     params={"period": [42, 43]}).json()
    assert [i["period"] for i in gap["items"]] == [43, 43]
    assert gap["covers_scope"] is False
    assert client.get("/api/v1/committees/representative/k001",
                      params={"period": 43}).json()["covers_scope"] is True


def test_module_is_registered():
    from app.config import ALL_MODULES
    from app.modules.registry import load_modules
    assert "committees" in ALL_MODULES
    assert "committees" in {m.name for m in load_modules()}


# --- crawler-facing pages (§8.6) ------------------------------------------
# The share cards themselves live in test_og.py, where the fixture that serves
# them (an app with a frontend shell to inject into) does.

def test_committees_are_in_the_sitemap(client):
    core = client.get("/sitemap-core-1.xml").text
    assert "/representatives/committees" in core
    # Main committees get a page each; subcommittees are reachable from their
    # parent and are not advertised as entry points.
    sec = client.get("/sitemap-committees-1.xml").text
    assert "/representatives/committees/biz-1<" in sec
    assert "biz-1a" not in sec


# --- Minutes (BIZ-15) -------------------------------------------------------

def test_minutes_loaded_with_cover_and_counts(conn):
    r = conn.execute("SELECT * FROM committee_minutes").fetchall()
    assert [x["meeting_id"] for x in r] == ["ules-1"]
    row = r[0]
    assert row["committee_id"] == "biz-1"
    assert (row["held_on"], row["opened_at"], row["closed_at"]) == (
        "2026-06-10", "11:00", "12:05")
    assert row["venue"].startswith("az Országház Nagy Imre")
    assert row["closed_session"] == 0
    assert (row["speeches"], row["speakers"]) == (3, 2)
    assert row["error"] is None
    # `ules-2` published no minutes, so it has no row here at all — its meeting
    # row still stands (BIZ-9).
    assert conn.execute("SELECT COUNT(*) FROM committee_meeting").fetchone()[0] == 2


def test_minutes_speeches_link_only_known_people(conn):
    rows = conn.execute(
        "SELECT * FROM committee_speech ORDER BY ord").fetchall()
    assert [s["name"] for s in rows] == [
        "Kovács Béla", "Kovács Béla", "Vendég Viktor"]
    assert rows[0]["person_id"] == "k001"
    assert rows[0]["chair"] == 1
    # The chair carrying on past an agenda heading: a second speech, flagged,
    # rather than text silently appended to the first.
    assert (rows[1]["continued"], rows[1]["section_ord"]) == (1, 1)
    # Not in the roster: the speech keeps its label and links nowhere (SCR-5).
    assert rows[2]["person_id"] is None
    assert rows[2]["org"] == "Pénzügyminisztérium"


def test_minutes_agenda_resolves_a_held_bill(conn):
    rows = conn.execute(
        "SELECT * FROM committee_minutes_item ORDER BY ord").fetchall()
    assert [i["bill_number"] for i in rows] == ["T/100", None]
    assert rows[0]["bill_id"] == "bill-uuid-1"      # late-bound, like BIZ-11
    assert rows[1]["bill_id"] is None


def test_minutes_attendance_records_the_proxy_direction(conn):
    rows = {(r["role"], r["name"]): r for r in conn.execute(
        "SELECT * FROM committee_minutes_person")}
    # The chair is one row, not two: the parser lists them as present as well.
    assert ("chair", "Kovács Béla") in rows
    assert ("present", "Kovács Béla") not in rows
    assert ("present", "Külső Elek") in rows
    proxy = rows[("proxy", "Nagy Anna")]
    assert proxy["proxy_name"] == "Kovács Béla"
    assert proxy["proxy_person_id"] == "k001"
    # A guest who is a known person still links; one who is not keeps the label.
    assert rows[("guest", "Vendég Viktor")]["org"] == "Pénzügyminisztérium"


def test_agenda_endpoint_serves_the_headings_without_the_transcript(client):
    """The hover preview's payload (BIZ-4b): the agenda points alone, ordered as
    the document had them, with `total` saying what a `limit` cut off. The whole
    minutes response would carry the transcript with it — 43 kB on average — to
    show the same handful of titles."""
    r = client.get("/api/v1/committees/meetings/ules-1/agenda")
    assert r.status_code == 200
    a = r.json()
    assert a["total"] == 2
    assert [(i["ordinal"], i["billNumber"]) for i in a["items"]] == [
        (1, "T/100"), (2, None)]
    assert a["items"][0]["title"].startswith("A költségvetésről szóló")
    # Nothing of the document itself rides along.
    assert set(a) == {"meetingId", "total", "items"}

    # `limit` cuts the list, never the count the preview reports around it.
    one = client.get("/api/v1/committees/meetings/ules-1/agenda",
                     params={"limit": 1}).json()
    assert (one["total"], len(one["items"])) == (2, 1)


def test_agenda_of_an_unread_sitting_is_empty_not_an_error(client):
    """A sitting whose jegyzőkönyv we have not read has no agenda to serve —
    that is an answer (BIZ-9), so the list comes back empty. Only a meeting this
    deployment does not hold at all is a 404."""
    assert client.get("/api/v1/committees/meetings/ules-2/agenda").json() == {
        "meetingId": "ules-2", "total": 0, "items": []}
    assert client.get(
        "/api/v1/committees/meetings/nincs-ilyen/agenda").status_code == 404


def test_minutes_endpoint_serves_the_whole_sitting(client):
    r = client.get("/api/v1/committees/meetings/ules-1/minutes")
    assert r.status_code == 200
    m = r.json()
    assert m["committeeName"] == "Költségvetési Bizottság"
    assert m["numberInYear"] == "2/2026"
    assert m["venue"].startswith("az Országház")
    assert [a["billNumber"] for a in m["agenda"]] == ["T/100", None]
    assert m["agenda"][0]["held"] is True
    assert [s["title"] for s in m["sections"]] == [
        "Az ülés megnyitása",
        "A költségvetésről szóló T/100. számú törvényjavaslat"]
    assert [t["name"] for t in m["transcript"]] == [
        "Kovács Béla", "Kovács Béla", "Vendég Viktor"]
    assert m["transcript"][0]["personId"] == "k001"
    assert m["transcript"][1]["continued"] is True
    assert m["participants"]["proxy"][0]["proxyName"] == "Kovács Béla"
    # The recording of this sitting rides along on the sheet.
    assert [v["videoId"] for v in m["videos"]] == ["vid-1"]


def test_each_minutes_speech_carries_its_speakers_face_and_faction(conn, client):
    """Every speech is drawn as a sitting day's speech row is: the speaker's
    portrait, and a faction chip only where the label is a faction. A guest's
    ministry sits in the same column and must not come back coloured as one."""
    conn.execute("UPDATE person SET photo_uri = '/media/photos/k001.jpg' "
                 "WHERE person_id = 'k001'")
    # A clerk's capitals still name the faction.
    conn.execute("UPDATE committee_speech SET faction_name = 'FIDESZ' "
                 "WHERE meeting_id = 'ules-1' AND ord = 1")
    conn.execute("UPDATE committee_speech SET faction_name = 'Pénzügyminisztérium' "
                 "WHERE meeting_id = 'ules-1' AND name = 'Vendég Viktor'")
    conn.commit()
    fidesz = conn.execute(
        "SELECT color FROM faction WHERE label = 'Fidesz'").fetchone()["color"]
    t = client.get("/api/v1/committees/meetings/ules-1/minutes").json()["transcript"]
    assert [(s["photoUri"], s["factionColor"]) for s in t] == [
        ("/media/photos/k001.jpg", fidesz),
        ("/media/photos/k001.jpg", fidesz),
        (None, None)]


def test_minutes_endpoint_404s_for_a_meeting_with_none(client):
    # `ules-2` published no minutes and was never streamed either: there is
    # nothing to open, and the recording-only fallback (BIZ-27) does not invent
    # a page for it.
    assert client.get(
        "/api/v1/committees/meetings/ules-2/minutes").status_code == 404
    assert client.get(
        "/api/v1/committees/meetings/nope/minutes").status_code == 404


def _record_a_video(conn, meeting_id="ules-2", video_id="vid-4"):
    """A recording of a sitting we hold no minutes of (BIZ-22/BIZ-27) — the
    normal state on the day of a sitting, the stream being up weeks before the
    jegyzőkönyv. Inserted here rather than in the fixture so the videos registry
    keeps saying exactly what it says about the other three."""
    conn.execute(
        """INSERT INTO committee_video
               (video_id, committee_id, meeting_id, period_number, kind, title,
                committee_label, url, thumbnail, held_on, published_at,
                duration_s, views, continued, description)
           VALUES (?, 'biz-1', ?, 43, 'committee',
                   '2026. május 20. - A Költségvetési Bizottság ülése',
                   'A Költségvetési Bizottság', ?, NULL, '2026-05-20',
                   '2026-05-20T09:05:00+00:00', 1800, 12, 0, NULL)""",
        (video_id, meeting_id, f"https://www.youtube.com/watch?v={video_id}"))
    conn.commit()


def test_minutes_endpoint_serves_a_sitting_we_only_have_a_recording_of(
        client, conn):
    """BIZ-27: the record is weeks away, the stream is up, so the sitting's page
    is served for the video alone rather than 404ing on exactly the sittings a
    reader is most likely to open."""
    _record_a_video(conn)
    r = client.get("/api/v1/committees/meetings/ules-2/minutes")
    assert r.status_code == 200
    m = r.json()
    assert m["hasMinutes"] is False
    assert [v["videoId"] for v in m["videos"]] == ["vid-4"]
    # The cover the meeting row itself carries — which body, when, how long.
    assert (m["committeeName"], m["numberInYear"], m["durationS"]) == (
        "Költségvetési Bizottság", "1/2026", 600)
    # And nothing claimed about a document nobody has read.
    assert (m["agenda"], m["transcript"], m["sections"], m["topSpeakers"]) == (
        [], [], [], [])
    assert m["speeches"] is None and m["error"] is None
    assert all(v == [] for v in m["participants"].values())
    # The body's other sitting, which we did read, is still offered (BIZ-26).
    assert m["neighbours"]["next"]["meetingId"] == "ules-1"


def test_minutes_endpoint_says_a_read_sitting_is_one(client):
    """The flag is on both payloads, not just the thin one: the viewer is a
    single page and has to be told which of the two it is rendering."""
    m = client.get("/api/v1/committees/meetings/ules-1/minutes").json()
    assert m["hasMinutes"] is True


def test_meetings_list_reports_minutes_and_video_state(client):
    items = client.get("/api/v1/committees/biz-1/meetings").json()["items"]
    by_id = {m["id"]: m for m in items}
    assert by_id["ules-1"]["speeches"] == 3
    assert [v["videoId"] for v in by_id["ules-1"]["videos"]] == ["vid-1"]
    # Published nothing and was never streamed: the row stands, saying so.
    assert by_id["ules-2"]["minutesUrl"] is None
    assert by_id["ules-2"]["speeches"] is None
    assert by_id["ules-2"]["videos"] == []


# --- Recordings (BIZ-16) ----------------------------------------------------

def test_videos_match_a_body_and_a_meeting_independently(conn):
    rows = {r["video_id"]: r for r in conn.execute("SELECT * FROM committee_video")}
    assert set(rows) == {"vid-1", "vid-2", "vid-3"}
    # Same day as a meeting: both links resolve.
    assert (rows["vid-1"]["committee_id"], rows["vid-1"]["meeting_id"]) == (
        "biz-1", "ules-1")
    assert rows["vid-1"]["period_number"] == 43
    # The body sat on no such day: the video keeps its row and its committee
    # link, with no meeting. This is the normal state on the day of a sitting.
    assert (rows["vid-2"]["committee_id"], rows["vid-2"]["meeting_id"]) == (
        "biz-1", None)
    # A plenary broadcast matches nothing and is still kept.
    assert (rows["vid-3"]["kind"], rows["vid-3"]["committee_id"]) == (
        "plenary", None)


def test_video_matching_is_blind_to_article_case_and_accents():
    from app import loader
    fold = loader._fold_committee
    assert fold("A Művelődési Bizottság") == fold("Művelődési bizottság")
    assert fold("a Médiatanács elnökét jelölő eseti bizottság") == \
        fold("Médiatanács elnökét jelölő eseti bizottság")
    # But never blind to the name itself: two subcommittees of the same name
    # under different parents must not collapse into one key by trimming.
    assert fold("Ellenőrző Albizottság") != fold("Turisztikai Albizottság")


def test_a_title_s_start_time_picks_between_two_sittings_on_one_day(conn):
    """A body that sits twice in a day streams twice ("2026. december 17. 9:00
    - …" / "14:00 - …"). By date alone both videos land on the first sitting;
    the time in the title is what sends each to its own. The title is Budapest
    time, the meeting UTC (CEST in June: 09:00 local = 07:00Z)."""
    from app import loader
    conn.executemany(
        "INSERT INTO committee_meeting(id, committee_id, held_at) VALUES (?,?,?)",
        [("am", "biz-1", "2026-06-24T07:03:00Z"),
         ("pm", "biz-1", "2026-06-24T12:05:00Z")])
    assert loader._match_meeting(conn, "biz-1", "2026-06-24", "09:00") == "am"
    assert loader._match_meeting(conn, "biz-1", "2026-06-24", "14:00") == "pm"
    # No time in the title: the day's first sitting, as before.
    assert loader._match_meeting(conn, "biz-1", "2026-06-24") == "am"
    conn.rollback()


def test_committee_videos_endpoint(client):
    r = client.get("/api/v1/committees/biz-1/videos")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    assert [v["videoId"] for v in body["items"]] == ["vid-2", "vid-1"]
    assert body["items"][1]["meetingId"] == "ules-1"
    assert body["items"][1]["durationS"] == 3900
    # The window the channel itself can speak for, so a cycle with no uploads
    # can be explained rather than just shown empty.
    assert body["coverage"]["from"] == "2026-06-10"
    assert body["coverage"]["videos"] == 3


def test_videos_link_minutes_only_where_a_record_was_read(client):
    items = {v["videoId"]: v for v in
             client.get("/api/v1/committees/biz-1/videos").json()["items"]}
    # `ules-1` was read, so its recording links into the transcript.
    assert items["vid-1"]["hasMinutes"] is True
    # `vid-2` matched no meeting at all — the normal state on the day of a
    # sitting, before the registry catches up.
    assert (items["vid-2"]["hasMinutes"], items["vid-2"].get("meetingId")) == (
        False, None)


# --- the sittings list and the sitting-day furniture (BIZ-24) --------------

def test_meetings_list_spans_every_committee(client):
    r = client.get("/api/v1/committees/meetings", params={"period": 43})
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    # Newest first, each naming its own body — the shape the sittings page needs.
    assert [m["id"] for m in body["meetings"]] == ["ules-1", "ules-2"]
    first = body["meetings"][0]
    assert first["committeeName"] == "Költségvetési Bizottság"
    assert first["isSubcommittee"] is False
    assert first["speeches"] == 3
    assert [v["videoId"] for v in first["videos"]] == ["vid-1"]
    # The sitting with no record has no speech count and no recording.
    assert body["meetings"][1]["speeches"] is None


def test_meetings_list_filters(client):
    base = "/api/v1/committees/meetings"
    # Only the sittings we can actually open.
    assert client.get(base, params={"readable": True}).json()["total"] == 1
    assert client.get(base, params={"committee": "biz-1"}).json()["total"] == 2
    assert client.get(base, params={"committee": "nope"}).json()["total"] == 0
    assert client.get(base, params={"q": "költség"}).json()["total"] == 2
    assert client.get(base, params={"q": "nincs ilyen"}).json()["total"] == 0


def test_meetings_list_available_keeps_any_record_or_recording(client, conn):
    """The sittings page's "only with video or minutes" toggle: anything that
    gives the card somewhere to go counts, not just a record we have read."""
    base = "/api/v1/committees/meetings"

    def ids():
        return [m["id"] for m in
                client.get(base, params={"available": True}).json()["meetings"]]

    # `ules-2` left nothing behind, so it is the one card hidden.
    assert ids() == ["ules-1"]
    # A blank URL is no record — the card treats it as none too.
    conn.execute("UPDATE committee_meeting SET minutes_url = '' WHERE id = 'ules-2'")
    conn.commit()
    assert ids() == ["ules-1"]
    # A published PDF nobody has read yet is kept…
    conn.execute("UPDATE committee_meeting SET minutes_url = 'https://x/2.pdf' "
                 "WHERE id = 'ules-2'")
    conn.commit()
    assert ids() == ["ules-1", "ules-2"]
    # …though `readable` still asks the narrower question.
    assert client.get(base, params={"readable": True}).json()["total"] == 1
    # And so is a sitting we only hold a recording of.
    conn.execute("UPDATE committee_meeting SET minutes_url = NULL WHERE id = 'ules-2'")
    conn.commit()
    _record_a_video(conn)
    assert ids() == ["ules-1", "ules-2"]


def test_meetings_list_is_not_shadowed_by_the_committee_sheet(client):
    """`/committees/meetings` and `/committees/{id}` are both two segments, so
    only the registration order keeps "meetings" from being read as an id."""
    assert "meetings" in client.get("/api/v1/committees/meetings").json()


def test_minutes_top_speakers_rank_by_what_was_said(client):
    m = client.get("/api/v1/committees/meetings/ules-1/minutes").json()
    top = m["topSpeakers"]
    # One row per person, not per contribution: the chair spoke twice.
    assert [t["name"] for t in top] == ["Kovács Béla", "Vendég Viktor"]
    assert top[0]["speeches"] == 2
    assert top[0]["personId"] == "k001"
    assert top[0]["chair"] is True
    # Ranked by how much was said — a count of contributions would put the chair
    # on top of every sitting on the strength of two-word interjections.
    assert top[0]["words"] > top[1]["words"]


def test_minutes_neighbours_only_point_at_readable_sittings(client):
    m = client.get("/api/v1/committees/meetings/ules-1/minutes").json()
    # `ules-2` is the committee's other meeting but published no minutes, so
    # linking to it would walk the reader into a 404.
    assert m["neighbours"] == {"prev": None, "next": None}


def test_top_speaker_words_count_the_text_not_the_separators(client):
    top = client.get(
        "/api/v1/committees/meetings/ules-1/minutes").json()["topSpeakers"]
    by_name = {t["name"]: t for t in top}
    # The chair's two speeches in the fixture: "Köszöntöm a bizottság tagjait."
    # (4) + "Soron következik az 1. napirendi pont." (6).
    assert by_name["Kovács Béla"]["words"] == 10
    # "Köszönöm a szót, elnök úr." (5)
    assert by_name["Vendég Viktor"]["words"] == 5


# --- Sentence timing against the recording (BIZ-30) -------------------------

def test_timing_loaded_one_row_per_sentence(conn):
    t = conn.execute("SELECT * FROM committee_timing").fetchall()
    assert [(r["meeting_id"], r["coverage"]) for r in t] == [("ules-1", 0.91)]
    rows = conn.execute(
        "SELECT speech_ord, video_id, time_start FROM committee_sentence "
        "ORDER BY speech_ord, ord").fetchall()
    assert [tuple(r) for r in rows] == [
        (0, "vid-1", 12.0), (1, "vid-1", 15.0), (2, None, None)]


def test_minutes_endpoint_carries_each_speechs_timed_sentences(client):
    m = client.get("/api/v1/committees/meetings/ules-1/minutes").json()
    assert m["timing"]["timed"] == 2
    assert m["timing"]["videos"] == [{"videoId": "vid-1", "durationS": 3900.0}]
    first, _, guest = m["transcript"]
    assert first["sentences"] == [{
        "para": 0, "text": "Köszöntöm a bizottság tagjait.", "sep": "",
        "videoId": "vid-1", "timeStart": 12.0, "timeEnd": 14.5}]
    # Not placed in the recording: shown, not playable.
    assert guest["sentences"][0]["timeStart"] is None
    # The plain text stays alongside, for the in-page search.
    assert first["text"] == "Köszöntöm a bizottság tagjait."


def test_a_speech_whose_text_moved_is_served_untimed(conn, client):
    """A jegyzőkönyv re-parsed since the alignment ran: that speech's offsets
    no longer cut the text they were made on, so it reads as plain text
    rather than being highlighted in the wrong places."""
    conn.execute("UPDATE committee_speech SET text = 'Jó napot. ' || text "
                 "WHERE meeting_id = 'ules-1' AND ord = 0")
    conn.commit()
    m = client.get("/api/v1/committees/meetings/ules-1/minutes").json()
    assert "sentences" not in m["transcript"][0]
    assert m["transcript"][1]["sentences"][0]["timeStart"] == 15.0
    assert m["timing"]["timed"] == 1


def test_timing_is_dropped_when_its_video_is_not_the_sittings(conn, client):
    """The alignment was made on a video this sitting is not served with (the
    scraper and the loader disagreed on the pairing): no karaoke at all rather
    than a highlight running against a different recording."""
    conn.execute("UPDATE committee_video SET meeting_id = NULL "
                 "WHERE video_id = 'vid-1'")
    conn.commit()
    m = client.get("/api/v1/committees/meetings/ules-1/minutes").json()
    assert m["timing"] is None
    assert all("sentences" not in s for s in m["transcript"])


def test_a_recording_only_sitting_has_no_timing(client, conn):
    _record_a_video(conn)
    m = client.get("/api/v1/committees/meetings/ules-2/minutes").json()
    assert m["timing"] is None



# --- Full-text search over the minutes (SEA-14) -----------------------------

SEARCH = "/api/v1/committees/search"


def test_search_finds_a_committee_speech_and_says_where_it_was_said(client):
    res = client.get(SEARCH, params={"q": "elnok"}).json()
    assert res["tablesReady"] is True
    assert res["total"] == 1
    hit = res["results"][0]
    # Accent-folded like the plenary: "elnok" finds "elnök".
    assert "<mark>elnök</mark>" in hit["excerpt"]
    # Enough to open the speech's anchor in the jegyzőkönyv (`#sp-<ord>`).
    assert (hit["meetingId"], hit["ord"]) == ("ules-1", 2)
    assert hit["committeeName"] == "Költségvetési Bizottság"
    assert hit["heldOn"] == "2026-06-10"
    assert hit["section"] == "A költségvetésről szóló T/100. számú törvényjavaslat"
    # Not in the roster: named as the minutes print it, linked nowhere.
    assert (hit["name"], hit["personId"]) == ("Vendég Viktor", None)
    assert hit["org"] == "Pénzügyminisztérium"


def test_search_prefix_matches_a_suffixed_word(client):
    """The plenary's query rules: a bare word is a prefix term, so "köszön"
    reaches both "Köszöntöm" and "Köszönöm"."""
    res = client.get(SEARCH, params={"q": "köszön"}).json()
    assert sorted(h["ord"] for h in res["results"]) == [0, 2]


def test_search_lists_a_speakers_committee_speeches_without_a_term(client):
    res = client.get(SEARCH, params={"person_id": "k001"}).json()
    assert res["query"] == ""
    # Nothing to rank without a term, so the list is dated instead.
    assert res["sort"] == "date_desc"
    assert [h["ord"] for h in res["results"]] == [0, 1]
    # Shown by its opening, unhighlighted — there is no match to mark.
    assert res["results"][0]["excerpt"] == "Köszöntöm a bizottság tagjait."
    assert res["results"][0]["name"] == "Kovács Béla"


def test_search_without_a_term_or_a_speaker_is_refused(client):
    assert client.get(SEARCH, params={"q": "  "}).status_code == 400
    assert client.get(SEARCH, params={"committee": "biz-1"}).status_code == 400


def test_search_filters_combine(client):
    def total(**params):
        return client.get(SEARCH, params={"q": "köszön", **params}).json()["total"]
    assert total(period=43) == 2
    assert total(period=42) == 0
    assert total(date_from="2026-06-10", date_to="2026-06-10") == 2
    assert total(date_to="2026-06-09") == 0
    assert total(committee="biz-1") == 2
    assert total(committee="biz-1a") == 0     # its subcommittee
    assert total(person_id="k001") == 1


def test_search_is_not_shadowed_by_the_committee_sheet(client):
    """`/committees/search` is two segments like `/committees/{id}`; only the
    registration order keeps "search" from being read as a committee id."""
    assert "results" in client.get(SEARCH, params={"q": "elnok"}).json()


def test_search_excerpt_is_escaped_and_follows_an_edit(conn, client):
    """The excerpt goes into `v-html`: markup in the minutes renders as text.
    The edit reaches the index through the update trigger, not a rebuild."""
    conn.execute("UPDATE committee_speech SET text = 'A <b>zárszámadás</b> "
                 "kész.' WHERE meeting_id = 'ules-1' AND ord = 2")
    conn.commit()
    hit = client.get(SEARCH, params={"q": "zarszamadas"}).json()["results"][0]
    assert "&lt;b&gt;<mark>zárszámadás</mark>&lt;/b&gt;" in hit["excerpt"]
    assert client.get(SEARCH, params={"q": "elnok"}).json()["total"] == 0


def test_reloading_a_cycles_minutes_keeps_the_index_in_step(conn, data_dir):
    """A reload deletes the cycle's speeches and inserts them again; the
    triggers carry both into the index, so no hit is doubled or orphaned."""
    import json
    from app import loader
    registry = json.loads(
        (data_dir / "processed" / "committee-minutes-43.json").read_text())
    loader.load_committee_minutes(conn, registry)
    hits = conn.execute("SELECT rowid FROM committee_speech_fts "
                        "WHERE committee_speech_fts MATCH 'koszon*'").fetchall()
    ids = {r[0] for r in conn.execute("SELECT id FROM committee_speech")}
    assert len(hits) == 2 and {r[0] for r in hits} <= ids


def test_an_index_missing_from_an_older_db_is_built_from_its_rows(conn):
    """A DB loaded before the index existed: the next minutes load creates it
    and backfills it from the speeches already there (the triggers alone would
    only index what is written afterwards)."""
    from app import loader
    conn.executescript("""
        DROP TRIGGER committee_speech_ai; DROP TRIGGER committee_speech_ad;
        DROP TRIGGER committee_speech_au; DROP TABLE committee_speech_fts;""")
    loader._ensure_committee_minutes_tables(conn)
    assert conn.execute("SELECT COUNT(*) FROM committee_speech_fts "
                        "WHERE committee_speech_fts MATCH 'elnok*'"
                        ).fetchone()[0] == 1


def test_search_on_a_db_without_the_index_is_empty_not_an_error(conn, client):
    conn.execute("DROP TABLE committee_speech_fts")
    conn.commit()
    res = client.get(SEARCH, params={"q": "elnok"}).json()
    assert (res["tablesReady"], res["total"], res["results"]) == (False, 0, [])


# --- A person's committee speeches, for their profile (BIZ-35) ---------------

def _sittings(client, pid, **params):
    return client.get(f"/api/v1/committees/representative/{pid}/speech-sittings",
                      params=params).json()


def test_profile_lists_the_sittings_a_person_spoke_at(client):
    res = _sittings(client, "k001", period=43)
    assert res["tablesReady"] is True
    assert [(s["meetingId"], s["committeeName"], s["heldOn"])
            for s in res["sittings"]] == [
        ("ules-1", "Költségvetési Bizottság", "2026-06-10")]
    sitting = res["sittings"][0]
    # Both of Kovács's turns were taken from the chair: counted, and said so.
    assert (sitting["count"], sitting["chairCount"]) == (2, 2)
    # Words, the minutes' own measure: "Köszöntöm a bizottság tagjait." (4) +
    # "Soron következik az 1. napirendi pont." (6).
    assert sitting["words"] == 10
    assert (res["total"], res["chairTotal"], res["words"]) == (2, 2, 10)
    # The minutes were read for cycle 43, which is the whole of this scope.
    assert res["coverage"] == [43]
    assert res["coversScope"] is True


def test_profile_committee_sittings_follow_the_cycle_scope(client):
    res = _sittings(client, "k001", period=42)
    assert (res["total"], res["sittings"]) == (0, [])
    # Cycle 42's minutes were never read: an empty list there is not a finding.
    assert res["coversScope"] is False


def test_profile_committee_sittings_count_only_resolved_speakers(conn, client):
    """A speech links to a profile only through its resolved person; the
    guest's unresolved speech belongs to nobody's list."""
    assert _sittings(client, "n002")["total"] == 0
    conn.execute("UPDATE committee_speech SET person_id = 'n002' "
                 "WHERE meeting_id = 'ules-1' AND ord = 2")
    conn.commit()
    sitting = _sittings(client, "n002")["sittings"][0]
    assert (sitting["count"], sitting["chairCount"]) == (1, 0)


def test_profile_opens_a_sitting_to_the_persons_own_speeches(conn, client):
    res = client.get("/api/v1/committees/representative/k001/speeches",
                     params={"meeting": "ules-1"}).json()
    speeches = res["speeches"]
    # Their speeches only, in sitting order, each addressable as `#sp-<ord>`.
    assert [s["ord"] for s in speeches] == [0, 1]
    assert [s["section"] for s in speeches] == [
        "Az ülés megnyitása",
        "A költségvetésről szóló T/100. számú törvényjavaslat"]
    assert [(s["chair"], s["continued"]) for s in speeches] == [
        (True, False), (True, True)]
    assert [s["words"] for s in speeches] == [4, 6]
    assert speeches[0]["excerpt"] == "Köszöntöm a bizottság tagjait."
    # Plain text, not markup: the profile prints it as text, so an escaped
    # entity would show up literally.
    conn.execute("UPDATE committee_speech SET text = 'A <b>zárszámadás</b>.' "
                 "WHERE meeting_id = 'ules-1' AND ord = 0")
    conn.commit()
    first = client.get("/api/v1/committees/representative/k001/speeches",
                       params={"meeting": "ules-1"}).json()["speeches"][0]
    assert first["excerpt"] == "A <b>zárszámadás</b>."
    assert client.get("/api/v1/committees/representative/k001/speeches"
                      ).status_code == 422


def test_profile_committee_speeches_on_a_db_without_minutes(conn, client):
    conn.executescript("DROP TABLE committee_speech_fts; "
                       "DROP TABLE committee_speech;")
    res = _sittings(client, "k001")
    assert (res["tablesReady"], res["total"], res["sittings"]) == (False, 0, [])
    assert client.get("/api/v1/committees/representative/k001/speeches",
                      params={"meeting": "ules-1"}).json()["speeches"] == []
