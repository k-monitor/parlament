"""Offline tests for the EVNYR asset-declaration stage (parlamonitor/declarations).

Focus: the XML snapshot's shape, and the one thing in it easiest to get quietly
wrong. A section whose lists are all empty (``<gazdasagiErdekeltseg>`` holding
only its ``<nyilatkozattetelHelye>``, as most real declarations' does) looks
exactly like a list with one entry, so a parser that goes by shape alone serves
the place of declaration as a one-item list on most profiles. The fixtures copy
the export's real element names and nesting (2026-12-21 snapshot); the values
are invented.

The records must also come out as the old CSV export's did (same content paths,
the short type), so that nothing downstream of the registry notices the switch.

Nothing here touches the network.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET

from parlamonitor import sync
from parlamonitor.config import Paths
from parlamonitor.declarations import evnyr, scrape
from parlamonitor.http_client import CappedFetch

DID = "01a094a2-46a7-7682-902d-246b1106cd51"
OTHER = "f3c1d2e4-0000-4000-8000-00000000abcd"
DECOY = "9e9e9e9e-0000-4000-8000-000000000000"

# Three properties, one car, two cash entries, a membership beside the place of
# declaration, a multi-line text, and the empty sections the export always writes.
MINTA_VALUES = (
    "<ingatlanok><telepules>Budapest XVIII. kerület </telepules>"
    "<alapterulet>292m2</alapterulet><tulajdoniHanyad>28/100</tulajdoniHanyad>"
    "</ingatlanok>"
    "<ingatlanok><telepules>Budapest IV. kerület</telepules>"
    "<tulajdoniHanyad>1/2</tulajdoniHanyad></ingatlanok>"
    "<ingatlanok><telepules>Budapest XIII. kerület</telepules>"
    "<tulajdoniHanyad></tulajdoniHanyad></ingatlanok>"
    "<nagyErtekuIngosagok><szemelygepjarmuvek><jarmuTipusa>VW Golf</jarmuTipusa>"
    "<szerzesIdeje>2015-11-18</szerzesIdeje></szemelygepjarmuvek>"
    "</nagyErtekuIngosagok>"
    "<kovetelesek><keszpenz><osszeg>34632 </osszeg>"
    "<atvaltasiArfolyam>1 EUR=364,55</atvaltasiArfolyam></keszpenz>"
    "<keszpenz><osszeg>31128</osszeg></keszpenz></kovetelesek>"
    "<tartozasok/>"
    "<egyebKozlendok>Egy sor,\nmásik sor.</egyebKozlendok>"
    "<jovedelemnyilatkozat/>"
    "<gazdasagiErdekeltseg><tagsagok><szervezetNeve>Tőzsdei rt.</szervezetNeve>"
    "</tagsagok><nyilatkozattetelHelye>Budapest</nyilatkozattetelHelye>"
    "</gazdasagiErdekeltseg>"
)
# A declaration with nothing filled in, as the export writes one.
EMPTY_VALUES = (
    "<nagyErtekuIngosagok/><kovetelesek/><tartozasok/>"
    "<egyebKozlendok></egyebKozlendok><jovedelemnyilatkozat/>"
    "<gazdasagiErdekeltseg><nyilatkozattetelHelye></nyilatkozattetelHelye>"
    "</gazdasagiErdekeltseg>"
)


def _decl(did: str, nev: str, typ: str, finalized: str, values: str = "",
          extra: str = "") -> str:
    # The export's own order: id, finalisation, schema, values, then the rest
    # of the header.
    return (f"<nyilatkozat><id>{did}</id><veglegesites>{finalized}</veglegesites>"
            f"<schemaVersion>1</schemaVersion><values>{values}</values>"
            f"<nev>{nev}</nev><szervezet>Országgyűlés Hivatala</szervezet>"
            f"<tisztseg>Országgyűlési képviselő</tisztseg>"
            f"<nyilatkozatTipusa>{typ}</nyilatkozatTipusa>"
            f"<vagyoniAllapotNapja>2026-09-01</vagyoniAllapotNapja>{extra}"
            f"</nyilatkozat>")


DECLS = [
    dict(did=DID, nev="DR. MINTA ISTVÁN", typ="Nyitó vagyonnyilatkozat",
         finalized="2026-09-20T11:48:04", values=MINTA_VALUES),
    dict(did=OTHER, nev="KISS ÉVA", typ="Éves rendszeres vagyonnyilatkozat",
         finalized="2026-09-25T08:00:00", values=EMPTY_VALUES),
]


def _xml(decls: list[dict] = DECLS) -> bytes:
    return ("<nyilatkozatok>" + "".join(_decl(**d) for d in decls)
            + "</nyilatkozatok>").encode("utf-8")


HOME = ('<a href="/media/napi/xml-snapshot/vagyonnyilatkozatok_napi_adatok_'
        '2026-09-30_01-00.xml">old</a> ... "href":"/media/napi/xml-snapshot/'
        'vagyonnyilatkozatok_napi_adatok_2026-10-01_01-00.xml" ... '
        '"href":"/media/napi/xlsx-snapshot/vagyonnyilatkozatok_napi_adatok_'
        '2026-10-02_01-00.xlsx"')


def _page(did: str, stamp: str = "20260929") -> str:
    # A link to some other declaration's PDF first, which must not be taken.
    return (f'<a href="/media/nyilatkozat/9/e/9/{DECOY}/x.pdf">x</a>'
            f'<dap-ds-button variant="subtle" href="/media/nyilatkozat/'
            f'{did[0]}/{did[1]}/{did[2]}/{did}/vagyonnyilatkozat_{stamp}_minta.pdf">')


def _refused(data) -> bool:
    try:
        evnyr.parse_xml(data)
    except ValueError:
        return True
    return False


# --- the parser ---------------------------------------------------------------

def test_each_list_entry_is_its_own_element():
    decl = next(d for d in evnyr.parse_xml(_xml()) if d["id"] == DID)
    c = decl["content"]
    assert c["ingatlanok"] == [
        {"telepules": "Budapest XVIII. kerület", "alapterulet": "292m2",
         "tulajdoniHanyad": "28/100"},
        {"telepules": "Budapest IV. kerület", "tulajdoniHanyad": "1/2"},
        # An empty field is dropped, not served as "".
        {"telepules": "Budapest XIII. kerület"}]
    assert c["nagyErtekuIngosagok.szemelygepjarmuvek"] == [
        {"jarmuTipusa": "VW Golf", "szerzesIdeje": "2015-11-18"}]
    assert [x["osszeg"] for x in c["kovetelesek.keszpenz"]] == ["34632", "31128"]
    # Empty sections and lists are left out rather than served as [] or "".
    assert not any(p.startswith(("tartozasok", "jovedelemnyilatkozat")) for p in c)


def test_header_fields_and_single_values():
    decls = evnyr.parse_xml(_xml())
    assert [d["id"] for d in decls] == [DID, OTHER]
    d = decls[0]
    assert (d["name"], d["organisation"], d["office"], d["finalizedAt"],
            d["schemaVersion"], d["assetsAsOf"]) == (
        "DR. MINTA ISTVÁN", "Országgyűlés Hivatala", "Országgyűlési képviselő",
        "2026-09-20T11:48:04", "1", "2026-09-01")
    assert d["modifiedAt"] is None
    # The type in the CSV's short form, which the profile's labels key on.
    assert (d["type"], decls[1]["type"]) == ("Nyitó", "Éves rendszeres")
    # A field of a section that also holds lists is one value, not a list...
    assert d["content"]["gazdasagiErdekeltseg.nyilatkozattetelHelye"] == "Budapest"
    # ...while the section's lists stay lists.
    assert d["content"]["gazdasagiErdekeltseg.tagsagok"] == [
        {"szervezetNeve": "Tőzsdei rt."}]
    assert d["content"]["egyebKozlendok"] == "Egy sor,\nmásik sor."
    # Header fields are not content too.
    assert not {"nev", "vagyoniAllapotNapja", "id"} & d["content"].keys()
    # A declaration with nothing filled in has empty content, not a crash.
    assert decls[1]["content"] == {}


def test_a_section_with_only_its_own_value_is_still_a_section():
    """No declaration in this file fills a list under gazdasagiErdekeltseg, so
    its shape alone would make it a one-entry list. It is a section."""
    values = ("<ingatlanok><telepules>Pécs</telepules></ingatlanok>"
              "<gazdasagiErdekeltseg><nyilatkozattetelHelye>Pécs"
              "</nyilatkozattetelHelye></gazdasagiErdekeltseg>")
    [d] = evnyr.parse_xml(_xml([{**DECLS[0], "values": values}]))
    assert d["content"] == {
        # A list with a single entry is still a list...
        "ingatlanok": [{"telepules": "Pécs"}],
        # ...and a section's own value is still one value.
        "gazdasagiErdekeltseg.nyilatkozattetelHelye": "Pécs"}


def test_a_new_section_is_recognised_from_any_declaration_that_fills_it():
    full = ("<ujSzakasz><tetelek><nev>X</nev></tetelek>"
            "<hely>Győr</hely></ujSzakasz>")
    bare = "<ujSzakasz><hely>Szeged</hely></ujSzakasz>"
    a, b = evnyr.parse_xml(_xml([{**DECLS[0], "values": full},
                                 {**DECLS[1], "values": bare}]))
    assert a["content"] == {"ujSzakasz.tetelek": [{"nev": "X"}],
                            "ujSzakasz.hely": "Győr"}
    assert b["content"] == {"ujSzakasz.hely": "Szeged"}


def test_a_field_added_beside_values_lands_as_content():
    [d] = evnyr.parse_xml(_xml([{**DECLS[1], "extra": "<megjegyzes>Új</megjegyzes>"}]))
    assert d["content"] == {"megjegyzes": "Új"}


def test_layout_whitespace_and_a_namespace_change_nothing():
    plain = evnyr.parse_xml(_xml())
    root = ET.fromstring(_xml())
    ET.indent(root)
    assert evnyr.parse_xml(ET.tostring(root, encoding="utf-8")) == plain
    namespaced = _xml().replace(b"<nyilatkozatok>",
                                b'<nyilatkozatok xmlns="urn:x-evnyr">', 1)
    assert evnyr.parse_xml(namespaced) == plain


def test_declarations_without_a_usable_id_are_skipped():
    decls = [{**DECLS[0], "did": ""}, {**DECLS[1], "did": "x y"}, DECLS[1],
             {**DECLS[1], "nev": "DUPLICATE"}]
    assert [(d["id"], d["name"]) for d in evnyr.parse_xml(_xml(decls))] == [
        (OTHER, "KISS ÉVA")]


def test_a_file_that_is_not_the_export_is_refused():
    assert _refused(b"id,nev\n1,A\n")                      # the old CSV
    assert _refused(b"<html><body>maintenance</body></html>")
    assert _refused(b"<nyilatkozatok><nyilatkozat>")       # truncated
    assert _refused(b'<!DOCTYPE x [<!ENTITY a "aaaa">]><nyilatkozatok>&a;'
                    b"</nyilatkozatok>")
    assert evnyr.parse_xml(b"<nyilatkozatok/>") == []


def test_the_newest_snapshot_link_and_its_time():
    url = evnyr.snapshot_url(HOME)
    # The XML, never the (newer-named) XLSX beside it.
    assert url == (evnyr.HOST + "/media/napi/xml-snapshot/"
                   "vagyonnyilatkozatok_napi_adatok_2026-10-01_01-00.xml")
    assert evnyr.snapshot_time(url) == "2026-10-01T01:00"
    assert evnyr.snapshot_url("<html>nothing here</html>") is None
    # A CSV-era link alone is no snapshot any more.
    assert evnyr.snapshot_url('href="/media/napi/csv-snapshot/v_2026-10-01_01-00.csv"') is None


def test_the_pdf_link_is_the_declarations_own():
    assert evnyr.pdf_url(_page(DID), DID) == (
        f"{evnyr.HOST}/media/nyilatkozat/0/1/a/{DID}/vagyonnyilatkozat_20260929_minta.pdf")
    assert evnyr.pdf_url("<html>no button</html>", DID) is None


# --- fetching -------------------------------------------------------------------

class FakeHttp:
    """Stands in for HttpClient: a home page, an XML snapshot, declaration pages."""

    def __init__(self, home=HOME, decls=DECLS):
        self.home = home
        self.xml = _xml(decls)
        self.pages = {DID: _page(DID), OTHER: _page(OTHER)}
        self.calls: list[str] = []

    def get_text(self, url, **kw):
        self.calls.append(url)
        if url == evnyr.HOME_URL:
            return self.home
        did = url.rsplit("/", 1)[-1]
        return self.pages.get(did, "<html>404</html>")

    def get_capped(self, url, *, max_bytes=0, headers=None):
        self.calls.append(url)
        return CappedFetch(data=self.xml, content_type="application/xml",
                           status=200, over_cap=False)

    def polite_sleep(self):
        pass


def test_first_run_reads_the_snapshot_and_every_page():
    http = FakeHttp()
    reg = scrape.fetch_declarations(http)
    assert len(http.calls) == 4          # home, xml, two pages
    assert reg["meta"]["count"] == 2 and reg["meta"]["snapshotAt"] == "2026-10-01T01:00"
    # Newest first.
    assert [d["id"] for d in reg["data"]] == [OTHER, DID]
    d = next(d for d in reg["data"] if d["id"] == DID)
    assert d["url"] == f"{evnyr.HOST}/nyilatkozat/{DID}"
    assert d["pdfUrl"].endswith("vagyonnyilatkozat_20260929_minta.pdf")


def test_an_idle_poll_is_one_request():
    first = scrape.fetch_declarations(FakeHttp())
    http = FakeHttp()
    again = scrape.fetch_declarations(http, previous=first)
    assert http.calls == [evnyr.HOME_URL]
    assert again["data"] == first["data"] and again["meta"]["snapshotReused"] is True


def test_a_csv_era_registry_keeps_its_pdf_links():
    """The first run on the XML export reads the snapshot (the file on record
    names a CSV) but no page of a declaration it already holds unchanged."""
    first = scrape.fetch_declarations(FakeHttp())
    meta = dict(first["meta"])
    meta["csvUrl"] = meta.pop("snapshotUrl").replace("xml", "csv")
    meta["csvReused"] = meta.pop("snapshotReused")
    old = {"meta": meta, "data": first["data"]}
    http = FakeHttp()
    reg = scrape.fetch_declarations(http, previous=old)
    assert http.calls == [evnyr.HOME_URL, evnyr.snapshot_url(HOME)]
    assert reg["meta"]["snapshotReused"] is False
    assert [d["pdfUrl"] for d in reg["data"]] == [d["pdfUrl"] for d in first["data"]]


def test_a_new_snapshot_rereads_only_the_changed_declaration():
    first = scrape.fetch_declarations(FakeHttp())
    decls = [DECLS[0], {**DECLS[1], "finalized": "2026-09-30T10:00:00"}]
    # KISS ÉVA corrected hers.
    http = FakeHttp(home=HOME.replace("2026-10-01", "2026-10-02"), decls=decls)
    http.pages[OTHER] = _page(OTHER, stamp="20261001")
    reg = scrape.fetch_declarations(http, previous=first)
    assert [c for c in http.calls if "/nyilatkozat/" in c] == [
        f"{evnyr.HOST}/nyilatkozat/{OTHER}"]
    other = next(d for d in reg["data"] if d["id"] == OTHER)
    assert other["pdfUrl"].endswith("vagyonnyilatkozat_20261001_minta.pdf")


def test_the_page_limit_leaves_the_rest_for_later():
    http = FakeHttp()
    reg = scrape.fetch_declarations(http, page_limit=1)
    assert reg["meta"]["pagesFetched"] == 1 and reg["meta"]["pdfPending"] == 1
    pending = [d for d in reg["data"] if d["pdfCheckedAt"] is None]
    assert len(pending) == 1 and pending[0]["pdfUrl"] is None
    # The next run reads only the page it skipped.
    http = FakeHttp()
    again = scrape.fetch_declarations(http, previous=reg, page_limit=1)
    assert len([c for c in http.calls if "/nyilatkozat/" in c]) == 1
    assert all(d["pdfUrl"] for d in again["data"])


def test_a_page_without_a_pdf_is_not_asked_about_on_every_poll():
    http = FakeHttp()
    http.pages[OTHER] = "<html>no button yet</html>"
    first = scrape.fetch_declarations(http)
    assert first["meta"]["pdfMissing"] == 1
    http = FakeHttp()
    scrape.fetch_declarations(http, previous=first)        # same snapshot
    assert http.calls == [evnyr.HOME_URL]
    http = FakeHttp(home=HOME.replace("2026-10-01", "2026-10-02"))
    scrape.fetch_declarations(http, previous=first)        # next day: ask again
    assert f"{evnyr.HOST}/nyilatkozat/{OTHER}" in http.calls


def test_a_home_page_without_a_snapshot_fails_loudly():
    try:
        scrape.fetch_declarations(FakeHttp(home="<html>redesigned</html>"))
    except RuntimeError:
        return
    raise AssertionError("expected RuntimeError")


# --- the sync step --------------------------------------------------------------

def test_sync_skips_a_same_content_snapshot_without_rewriting(tmp_path):
    """A new day's snapshot with the same contents leaves the file alone (the
    loader would copy the DB to reload it), yet is not downloaded again."""
    paths = Paths(tmp_path)
    paths.ensure()
    state: dict = {}
    assert sync._sync_asset_declarations(paths, FakeHttp(), state, force=False) is True
    written = paths.asset_declarations_file().stat().st_mtime_ns

    state["assetDeclarations"]["ts"] = 0           # cadence elapsed
    next_day = HOME.replace("2026-10-01", "2026-10-02")
    http = FakeHttp(home=next_day)
    assert sync._sync_asset_declarations(paths, http, state, force=False) is False
    assert paths.asset_declarations_file().stat().st_mtime_ns == written
    assert state["assetDeclarations"]["snapshotUrl"].endswith("2026-10-02_01-00.xml")

    state["assetDeclarations"]["ts"] = 0
    http = FakeHttp(home=next_day)
    assert sync._sync_asset_declarations(paths, http, state, force=False) is False
    assert http.calls == [evnyr.HOME_URL]


def test_sync_respects_its_cadence_but_drains_a_backlog(tmp_path, monkeypatch):
    paths = Paths(tmp_path)
    paths.ensure()
    state: dict = {}
    monkeypatch.setattr(sync, "DECLARATION_PAGES_PER_SYNC", 1)
    assert sync._sync_asset_declarations(paths, FakeHttp(), state, force=False) is True
    assert state["assetDeclarations"]["pending"] == 1
    # Within the cadence, but a page is still unread: the pass runs anyway.
    http = FakeHttp()
    assert sync._sync_asset_declarations(paths, http, state, force=False) is True
    assert state["assetDeclarations"]["pending"] == 0
    # Nothing left: within the cadence, nothing is asked at all.
    http = FakeHttp()
    assert sync._sync_asset_declarations(paths, http, state, force=False) is False
    assert http.calls == []


def test_an_empty_snapshot_never_replaces_a_full_one(tmp_path):
    paths = Paths(tmp_path)
    paths.ensure()
    state: dict = {}
    sync._sync_asset_declarations(paths, FakeHttp(), state, force=False)
    state["assetDeclarations"]["ts"] = 0
    http = FakeHttp(home=HOME.replace("2026-10-01", "2026-10-02"), decls=[])
    assert sync._sync_asset_declarations(paths, http, state, force=False) is False
    kept = json.loads(paths.asset_declarations_file().read_text(encoding="utf-8"))
    assert kept["meta"]["count"] == 2
