"""The archive (app/archive.py, SEO-11): the complete lists by kind and cycle.

What they are for is that everything the sitemap offers a crawler is also *linked* from
a page of the site, so that is what is tested: nothing missing, nothing twice, and no
address offered that does not answer.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest

from app import archive, og, seo
from app.config import settings
from tests.test_og import _canonical, _jsonld, _meta, og_client, spa_client  # noqa: F401
from tests.test_seo import _locs, seo_client  # noqa: F401

LOCALES = Path(__file__).resolve().parents[2] / "frontend" / "src" / "locales"
BASE = "https://parlamonitor.k-monitor.hu"


def _links(html: str) -> list[str]:
    return re.findall(r'<a href="([^"]+)"', html)


def _rows(client) -> list[str]:
    """Every row of every archive page, by its path."""
    out = []

    def collect(page):
        for g in page["groups"]:
            out.extend(r["path"] for r in g.get("rows", []))
            for m in g.get("months", []):
                collect(client.get("/api/v1" + m["path"]).json())

    for k in client.get("/api/v1/archive").json()["kinds"]:
        for c in k["cycles"]:
            collect(client.get(f"/api/v1/archive/{k['kind']}/{c['cycle']}").json())
    return out


def test_everything_in_the_sitemap_is_linked_from_the_archive(seo_client):  # noqa: F811
    listed = _rows(seo_client)
    assert listed
    for section in ("sessions", "bills", "documents", "votes", "committees",
                    "committee-minutes"):
        offered = [u.removeprefix(BASE) for u in _locs(
            seo_client.get(f"/sitemap-{section}-1.xml").text)]
        assert offered, section
        assert set(offered) <= set(listed), section
    # A person is listed once per cycle they had a part in; anything else, once.
    others = [p for p in listed if "/committees/" in p
              or not p.startswith("/representatives/")]
    assert len(others) == len(set(others))


def test_the_counts_are_those_of_the_lists(client):
    for k in client.get("/api/v1/archive").json()["kinds"]:
        for c in k["cycles"]:
            page = client.get(f"/api/v1/archive/{k['kind']}/{c['cycle']}").json()
            assert page["total"] == c["count"] == sum(
                g["count"] for g in page["groups"])
            for g in page["groups"]:
                assert g["count"] == (sum(m["count"] for m in g.get("months", []))
                                      + len(g.get("rows", [])))


def test_every_address_offered_answers(spa_client, seo_client):  # noqa: F811
    """The sitemap's archive addresses are real, self-canonical, indexable pages with a
    title of their own, and so is every archive page they link on to."""
    paths = [u.removeprefix(BASE) for u in _locs(
        seo_client.get("/sitemap-archive-1.xml").text)]
    assert paths and len(paths) == len(set(paths))
    titles = set()
    for path in paths:
        r = spa_client.get(path)
        assert r.status_code == 200, path
        assert _canonical(r.text) == BASE + path
        assert "noindex" not in r.text
        titles.add(_meta(r.text)["title"])
        for link in _links(r.text):
            if link.startswith("/archive/"):
                assert spa_client.get(link).status_code == 200, (path, link)
    assert len(titles) == len(paths)


def test_the_page_and_the_api_list_the_same_things(og_client, client):  # noqa: F811
    for k in client.get("/api/v1/archive").json()["kinds"]:
        for c in k["cycles"]:
            path = f"/archive/{k['kind']}/{c['cycle']}"
            page = client.get("/api/v1" + path).json()
            html = og_client.get(path).text
            for g in page["groups"]:
                for row in g.get("rows", []) + g.get("months", []):
                    assert f'<a href="{row["path"]}">' in html
            assert f"<h1>{og._esc(archive.heading(page))}</h1>" in html


def test_a_list_the_browse_page_already_is_points_there(og_client, client):  # noqa: F811
    """`/representatives` names the whole current House. A second address with the same
    names would only compete with it."""
    index = {k["kind"]: k for k in client.get("/api/v1/archive").json()["kinds"]}
    newest = index["representatives"]["cycles"][0]
    assert newest["path"] == "/representatives"
    html = og_client.get(f"/archive/representatives/{newest['cycle']}").text
    assert _canonical(html) == BASE + "/representatives"
    # The bills page shows the newest fifty only, so there the list is a page.
    bills = index["bills"]["cycles"][0]
    assert bills["path"] == f"/archive/bills/{bills['cycle']}"


@pytest.mark.parametrize("path", [
    "/archive/bills", "/archive/nosuch/43", "/archive/bills/99", "/archive/bills/x",
    "/archive/bills/43/2026-06", "/archive/votes/43/1990-01", "/archive/votes/43/2026-13",
    "/archive/votes/43/%25", "/archive/bills/99999999999999999999"])
def test_no_page_where_there_is_no_list(spa_client, client, path):  # noqa: F811
    r = spa_client.get(path)
    assert r.status_code == 404
    assert "noindex" in r.text
    assert client.get("/api/v1" + path).status_code == 404


def test_an_undated_item_is_listed_on_its_cycles_page(db_path, client):
    """It has no month to be found under."""
    with sqlite3.connect(db_path) as db:
        db.execute("INSERT INTO vote (id, period_number, subject) "
                   "VALUES ('undated', 43, 'x')")
    page = client.get("/api/v1/archive/votes/43").json()
    last = page["groups"][-1]
    assert last["key"] is None
    assert [r["path"] for r in last["rows"]] == ["/votes/undated"]


def test_a_disabled_module_leaves_the_archive(spa_client, seo_client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "enabled_modules", ["proceedings", "bills"])
    kinds = [k["kind"] for k in seo_client.get("/api/v1/archive").json()["kinds"]]
    assert kinds == ["sessions", "bills", "documents"]
    assert seo_client.get("/api/v1/archive/votes/43").status_code == 404
    assert spa_client.get("/archive/votes/43").status_code == 404
    assert "/archive/votes" not in seo_client.get("/sitemap-archive-1.xml").text


def test_a_cycle_outside_the_window_is_not_in_the_archive(client, monkeypatch):
    monkeypatch.setattr(type(settings), "site_periods", property(lambda self: (42,)))
    for k in client.get("/api/v1/archive").json()["kinds"]:
        assert [c["cycle"] for c in k["cycles"]] == [42]
    assert client.get("/api/v1/archive/bills/43").status_code == 404


def test_the_way_in(spa_client):  # noqa: F811
    """The hub is in every browse page's navigation, and each links to its own lists."""
    hub = spa_client.get("/archive")
    assert hub.status_code == 200 and "noindex" not in hub.text
    assert "/archive/bills/43" in _links(hub.text)
    bills = _links(spa_client.get("/bills").text)
    assert "/archive" in bills and "/archive/bills/43" in bills
    assert "/archive/votes/43" not in bills


def test_the_breadcrumbs_lead_back_up(og_client, client):  # noqa: F811
    month = client.get("/api/v1/archive/votes/43").json()["groups"][0]["months"][0]
    trail = next(b for b in _jsonld(og_client.get(month["path"]).text)
                 if b["@type"] == "BreadcrumbList")["itemListElement"]
    assert [x["item"].removeprefix(BASE) for x in trail] == [
        "/", "/archive", "/archive/votes/43", month["path"]]


def test_the_two_copies_of_the_texts_agree():
    """The app writes these pages' titles from its own locales; a crawler that renders
    the page must read the words it was served."""
    hu = (LOCALES / "hu.js").read_text(encoding="utf-8")
    en = (LOCALES / "en.js").read_text(encoding="utf-8")
    block = hu[hu.index("\n  archive: {"):hu.index("\n  footer: {")]
    for k in archive.KINDS:
        entry = block[re.search(rf"^      '?{k.kind}'?: {{", block, re.M).start():]
        for part, text in (("name", k.name), ("title", k.title), ("lead", k.lead)):
            assert re.search(rf"{part}: '(.*)',", entry).group(1) == text
        assert re.search(rf"^      '?{k.kind}'?: {{", en[en.index("\n  archive: {"):], re.M)
    title, lead = og._ROUTE_CARDS["/archive"]
    assert f"title: '{title}'" in block and f"lead: '{lead}'" in block
    assert f"archive: '{og._ROUTE_TITLES['/archive']}'" in hu
