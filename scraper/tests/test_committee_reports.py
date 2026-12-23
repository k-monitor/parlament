"""Offline tests for the committees' reports on bills (BIZ-36).

The fixtures are lines as :func:`reports_scrape.extract` returns them, each shape
taken from a real report: the template's own, and the ones that break a naive
reading of it — a field or a decision split by a page, an OCR's spacing, a scan,
the free-form layout from before the template.
"""

from __future__ import annotations

import json
import types

import pytest

from parlamonitor.committees import reports
from parlamonitor.committees import reports_scrape as stage
from parlamonitor.config import Paths

RIGHT = 595.0


def line(text, *, y, page=0, x=57.0, x1=None, scan=False):
    """One line. ``[-…-]`` / ``{+…+}`` mark a deletion and an insertion."""
    runs, rest = [], text
    while rest:
        starts = [(rest.find(o), o, c, m) for o, c, m in
                  (("[-", "-]", "d"), ("{+", "+}", "i")) if o in rest]
        if not starts:
            runs.append(["", rest])
            break
        at, o, c, mark = min(starts)
        if at:
            runs.append(["", rest[:at]])
        end = rest.index(c, at)
        inner = rest[at + 2:end]
        runs.append(["b", f"[{inner}]"] if mark == "d" else ["u", inner])
        rest = rest[end + 2:]
    out = {"runs": runs, "x0": x, "x1": x1 if x1 is not None else 540.0, "y": y,
           "page": page, "right": RIGHT}
    if scan:
        out.update(scan=True)
        del out["right"]
    return out


def page(*texts, number=0, step=16.5, start=60.0, scan=False):
    """Lines down one page; a tuple is a row of cells, ``None`` a blank line."""
    out, y = [], start
    for t in texts:
        if t is None:
            y += step
            continue
        cells = t if isinstance(t, tuple) else (t,)
        x = 57.0
        for cell in cells:
            width = 6 * len(cell)
            out.append(line(cell, y=y, page=number, x=x,
                            x1=min(540.0, x + width), scan=scan))
            x = max(x + width + 40, 325.0)
        y += step
    return out


COVER = (
    "Címzett: Forsthoffer Ágnes, az Országgyűlés elnöke",
    "Benyújtó: Dr. Hantosi István elnök",
    "Tárgyalási szerepkör a HHSZ alapján: Kijelölt bizottság, 58. § (4) bekezdés",
    "Az ülés időpontja: 2026. 11. 30.",
    None, None,
    "(T/1127. szám)",
    "Részletes vitáról szóló bizottsági jelentés",
    None, None,
)

POINT_1 = (
    "Háttéranyagpont sorszáma: 1.",
    "Benyújtó: Dr. Bóka János (Fidesz), Dr. Vejkey Imre (KDNP)",
    "Módosítópont: T/1127/5/1., T/1127/6/2.",
    "Törvényjavaslat érintett rendelkezése: 3. § (2) bekezdés",
    "Módosítás jellege: módosítás",
    None, None,
    "(2) A határidő [-harminc-] {+hatvan+} nap.",
    None, None,
    "T/1127/5/1. sz.",
    "Megjegyzés: A következő pontokban ismertetett módosító indítványok",
    "tartalmilag összefüggnek: 1., 2., 7.",
)
VERDICT_1 = (
    ("A módosító javaslatot(tal):  - a bizottság", "nem támogatja"),
    ("- az előterjesztő (képviselője)", "nem ért egyet"),
    ("- a Kormány képviselője", "nem volt jelen"),
)


def parse(*lines):
    return reports.parse([ln for part in lines for ln in part])


# --- the cover and the prose ---------------------------------------------------

def test_cover_fields():
    r = parse(page(*COVER))
    assert r["filedBy"] == {"name": "Dr. Hantosi István", "role": "elnök"}
    assert (r["role"], r["roleRef"]) == ("Kijelölt bizottság", "58. § (4) bekezdés")
    assert r["sittingDates"] == ["2026-11-30"]
    assert r["scan"] is False and r["points"] == [] and r["unread"] == 0


def test_a_role_that_wraps_is_read_whole():
    r = parse(page(
        "Benyújtó: Göröghné Bocskai Éva alelnök",
        "Tárgyalási szerepkör a HHSZ alapján: Törvényalkotási Bizottság szerepkörében",
        "történő eljárás, 91. § (3) bekezdés",
        None, None,
        "Összegző jelentés"))
    assert r["filedBy"] == {"name": "Göröghné Bocskai Éva", "role": "alelnök"}
    assert r["role"] == "Törvényalkotási Bizottság szerepkörében történő eljárás"
    assert r["roleRef"] == "91. § (3) bekezdés"


def test_dates_in_every_wording_the_reports_use():
    assert reports.dates("2026. 11. 27.") == ["2026-11-27"]
    assert reports.dates("2025. október 28.") == ["2025-10-28"]
    assert reports.dates("2026. december 2-i és december 3-i") == ["2026-12-02", "2026-12-03"]
    assert reports.dates("2026. november 30-i és december 1-jei") == ["2026-11-30", "2026-12-01"]
    assert reports.dates("nincs benne nap") == []


def test_a_summary_reports_sitting_is_in_its_prose():
    r = parse(page(
        "Benyújtó: Dr. Rák Richárd elnök", None, None,
        "Az Országgyűlés Törvényalkotási Bizottsága (a továbbiakban: Bizottság) – az egyes",
        "házszabályi rendelkezésekről szóló 10/2014. (II. 24.) OGY határozat 46. §-a szerinti",
        "eljárásában – 2026. december 17-i ülésén megtárgyalta a törvényjavaslatot.",
        "A Bizottság kormánypárti tagjainak javaslatára további módosításra irányuló szándékot",
        "fogalmazott meg és fogadott el.",
        "A Bizottság az általa megfogalmazott módosítást tartalmazó összegző módosító",
        "javaslatot nyújt be.",
        "A Bizottság a módosító javaslat tárgyalását 2026. december 17-én lezárta."))
    assert r["sittingDates"] == ["2026-12-17"] and r["closedOn"] == "2026-12-17"
    assert r["ownProposal"] is True and r["ownMotion"] is True
    assert r["proposalNote"].startswith("A Bizottság kormánypárti tagjainak javaslatára")


def test_whose_proposals_were_turned_down_is_kept_too():
    r = parse(page(
        "A Bizottság a módosító javaslatról történő állásfoglalás mellett a Bizottság kormánypárti",
        "tagjainak javaslatára további módosításra irányuló szándékot fogalmazott meg.",
        "A Bizottság a Fidesz frakcióhoz tartozó tagjainak további módosításra irányuló szándékait",
        "megtárgyalta és nem támogatta."))
    assert r["ownProposal"] is True
    assert "kormánypárti" in r["proposalNote"] and r["proposalNote"].endswith("nem támogatta.")


def test_a_report_without_a_sitting_date_was_made_the_day_it_closed():
    r = parse(page(
        "Benyújtó: Hende Csaba elnök", None, None,
        "A Bizottság a törvényjavaslat részletes vitáját 2023. július 3-án lezárta."))
    assert r["sittingDates"] == ["2023-07-03"]


@pytest.mark.parametrize("sentence, expected", [
    ("A bizottság további módosításra irányuló szándékot nem fogalmazott meg.",
     {"ownProposal": False, "ownMotion": None}),
    ("A bizottság a képviselői módosító javaslatokról nem foglalt állást és további "
     "módosításra irányuló szándékot sem fogalmazott meg, ezért a bizottság részletes "
     "vitát lezáró módosító javaslatot nem nyújt be.",
     {"ownProposal": False, "ownMotion": False, "noPosition": True}),
    ("Képviselői módosító javaslat nem került benyújtásra és a bizottság sem fogalmazott "
     "meg saját módosítási szándékot.", {"ownProposal": False, "noAmendments": True}),
    ("A törvényjavaslathoz képviselői módosító javaslat nem érkezett, de a bizottság az "
     "általa megfogalmazott módosítási javaslatot magába foglaló, a részletes vitát lezáró "
     "bizottsági módosító javaslatot nyújt be.",
     {"ownProposal": True, "ownMotion": True, "noAmendments": True}),
    ("A bizottság a törvényjavaslatot megvizsgálva megállapította, hogy az megfelel a "
     "HHSZ 44. § (1) bekezdésében foglalt követelményeknek.",
     {"ownProposal": None, "ownMotion": None, "noAmendments": False, "opinion": None}),
])
def test_what_the_committee_says_it_did(sentence, expected):
    r = parse(page(sentence))
    assert {k: r[k] for k in expected} == expected


def test_opinion_ends_where_the_template_resumes():
    r = parse(page(
        "A részletes vita során a bizottság az alábbi véleményt fogalmazta meg:",
        "2026-ban az új kormány romokban heverő országot örökölt meg, amely mélypontra került.",
        None,
        "A költségvetés az igazságosság költségvetése.",
        None,
        "A jelentés elfogadása során kisebbségben maradt bizottsági tagok véleményét a jelentés",
        "függeléke tartalmazza."))
    assert r["opinion"] == (
        "2026-ban az új kormány romokban heverő országot örökölt meg, amely mélypontra került."
        "\n\nA költségvetés az igazságosság költségvetése.")
    assert r["minority"] is True


def test_the_minority_opinions_scanned_appendix_is_located_not_read():
    r = parse(page(*COVER, "A jelentés elfogadása során kisebbségben maradt bizottsági tagok"),
              page("Tisztelt Eln.ök Ur!", "- a bizottság nem támogatja", number=1, scan=True))
    assert r["scan"] is False and r["minorityPage"] == 2
    assert r["unread"] == 0


# --- the points ------------------------------------------------------------------

def test_point_fields_text_and_positions():
    r = parse(page(*COVER, "MELLÉKLET", None, *POINT_1, None, *VERDICT_1))
    [p] = r["points"]
    assert p["n"] == "1"
    assert p["refs"] == [["1127/5", "1"], ["1127/6", "2"]]
    assert p["submitters"] == [{"name": "Dr. Bóka János", "faction": "Fidesz"},
                               {"name": "Dr. Vejkey Imre", "faction": "KDNP"}]
    assert (p["target"], p["kind"]) == ("3. § (2) bekezdés", "módosítás")
    assert [s for s in p["segments"] if s[0] != "eq"] == [["del", "harminc"], ["ins", "hatvan"]]
    assert p["related"] == ["2", "7"] and "notes" not in p
    assert p["positions"] == {"committee": {"code": "rejected"},
                              "presenter": {"code": "disagrees"},
                              "government": {"code": "absent"}}


@pytest.mark.parametrize("said, code", [
    ("támogatja", "supported"), ("nem támogatja", "rejected"),
    ("változtatásokkal tartja fent", "modified"), ("nem támogatj a", "rejected"),
    ("nem támo_gfil.i~", "rejected"), ("később dönt", "other")])
def test_committee_position_codes(said, code):
    r = parse(page(*POINT_1, None, ("- a bizottság", said)))
    got = r["points"][0]["positions"]["committee"]
    assert got["code"] == code
    # The document's own words are kept only where no code stands for them.
    assert got.get("text") == (said if code == "other" else None)


def test_a_point_split_by_page_breaks():
    """The submitters run over one page's foot, the text over another's, and the
    decision's rows stand on the page after their lead-in."""
    r = parse(
        page("Háttéranyagpont sorszáma: 91.", "Benyújtó: Dr. Bóka János (Fidesz), Balla György",
             number=0),
        page("(Fidesz), Molnárné Dr. Lezsák Anna (Fidesz)", "Módosítópont: T/950/162/1.",
             "Törvényjavaslat érintett rendelkezése: 1. melléklet XVI. Fejezet 10. Cím 1. Alcím",
             "2. Jogcímcsoport új 3. Jogcím", "Módosítás jellege: kiegészítés", None, None,
             "{+3 Déli Körvasút+}", number=1),
        page("{+4 Másik sor+}", "A módosító javaslatot(tal):", number=2),
        page(("- a bizottság", "támogatja"), ("- az előterjesztő (képviselője)", "egyetért"),
             number=3))
    [p] = r["points"]
    assert [s["name"] for s in p["submitters"]] == [
        "Dr. Bóka János", "Balla György", "Molnárné Dr. Lezsák Anna"]
    assert p["target"].endswith("1. Alcím 2. Jogcímcsoport új 3. Jogcím")
    assert p["page"] == 1                                  # where it starts, from 1
    assert p["segments"][0][0] == "ins" and "Másik sor" in p["segments"][-1][1]
    assert p["positions"] == {"committee": {"code": "supported"},
                              "presenter": {"code": "agrees"}}


def test_a_note_other_than_the_related_points_is_kept():
    r = parse(page(*POINT_1[:9], "T/1127/4/1. sz.",
                   "Megjegyzés a HHSZ 42. § b) pontja alapján:",
                   "1. A módosító javaslat túlterjeszkedik.", None, *VERDICT_1))
    [note] = r["points"][0]["notes"]
    assert note.startswith("Megjegyzés a HHSZ 42. § b)") and "túlterjeszkedik" in note


def test_a_point_thrown_out_under_the_house_rules():
    """T/1114/8: no position rows, but a sentence — which is a decision, and no
    part of the note above it."""
    for said in (("A bizottság döntése: a módosító javaslat nem felel meg a házszabályi",
                  "rendelkezéseknek."),
                 ("A módosító javaslat a bizottság álláspontja szerint nem felel meg a",
                  "házszabályi rendelkezéseknek .")):
        r = parse(page(*POINT_1[:9],
                       "Megjegyzés: A módosító indítvány jogtechnikai pontosítása szükséges.", *said))
        [p] = r["points"]
        assert p["positions"] == {"committee": {"code": "inadmissible"}}
        assert p["notes"] == ["A módosító indítvány jogtechnikai pontosítása szükséges."]
        assert "bizottság" not in "".join(t for _, t in p["segments"])


def test_a_point_found_to_comply_keeps_its_vote():
    r = parse(page(*POINT_1[:9], "Megjegyzés: A bizottság döntése: a módosító pont megfelel a "
                   "házszabályi rendelkezéseknek.", *VERDICT_1))
    [p] = r["points"]
    assert p["positions"]["committee"]["code"] != "inadmissible"
    assert p["notes"] == ["A bizottság döntése: a módosító pont megfelel a házszabályi rendelkezéseknek."]


def test_a_sentence_about_the_committee_is_not_a_decision():
    r = parse(page(
        "A Bizottság – a határozati házszabályi rendelkezésektől való eltérés alapján – az",
        "általa megfogalmazott módosítást tartalmazó összegző módosító javaslatot nyújt be."))
    assert r["unread"] == 0 and r["ownMotion"] is True


def test_submitters():
    parse_submitters = reports.parse_submitters
    assert parse_submitters("Hajdu László (DK) és Bősz Anett (DK)") == [
        {"name": "Hajdu László", "faction": "DK"}, {"name": "Bősz Anett", "faction": "DK"}]
    # A committee's own name holds commas and an "és".
    assert parse_submitters(
        "Művelődési, Sport és Ifjúsági Bizottság, Igazságügyi és Alkotmányügyi Bizottság") == [
        {"name": "Művelődési, Sport és Ifjúsági Bizottság", "committee": True},
        {"name": "Igazságügyi és Alkotmányügyi Bizottság", "committee": True}]


def test_a_scan_gives_its_decisions_but_no_diff():
    r = parse(page(
        "Benyújtó : Hende Csaba elnök", None, None, "Melléklet", None,
        "Háttéranyagpont sorszáma : 2 .", "Benyújtó : Ikotity István (LMP )",
        "Módosítópont : T/ 12722/6/l .", "Törvényjavaslat érintett rendelkezése : Új 13. §",
        "Módosítás jellege : kiegészítés", None, None, "13. § szöveg", None, None,
        ("A módosító javaslatot (tal) : - a bizottság", "nem támogatj a"),
        ("- az el őterjeszt ő (képvisel ője)", "nem ért egyet"), scan=True))
    [p] = r["points"]
    assert r["scan"] is True and "segments" not in p
    assert p["n"] == "2" and p["refs"] == [["12722/6", "1"]]
    assert p["submitters"] == [{"name": "Ikotity István", "faction": "LMP"}]
    assert p["positions"] == {"committee": {"code": "rejected"},
                              "presenter": {"code": "disagrees"}}


def test_the_layout_before_the_template_is_counted_not_guessed():
    r = parse(page(
        "1. Dr. Pósán László képviselő a törvényjavaslat 7. §-ának a következő módosítását",
        "javasolja:", ("- a bizottság", "támogatja"), None,
        "2. Másik képviselő a törvényjavaslat 8. §-ának elhagyását javasolja:",
        ("- a bizottság", "nem támogatja"), scan=True))
    assert r["points"] == [] and r["unread"] == 2


# --- the stage --------------------------------------------------------------------

URL = "https://www.parlament.hu/irom43/01127/01127-%04d.pdf"


def _registry(numbers=(9,)):
    return {"meta": {"cycle": 43}, "data": [{
        "billId": "b1", "billNumber": "T/1127", "detail": {"motions": [
            {"iromanyId": f"r{n}", "billNumber": f"1127/{n}", "billNumberSort": 1127000 + n,
             "type": "Bizottsági jelentés részletes vitáról" if n % 2 else "Összegző jelentés",
             "submittedDate": f"2026-11-{n:02d}T12:00:00Z", "textUrl": URL % n,
             "sponsors": [{"personID": None, "committeeId": "c1",
                           "label": "Igazságügyi és Alkotmányügyi Bizottság"}]}
            for n in numbers] + [
            {"iromanyId": "m5", "billNumber": "1127/5", "type": "Módosító javaslat",
             "textUrl": URL % 5, "sponsors": [
                 {"personID": "p-boka", "committeeId": None, "label": "Bóka János (Fidesz)"},
                 {"personID": "p-vejkey", "committeeId": None, "label": "Dr. Vejkey Imre (KDNP)"}]}]}}]}


class _Http:
    def __init__(self, fail=()):
        self.fetched, self.fail = [], set(fail)

    def get_capped(self, url, *, max_bytes, headers=None):
        self.fetched.append(url)
        data = None if url in self.fail else b"%PDF-1.7"
        return types.SimpleNamespace(data=data, status=200 if data else 503,
                                     over_cap=False, content_type="application/pdf")

    def polite_sleep(self):
        pass


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setattr(stage.pdftext, "available", lambda: True)
    monkeypatch.setattr(stage, "extract", lambda pdf: page(
        *COVER, "MELLÉKLET", None, *POINT_1, None, *VERDICT_1))
    p = Paths(tmp_path)
    p.ensure()
    return p


def test_stage_links_submitters_by_the_motion_they_tabled(paths):
    out = stage.fetch_reports(_Http(), paths, 43, _registry())
    [r] = out["data"]
    assert (r["reportId"], r["billId"], r["number"], r["kind"]) == ("r9", "b1", "1127/9", "debate")
    assert r["committeeId"] == "c1"
    # The registry's label carries the faction, and not always the "Dr.".
    names = [(s["name"], s.get("personID")) for s in r["points"][0]["submitters"]]
    assert names == [("Dr. Bóka János", "p-boka"), ("Dr. Vejkey Imre", "p-vejkey")]
    assert out["meta"]["counts"]["rejected"] == 1


def test_stage_fetches_a_report_once(paths):
    first, again = _Http(), _Http()
    a = stage.fetch_reports(first, paths, 43, _registry())
    b = stage.fetch_reports(again, paths, 43, _registry())
    assert len(first.fetched) == 1 and again.fetched == []
    assert a["data"] == b["data"]
    assert stage.fetch_reports(None, paths, 43, _registry())["data"] == a["data"]


def test_stage_limit_takes_the_newest_and_leaves_the_rest_pending(paths):
    out = stage.fetch_reports(_Http(), paths, 43, _registry((3, 9, 4)), limit=2)
    assert [r["number"] for r in out["data"]] == ["1127/9", "1127/4"]
    assert out["meta"]["counts"]["pending"] == 1


def test_a_forced_pass_past_its_limit_keeps_what_is_stored(paths):
    stage.fetch_reports(_Http(), paths, 43, _registry((3, 9)))
    http = _Http(fail={URL % 9})
    out = stage.fetch_reports(http, paths, 43, _registry((3, 9)), limit=1, force=True)
    # The one it refetched failed: its stored reading stands too.
    assert len(http.fetched) == 1 and len(out["data"]) == 2
    assert out["meta"]["counts"]["errors"] == 0


def test_a_report_that_cannot_be_fetched_keeps_its_row_and_is_retried(paths):
    out = stage.fetch_reports(_Http(fail={URL % 9}), paths, 43, _registry())
    assert out["data"][0]["error"] == "HTTP 503" and out["data"][0]["url"] == URL % 9
    assert "error" not in stage.fetch_reports(_Http(), paths, 43, _registry())["data"][0]


def test_without_pymupdf_the_previous_output_stands(paths, monkeypatch):
    stage.save_reports(paths, 43, stage.fetch_reports(_Http(), paths, 43, _registry()))
    monkeypatch.setattr(stage.pdftext, "available", lambda: False)
    http = _Http()
    out = stage.fetch_reports(http, paths, 43, _registry())
    assert http.fetched == [] and len(out["data"][0]["points"]) == 1


def test_sync_pass_is_idle_until_a_new_report_is_filed(paths):
    from parlamonitor.sync import _sync_committee_reports
    state: dict = {}

    def run(http, numbers):
        paths.bills_file(43).write_text(json.dumps(_registry(numbers)), encoding="utf-8")
        return _sync_committee_reports(http, paths, 43, state, force=False, limit=1)

    assert run(_Http(), (9, 3))["pending"] == 1
    assert run(_Http(), (9, 3))["pending"] == 0        # the backlog's next slice
    idle = _Http()
    assert run(idle, (9, 3)) is False and idle.fetched == []
    assert run(_Http(), (9, 3, 7))["fetched"] == 1


def test_extract_marks_the_scanned_pages(tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    doc = pymupdf.open()
    digital = doc.new_page()
    digital.insert_text((57, 100), "Az ülés időpontja: 2026. 11. 30.", fontsize=12)
    scanned = doc.new_page()
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 60, 85))
    pix.clear_with(255)
    scanned.insert_image(scanned.rect, pixmap=pix)
    scanned.insert_text((57, 100), "Kisebbségi vélemény", fontsize=12)
    lines = stage.extract(doc.tobytes())
    assert [(ln["page"], bool(ln.get("scan"))) for ln in lines] == [(0, False), (1, True)]
    assert lines[1]["x1"] > lines[1]["x0"]
