"""Server-rendered OpenGraph / Twitter share cards (app/og.py).

A shared deep link (a sentence, a speech, an MP, a sitting day) must preview
with per-page content — a quote + speaker, not the generic site card — for
crawlers that don't run the SPA's JS. These tests build a fresh app with a
minimal app-shell and assert the injected `<head>` metadata.
"""

from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import db as db_module
from app import og

SHELL = (
    "<!DOCTYPE html><html lang=\"hu\"><head>"
    "<meta charset=\"UTF-8\" />"
    "<meta name=\"description\" content=\"GENERIC SITE DESCRIPTION\" />"
    "<title>Parlamonitor</title>"
    "</head><body><div id=\"app\"></div></body></html>")


@pytest.fixture
def og_client(tmp_path, db_path, monkeypatch):
    """A fresh app that serves share cards over the test DB. The shell lives in a
    temp dist dir; the canonical site URL is pinned so absolute URLs are stable."""
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(SHELL, encoding="utf-8")

    # Patch the settings object `og` actually holds (it binds `settings` at
    # import). Another test may importlib.reload(app.config), rebinding
    # app.config.settings to a NEW object, so patching that import here could
    # miss the one og reads — patch og.settings directly.
    monkeypatch.setattr(og.settings, "frontend_dist", str(dist))
    monkeypatch.setattr(og.settings, "site_url", "https://parlamonitor.k-monitor.hu")
    monkeypatch.setattr(db_module.settings, "db_path", str(db_path))
    monkeypatch.setattr(og, "_shell_cache", None)  # force a re-read of our shell

    app = FastAPI()
    og.register(app)
    return TestClient(app)


@pytest.fixture
def spa_client(tmp_path, db_path, monkeypatch):
    """The whole front door, wired in the order `main.py` wires it: the moved-page
    redirects, then the per-page card routes, then the catch-all SPA mount. What
    a browse route or an old address actually gets is a function of that order,
    so a client that skips a layer can't answer for it."""
    from app import main as main_module
    from app import redirects

    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(SHELL, encoding="utf-8")

    monkeypatch.setattr(og.settings, "frontend_dist", str(dist))
    monkeypatch.setattr(og.settings, "site_url", "https://parlamonitor.k-monitor.hu")
    monkeypatch.setattr(db_module.settings, "db_path", str(db_path))
    monkeypatch.setattr(og, "_shell_cache", None)  # force a re-read of our shell

    app = FastAPI()
    redirects.register(app)
    og.register(app)
    app.mount("/", main_module.SPAStaticFiles(directory=str(dist), html=True),
              name="frontend")
    return TestClient(app)


def _meta(html: str) -> dict:
    """Parse the injected og:* / twitter:* / description content into a dict."""
    import re
    out = {}
    for prop, content in re.findall(
            r'<meta\s+(?:property|name)="([^"]+)"\s+content="([^"]*)"', html):
        out[prop] = content
    m = re.search(r"<title>(.*?)</title>", html, re.DOTALL)
    if m:
        out["title"] = m.group(1)
    return out


def _canonical(html: str) -> str | None:
    """The page's declared canonical URL — the tag that decides which of several
    addresses for the same content gets indexed (§SEO-2)."""
    import re
    m = re.search(r'<link rel="canonical" href="([^"]*)"', html)
    return m.group(1) if m else None


def _jsonld(html: str) -> list[dict]:
    """Every JSON-LD block on the page, parsed."""
    import json
    import re
    return [json.loads(b.replace("\\u003c", "<")) for b in re.findall(
        r'<script type="application/ld\+json">(.*?)</script>', html, re.DOTALL)]


# --- pure helpers -----------------------------------------------------------

def test_strip_speaker_label_removes_caps_prefix():
    assert og._strip_speaker_label(
        "DR. ÁDER JÁNOS köztársasági elnök: Jó napot!") == "Jó napot!"
    assert og._strip_speaker_label("ELNÖK: Következik a szavazás.") == "Következik a szavazás."


def test_strip_speaker_label_keeps_ordinary_sentence():
    # A normal sentence with a mid colon (not a caps label) is left intact.
    txt = "A törvény szerint ez a helyzet: mindenki egyenlő."
    assert og._strip_speaker_label(txt) == txt


def test_hu_date_formats_iso():
    assert og._hu_date("2026-06-18") == "2026. június 18."
    assert og._hu_date("2026-06-18T09:00:00") == "2026. június 18."
    assert og._hu_date(None) == ""


def test_render_escapes_and_deduplicates(og_client):
    # A quote with a double-quote must be attribute-escaped, and the generic
    # shell title/description must be dropped (not duplicated).
    from starlette.requests import Request
    scope = {"type": "http", "headers": [], "method": "GET", "scheme": "https",
             "server": ("parlamonitor.k-monitor.hu", 443), "path": "/"}
    resp = og.render(Request(scope), title='A "híres" mondat',
                     description='Ő azt mondta: "igen".')
    html = resp.body.decode()
    assert html.count("<title>") == 1
    assert "GENERIC SITE DESCRIPTION" not in html
    assert "&quot;" in html  # the quotes were escaped


# --- integration: the share-card routes -------------------------------------

def test_share_specific_sentence_shows_quote_and_speaker(og_client):
    # Sentence ord 1 of speech 43001-1 (conftest): "Az ÁGAZATI fejlesztés ügye sürgős!"
    r = og_client.get("/proceedings/43001-1?s=1")
    assert r.status_code == 200
    m = _meta(r.text)
    assert "Kovács Béla" in m["og:title"]
    assert "Fidesz" in m["og:title"]
    assert "ágazati fejlesztés".lower() in m["og:description"].lower()
    assert m["og:type"] == "article"
    assert m["og:site_name"] == "Parlamonitor"
    # The card text follows `?s=`, but the address does not: a sentence is part
    # of this page, not a page of its own, so canonical/og:url stay the speech
    # and every sentence link consolidates onto it (§SEO-2).
    assert m["og:url"] == "https://parlamonitor.k-monitor.hu/proceedings/43001-1"
    assert _canonical(r.text) == "https://parlamonitor.k-monitor.hu/proceedings/43001-1"


def test_share_whole_speech_uses_opening_and_strips_label(og_client):
    r = og_client.get("/proceedings/43001-1")
    m = _meta(r.text)
    # First sentence has no caps label here, so both opening sentences appear.
    assert "költségvetés" in m["og:description"].lower()
    assert m["og:url"] == "https://parlamonitor.k-monitor.hu/proceedings/43001-1"


def test_share_video_only_speech_has_no_quote_but_still_a_card(og_client):
    # Speech 43001-2 (Nagy Anna) has no transcript (VIE-8): a card without a quote.
    r = og_client.get("/proceedings/43001-2")
    m = _meta(r.text)
    assert "Nagy Anna" in m["og:title"]
    assert m["og:description"]  # a sensible fallback description, not empty
    assert "„" not in m["og:description"]  # no empty quote marks


@pytest.mark.parametrize("path, published", [
    ("/proceedings/43001-1", "2026-05-09"),            # the sitting date
    ("/proceedings/43001-2", "2026-05-09"),            # …a video-only speech too
    ("/sessions/43001", "2026-05-09"),                 # the day itself
    ("/bills/bill-uuid-1", "2026-05-10T09:00:00Z"),    # when it was submitted
    ("/documents/bill-uuid-1", "2026-05-10T09:00:00Z"),
    ("/votes/v-1", "2026-05-26T13:04:20Z"),            # the moment of the vote
])
def test_every_article_card_carries_its_publication_date(og_client, path, published):
    """An `og:type=article` card with no `article:published_time` is undated for
    every consumer that reads og:* rather than the ld+json block — and the vote
    card, which declares no entity block at all, has no other machine-readable
    date on the page. A sitting day (and so a speech) is date-only, since its
    `date_start` is midnight-padded rather than a real time of day; an iromány
    and a vote keep the full upstream timestamp."""
    r = og_client.get(path)
    m = _meta(r.text)
    assert m["og:type"] == "article"
    assert m["article:published_time"] == published
    # article:* is an OG namespace, so it is emitted as `property`, not `name`.
    assert f'<meta property="article:published_time" content="{published}" />' in r.text


def test_og_date_agrees_with_the_structured_data(og_client):
    """Where a card carries both, the two must say the same thing — one page
    advertising two publication dates is worse than advertising none."""
    speech = _jsonld(og_client.get("/proceedings/43001-1").text)
    article = next(b for b in speech if b["@type"] == "Article")
    assert article["datePublished"] == _meta(
        og_client.get("/proceedings/43001-1").text)["article:published_time"]

    iromany = _jsonld(og_client.get("/bills/bill-uuid-1").text)
    law = next(b for b in iromany if b["@type"] == "Legislation")
    assert law["datePublished"] == _meta(
        og_client.get("/bills/bill-uuid-1").text)["article:published_time"]

    # The sitting day is an Event, so its date lives in `startDate`.
    event = next(b for b in _jsonld(og_client.get("/sessions/43001").text)
                 if b["@type"] == "Event")
    assert event["startDate"] == _meta(
        og_client.get("/sessions/43001").text)["article:published_time"]


def test_an_iromány_says_when_its_record_last_changed(og_client, conn):
    """`dateModified` is the same last update the sitemap's `lastmod` gives
    (BILL-17), and is left out where there is none to state."""
    def law():
        return next(b for b in _jsonld(og_client.get("/bills/bill-uuid-1").text)
                    if b["@type"] == "Legislation")

    assert law()["datePublished"] == "2026-05-10T09:00:00Z"
    assert law()["dateModified"] == "2026-05-26T17:01:00Z"
    conn.execute("UPDATE bill SET updated_date = NULL")
    conn.commit()
    assert "dateModified" not in law()
    # A DB from before the column still serves the whole card.
    conn.execute("ALTER TABLE bill DROP COLUMN updated_date")
    conn.commit()
    assert law()["datePublished"] == "2026-05-10T09:00:00Z"
    assert "dateModified" not in law()


def test_a_record_with_no_date_emits_no_date_tag():
    """The tag is omitted rather than emitted empty: `article:published_time`
    with a blank value is a malformed date, not a missing one."""
    assert og._published_time(None) == []
    assert og._published_time("") == []
    assert og._published_time("2026-05-09") == [
        ("article:published_time", "2026-05-09")]


def test_share_unknown_speech_is_a_noindex_404_carrying_the_app(og_client):
    # An unknown id is a real 404 — a 200 "not found" page is the soft 404 that
    # Search Console files under "Crawled – currently not indexed" (§SEO-4) —
    # but the body is still the app shell, so the SPA boots and renders its own
    # 404 view rather than the user seeing a JSON error.
    r = og_client.get("/proceedings/nope-nope")
    assert r.status_code == 404
    assert '<div id="app">' in r.text
    m = _meta(r.text)
    assert "GENERIC SITE DESCRIPTION" not in r.text  # generic shell desc replaced
    assert m["og:title"] == "Parlamonitor"
    assert m["robots"] == "noindex, follow"
    assert m["og:image"].endswith("/og-image.png")


def test_share_profile_card(og_client):
    r = og_client.get("/representatives/k001")
    m = _meta(r.text)
    assert "Kovács Béla" in m["og:title"]
    assert m["og:type"] == "profile"
    assert m["og:url"] == "https://parlamonitor.k-monitor.hu/representatives/k001"
    # k001 has no photo in the fixture -> default OG image + large card.
    assert m["og:image"].endswith("/og-image.png")


def test_share_vote_card(og_client):
    # v-1 (conftest): decides T/100, 2026-05-26, with a roll call.
    r = og_client.get("/votes/v-1")
    assert r.status_code == 200
    m = _meta(r.text)
    assert "T/100" in m["og:title"]
    assert "2026. május 26." in m["og:title"]
    assert m["og:url"] == "https://parlamonitor.k-monitor.hu/votes/v-1"
    # The vote's own numbers, so 19 000 vote pages don't share one description.
    assert "igen" in m["og:description"]


def test_cohesion_page_has_its_own_card(spa_client):
    # Frakcióelemzés is a page of the Elemzések section (§4E) with a card of its
    # own — not a vote id, and not the generic site card.
    r = spa_client.get("/analyses/faction-cohesion")
    assert r.status_code == 200
    m = _meta(r.text)
    assert m["og:title"] == "Frakcióelemzés · Parlamonitor"
    assert m["og:url"] == "https://parlamonitor.k-monitor.hu/analyses/faction-cohesion"


def test_topics_page_has_its_own_card(spa_client):
    """Témák (TOPIC-9). Without a card of its own it would share the generic site
    preview with every other unlisted path — and it is a page worth sharing."""
    r = spa_client.get("/analyses/topics")
    assert r.status_code == 200
    m = _meta(r.text)
    assert m["og:title"] == "Miről szól a Parlament? · Parlamonitor"
    assert m["og:url"] == "https://parlamonitor.k-monitor.hu/analyses/topics"


def test_government_splits_page_has_its_own_card(spa_client):
    r = spa_client.get("/analyses/government-splits")
    assert r.status_code == 200
    m = _meta(r.text)
    assert m["og:title"] == "Megosztott kormányoldal · Parlamonitor"
    assert m["og:url"] == "https://parlamonitor.k-monitor.hu/analyses/government-splits"


def test_a_switched_off_page_does_not_introduce_itself(spa_client, monkeypatch):
    """The SPA shows its 404 view at the address (SPL-7), so what a previewer or a
    crawler gets is the site's own card, off the index — and no other page links it."""
    from app.config import settings
    monkeypatch.setattr(settings, "splits_ui", False)
    off = spa_client.get("/analyses/government-splits").text
    assert "Megosztott" not in off and "noindex" in off
    nav = spa_client.get("/analyses").text
    assert "/analyses/faction-cohesion" in nav and "government-splits" not in nav
    assert "noindex" not in nav


def test_analyses_index_has_its_own_card(spa_client):
    r = spa_client.get("/analyses")
    assert r.status_code == 200
    assert _meta(r.text)["og:title"] == "Elemzések · Parlamonitor"


@pytest.mark.parametrize("old_path, new_path", [
    ("/votes/cohesion", "/analyses/faction-cohesion"),
    ("/questions", "/analyses/questions"),
    ("/settlements", "/analyses/settlements"),
    ("/settlements/representatives", "/analyses/settlements/representatives"),
    ("/settlements/01/234", "/analyses/settlements/01/234"),
])
def test_moved_pages_redirect_permanently(spa_client, old_path, new_path):
    # The three analyses moved into their own section; their old addresses are in
    # shared links and in the index, so the server answers a 301 (redirects.py).
    # `/votes/cohesion` in particular must not be taken for a vote id first.
    r = spa_client.get(old_path, follow_redirects=False)
    assert r.status_code == 301
    assert r.headers["location"] == new_path


def test_moved_page_redirect_keeps_the_query(spa_client):
    # An old link can carry the cycle scope (§4A) or the chosen chart — the
    # redirect must land on the view it named, not on the page's default.
    r = spa_client.get("/votes/cohesion?cycle=43&tab=bars", follow_redirects=False)
    assert r.status_code == 301
    assert r.headers["location"] == "/analyses/faction-cohesion?cycle=43&tab=bars"


def test_compare_is_not_taken_for_a_person_id(og_client):
    # /representatives/compare is the comparison page (REP-15), not somebody called
    # "compare": it keeps its own card and a 200 instead of the 404 shell a missing
    # person gets. The people compared ride in `?ids=`, which the canonical drops —
    # so every combination consolidates onto the one address rather than competing.
    r = og_client.get("/representatives/compare?ids=k001,n002")
    assert r.status_code == 200
    assert _meta(r.text)["og:title"] == "Képviselők összehasonlítása · Parlamonitor"
    assert _canonical(r.text).endswith("/representatives/compare")
    assert "noindex" not in r.text


def test_questions_page_is_not_taken_for_an_iromany_id(og_client):
    """`/bills/questions` is the Kérdések browse page (BILL-13), not an iromány
    called "questions": it keeps its own card and a 200, where a missing iromány
    id under the same route shape gets the noindex 404 shell."""
    r = og_client.get("/bills/questions")
    assert r.status_code == 200
    assert _meta(r.text)["og:title"] == "Kérdések és interpellációk · Parlamonitor"
    assert _canonical(r.text).endswith("/bills/questions")
    assert "noindex" not in r.text
    # The contrast: a genuinely missing iromány at the same shape.
    assert og_client.get("/bills/no-such-iromany").status_code == 404


def test_every_browse_card_has_a_title_of_its_own(spa_client):
    """No two browse pages may be titled alike: a duplicate <title> is what
    Google files as "Duplicate, Google chose a different canonical" and indexes
    neither of. The near-miss this guards is the pair about questions — the
    browse list (`/bills/questions`) and the Sankey (`/analyses/questions`)."""
    from app.og import _ROUTE_CARDS, _ROUTE_TITLES
    assert set(_ROUTE_TITLES) <= set(_ROUTE_CARDS)
    titles = [_ROUTE_TITLES.get(path, t) for path, (t, _) in _ROUTE_CARDS.items()]
    assert len(titles) == len(set(titles)), \
        sorted(t for t in titles if titles.count(t) > 1)
    assert _meta(spa_client.get("/analyses/questions").text)["og:title"] \
        == "Kérdések elemzése · Parlamonitor"


def test_iromany_breadcrumb_names_the_page_it_reads_under(og_client):
    """Three browse pages now, so the trail names the one the iromány belongs on
    — a question reads under Kérdések even though its canonical detail address
    stays `/documents/:id`."""
    def trail(path):
        crumbs = [b for b in _jsonld(og_client.get(path).text)
                  if b["@type"] == "BreadcrumbList"][0]
        return [(i["name"], i["item"]) for i in crumbs["itemListElement"]]

    assert ("Törvényjavaslatok", "https://parlamonitor.k-monitor.hu/bills") \
        in trail("/bills/bill-uuid-1")
    # doc-uuid-3 is the fixture's interpelláció (main_type I).
    assert ("Kérdések", "https://parlamonitor.k-monitor.hu/bills/questions") \
        in trail("/documents/doc-uuid-3")


def test_detail_pages_carry_structured_data(og_client):
    """Each entity type declares what it *is* (SEO-5). The `Person` block is the
    one that ties an MP page to the person as an entity rather than a name."""
    person = _jsonld(og_client.get("/representatives/k001").text)
    types = {b["@type"] for b in person}
    assert types == {"Person", "BreadcrumbList"}
    p = next(b for b in person if b["@type"] == "Person")
    assert p["name"] == "Kovács Béla"
    assert p["memberOf"]["name"] == "Fidesz"

    speech = _jsonld(og_client.get("/proceedings/43001-1").text)
    article = next(b for b in speech if b["@type"] == "Article")
    assert article["author"]["name"] == "Kovács Béla"
    assert article["datePublished"] == "2026-05-09"

    iromany = _jsonld(og_client.get("/bills/bill-uuid-1").text)
    law = next(b for b in iromany if b["@type"] == "Legislation")
    assert law["legislationIdentifier"] == "T/100"

    # Breadcrumbs everywhere, rooted at the home page and ending on the page.
    crumbs = next(b for b in speech if b["@type"] == "BreadcrumbList")
    assert crumbs["itemListElement"][0]["item"].endswith("/")
    assert crumbs["itemListElement"][-1]["item"].endswith("/proceedings/43001-1")


def test_detail_pages_serve_their_text_without_javascript(og_client):
    """The shell's `#app` carries the page's own content, so the first crawl
    pass (and a reader with no JS) sees the transcript rather than an empty
    div. Vue clears the container on mount, so nothing is rendered twice."""
    body = og_client.get("/proceedings/43001-1").text
    assert "A költségvetés fontos kérdés." in body
    assert "Az ÁGAZATI fejlesztés ügye sürgős!" in body
    # …and a link back to the sitting day, which is how a crawler walks the
    # corpus at all: nothing else links to a speech.
    assert 'href="/sessions/43001"' in body

    # The sitting day lists its speeches — the other half of that crawl path.
    session = og_client.get("/sessions/43001").text
    assert 'href="/proceedings/43001-1"' in session
    assert 'href="/proceedings/43001-2"' in session

    # A video-only speech (VIE-8) says so instead of rendering an empty page.
    assert "csak a videófelvétel" in og_client.get("/proceedings/43001-2").text


def test_share_representatives_index_is_not_hijacked(og_client):
    # /representatives/factions must NOT be treated as an MP id: it is a real
    # browse page, so it keeps a 200 and gets its OWN card (not a profile card,
    # and not the generic site one — every route needs a distinct title).
    r = og_client.get("/representatives/factions")
    assert r.status_code == 200
    m = _meta(r.text)
    assert m["og:type"] == "website"  # a browse page, not "profile"
    assert m["og:title"] == "Frakciók · Parlamonitor"
    assert "noindex" not in m["robots"]  # indexable
    assert m["og:image"].endswith("/og-image.png")
    assert m["og:url"] == "https://parlamonitor.k-monitor.hu/representatives/factions"


def test_share_merged_speaker_list_card(og_client):
    """Same for `/representatives/all`, the "Összes" chip of the Felszólalók page:
    a browse page under the person-profile prefix, so without a card of its own it
    would be looked up as a person id and answer a real page with a 404 shell."""
    r = og_client.get("/representatives/all")
    assert r.status_code == 200
    m = _meta(r.text)
    assert m["og:type"] == "website"
    assert m["og:title"] == "Felszólalók · Parlamonitor"
    assert "noindex" not in m["robots"]  # indexable, just not advertised in the sitemap
    assert m["og:url"] == "https://parlamonitor.k-monitor.hu/representatives/all"


def test_share_session_card(og_client):
    r = og_client.get("/sessions/43001")
    m = _meta(r.text)
    assert "ülésnap" in m["og:title"].lower()
    assert m["og:url"] == "https://parlamonitor.k-monitor.hu/sessions/43001"


def test_share_bill_card(og_client):
    # bill-uuid-1 (conftest): T/100, "A költségvetésről szóló törvényjavaslat",
    # sponsor Kovács Béla, status tárgysorozatban, benyújtva 2026-05-10.
    r = og_client.get("/bills/bill-uuid-1")
    assert r.status_code == 200
    m = _meta(r.text)
    assert "T/100" in m["og:title"]
    assert "költségvetésről" in m["og:title"]
    assert "Kovács Béla" in m["og:description"]
    assert "tárgysorozatban" in m["og:description"]
    assert "2026. május 10." in m["og:description"]
    assert m["og:type"] == "article"
    assert m["og:url"] == "https://parlamonitor.k-monitor.hu/bills/bill-uuid-1"


def test_share_document_card_uses_the_preferred_path(og_client):
    # doc-uuid-3 (conftest): I/5, an interpelláció, shared on the /documents path.
    r = og_client.get("/documents/doc-uuid-3")
    m = _meta(r.text)
    assert "I/5" in m["og:title"]
    assert "közlekedésről" in m["og:title"]
    assert m["og:url"] == "https://parlamonitor.k-monitor.hu/documents/doc-uuid-3"


def test_iromany_canonical_is_the_same_whichever_path_is_requested(og_client):
    """`/bills/:id` and `/documents/:id` render the same iromány — duplicate
    content at two addresses. Both must name ONE canonical: a törvényjavaslat
    belongs under /bills, everything else under /documents (§SEO-2)."""
    bill = "https://parlamonitor.k-monitor.hu/bills/bill-uuid-1"
    assert _canonical(og_client.get("/bills/bill-uuid-1").text) == bill
    assert _canonical(og_client.get("/documents/bill-uuid-1").text) == bill

    doc = "https://parlamonitor.k-monitor.hu/documents/doc-uuid-3"
    assert _canonical(og_client.get("/documents/doc-uuid-3").text) == doc
    assert _canonical(og_client.get("/bills/doc-uuid-3").text) == doc


def test_share_unknown_bill_is_a_noindex_404(og_client):
    r = og_client.get("/bills/no-such-bill")
    assert r.status_code == 404
    m = _meta(r.text)
    assert "GENERIC SITE DESCRIPTION" not in r.text
    assert m["og:title"] == "Parlamonitor"
    assert m["robots"] == "noindex, follow"


def test_home_and_list_routes_get_default_card(spa_client):
    """The SPA root and any client route without its own card are served through
    SPAStaticFiles with the site-wide default OG card injected — so the home page
    previews with the default image, not a bare shell (the earlier bug)."""
    client = spa_client

    # The home page (root) — served as index.html by StaticFiles, now with the
    # default card injected, and og:image/og:url made absolute.
    m = _meta(client.get("/").text)
    # Titled by what is here, not by the site's name alone.
    assert m["og:title"] == ("Parlamenti felszólalások, szavazások és képviselők "
                             "· Parlamonitor")
    assert m["og:type"] == "website"
    assert m["og:image"] == "https://parlamonitor.k-monitor.hu/og-image.png"
    assert m["og:url"] == "https://parlamonitor.k-monitor.hu/"
    assert m["twitter:card"] == "summary_large_image"

    # …and the home page alone declares the site itself and how to search it.
    site = _jsonld(client.get("/").text)
    assert [b["@type"] for b in site] == ["WebSite"]
    assert site[0]["potentialAction"]["target"]["urlTemplate"].endswith(
        "/search?q={search_term_string}")

    # A browse route resolves via the history fallback and gets its OWN card —
    # a site whose every page is titled "Parlamonitor" gives a search engine
    # nothing to tell its pages apart by (§SEO-2).
    m2 = _meta(client.get("/representatives").text)
    assert m2["og:title"] == "Országgyűlési képviselők névsora · Parlamonitor"
    assert m2["og:image"].endswith("/og-image.png")
    assert m2["og:url"] == "https://parlamonitor.k-monitor.hu/representatives"

    # A filtered/paginated variant of a browse page is the same page: it
    # consolidates onto the clean URL rather than competing with it.
    assert (_canonical(client.get("/representatives?faction=7&offset=40").text)
            == "https://parlamonitor.k-monitor.hu/representatives")

    # The home page carries the site's navigation without JS — otherwise the
    # only way into the corpus for a first-pass crawler is the sitemap.
    home = client.get("/").text
    assert 'href="/representatives"' in home
    assert 'href="/votes"' in home

    # A URL matching no route at all renders the SPA's 404 view — keep it out
    # of the index instead of letting it in as a soft 404, and give it no
    # content of its own.
    notfound = client.get("/nincs-ilyen-oldal")
    assert _meta(notfound.text)["robots"] == "noindex, follow"
    assert '<div id="app"></div>' in notfound.text

    # An embed is a chart inside someone else's page (§4C), not a destination:
    # crawlable (so this very tag can be read) but never indexed on its own.
    assert _meta(client.get("/embed/faction-cohesion").text)["robots"] \
        == "noindex, follow"

    # A real asset miss still 404s (never the shell) so the edge can't cache
    # HTML under a hashed-asset URL.
    assert client.get("/assets/missing-abcd.js").status_code == 404


# --- committees (§6F) -------------------------------------------------------

def test_committee_page_has_its_own_share_card(og_client):
    """Without a route of its own the two-segment path falls through to
    `/representatives/{person_id}` and a real page answers the 404 shell."""
    r = og_client.get("/representatives/committees/biz-1")
    assert r.status_code == 200
    html = r.text
    assert "Költségvetési Bizottság" in html
    assert 'property="og:title"' in html
    assert "GENERIC SITE DESCRIPTION" not in html
    # The roster is the point of the page, so the names are in the crawlable
    # body — linked where the person is one we hold…
    assert "/representatives/k001" in html
    assert "Kovács Béla" in html
    # …and a plain label where they are not (SCR-5).
    assert "Külső Elek" in html


def test_a_committee_is_titled_by_its_members_and_its_cycle(og_client, conn):
    """"… bizottság tagjai" is what is searched for, and the same committee exists
    in every cycle: without the years its pages are titled alike."""
    conn.execute("UPDATE committee SET date_start = '2018-05-08', "
                 "date_end = '2022-05-01' WHERE id = 'biz-1'")
    conn.commit()
    m = _meta(og_client.get("/representatives/committees/biz-1").text)
    assert m["og:title"] == ("Költségvetési Bizottság tagjai és ülései (2018–2022)"
                             " · Parlamonitor")
    # The names are the answer, so they are in the description too.
    assert "Tagjai: " in m["og:description"] and "Külső Elek" in m["og:description"]
    # A name of any length leaves room for the years.
    conn.execute("UPDATE committee SET name = ?, date_end = NULL WHERE id = 'biz-1'",
                 ("Nagyon hosszú nevű albizottság " * 8,))
    conn.commit()
    title = _meta(og_client.get("/representatives/committees/biz-1").text)["og:title"]
    assert title.endswith("… tagjai és ülései (2018–) · Parlamonitor")


def test_committee_card_carries_a_breadcrumb_to_the_list(og_client):
    html = og_client.get("/representatives/committees/biz-1").text
    assert "/representatives/committees" in html
    assert "Bizottságok" in html


def test_unknown_committee_share_card_is_not_indexed(og_client):
    r = og_client.get("/representatives/committees/nope")
    assert "noindex" in r.text


def test_committee_minutes_share_card_and_jsfree_body(og_client):
    r = og_client.get("/representatives/committees/meetings/ules-1")
    assert r.status_code == 200
    html = r.text
    assert "Költségvetési Bizottság – jegyzőkönyv" in html
    assert "3 felszólalás" in html
    # The agenda and the speakers — the two things that make the page findable.
    # NOT the transcript: a sitting runs to 250 kB and this body describes the
    # page rather than serving it.
    assert "Napirend" in html and "Felszólalók" in html
    assert "Vendég Viktor" in html
    assert "/representatives/k001" in html          # a speaker who is a known MP
    assert "Köszöntöm a bizottság tagjait" not in html
    # A sitting is a dated document, unlike the standing body it belongs to.
    assert 'article:published_time' in html


def test_committee_minutes_share_card_is_missing_for_a_sitting_with_none(og_client):
    """`ules-2` published no minutes, so there is no page to describe."""
    r = og_client.get("/representatives/committees/meetings/ules-2")
    title = r.text.split("<title>")[1].split("</title>")[0]
    assert "jegyzőkönyv" not in title.lower()


def test_committee_share_card_describes_a_recording_only_sitting(og_client, conn):
    """BIZ-27: the page exists once the sitting was streamed, so the card
    describes the recording rather than calling the page missing — and it does
    not promise a jegyzőkönyv nobody has published."""
    conn.execute(
        """INSERT INTO committee_video
               (video_id, committee_id, meeting_id, period_number, kind, title,
                committee_label, url, held_on, published_at, continued)
           VALUES ('vid-4', 'biz-1', 'ules-2', 43, 'committee',
                   '2026. május 20. - A Költségvetési Bizottság ülése',
                   'A Költségvetési Bizottság',
                   'https://www.youtube.com/watch?v=vid-4', '2026-05-20',
                   '2026-05-20T09:05:00+00:00', 0)""")
    conn.commit()
    r = og_client.get("/representatives/committees/meetings/ules-2")
    assert r.status_code == 200
    html = r.text
    assert "noindex" not in html
    assert "Költségvetési Bizottság – ülés" in html
    assert "jegyzőkönyve" not in html
    # The recording is linked, never embedded (LEGAL-1).
    assert "https://www.youtube.com/watch?v=vid-4" in html


def test_share_bill_links_its_committee_submitter(og_client, db_path):
    """The crawlable body links a committee that tabled the iromány to its own
    sheet, which is in the sitemap too (BIZ-13/BIZ-28) — and the structured data
    calls a sponsor with no person behind it an Organization, not a Person. A body
    the registry does not hold (Házbizottság) keeps its name and gains no link."""
    import sqlite3
    c = sqlite3.connect(db_path)
    c.execute("""INSERT INTO bill (id, bill_number, number_sort, period_number,
                     title, type, main_type, status)
                 VALUES ('biz-bill','S/681',681,43,
                         'Az Alkotmánybíróság új tagjainak megválasztásáról',
                         'az Országgyűlés személyi döntését kezdeményező indítvány',
                         'S','kihirdetve')""")
    c.executemany("""INSERT INTO bill_sponsor (bill_id, person_id, faction_id, label, ord)
                     VALUES ('biz-bill', NULL, NULL, ?, ?)""",
                  [("Költségvetési Bizottság", 0), ("Házbizottság", 1)])
    c.execute("""INSERT INTO committee_document (committee_id, period_number, role,
                     bill_id, bill_number, title)
                 VALUES ('biz-1', 43, 'own', 'biz-bill', 'S/681',
                         'Az Alkotmánybíróság új tagjainak megválasztásáról')""")
    c.commit(); c.close()

    html = og_client.get("/documents/biz-bill").text
    assert '<a href="/representatives/committees/biz-1">Költségvetési Bizottság</a>' in html
    assert "<li>Házbizottság</li>" in html
    assert '"@type": "Organization", "name": "Költségvetési Bizottság"' in html


# --- what a search result is made of (SEO-3/SEO-5/SEO-6) --------------------

def test_a_speech_is_titled_by_its_agenda_item(og_client, conn):
    """A member speaks several times a day: name and date alone gave all of those
    pages one title, and Google filed them as duplicates of each other."""
    conn.execute("UPDATE agenda_item SET title = 'A költségvetés vitája' WHERE id = "
                 "(SELECT agenda_item_id FROM speech WHERE uid = '43001-1')")
    conn.commit()
    html = og_client.get("/proceedings/43001-1").text
    assert ": A költségvetés vitája · 2026. május 9." in _meta(html)["og:title"]
    article = next(b for b in _jsonld(html) if b["@type"] == "Article")
    assert article["about"] == "A költségvetés vitája"
    assert article["author"]["url"].startswith(
        "https://parlamonitor.k-monitor.hu/representatives/")


def test_a_speech_is_quoted_by_its_first_sentence_that_says_something(og_client, conn):
    """"Köszönöm a szót, elnök úr." opens nearly every speech; as a description it
    is the same line under every address."""
    said = ("Az önök által benyújtott javaslat a vidéki kórházak felének a "
            "bezárásához vezetne három éven belül.")
    conn.execute("DELETE FROM sentence WHERE speech_id = '43001-1'")
    for i, text in enumerate((
            "DR. KOVÁCS BÉLA, a Törvényalkotási Bizottság előadója: Köszönöm a szót.",
            "Tisztelt Ház!", said)):
        conn.execute("INSERT INTO sentence (speech_id, ord, text) VALUES (?, ?, ?)",
                     ("43001-1", i, text))
    conn.commit()
    html = og_client.get("/proceedings/43001-1").text
    assert said in _meta(html)["og:description"]
    # …while a sentence somebody picked is still quoted as picked.
    picked = _meta(og_client.get("/proceedings/43001-1?s=1").text)
    assert "Tisztelt Ház!" in picked["og:description"]


def test_a_speech_links_to_its_speaker_and_its_neighbours(og_client, conn):
    person = conn.execute("SELECT person_id FROM speech WHERE uid='43001-1'").fetchone()[0]
    body = og_client.get("/proceedings/43001-1").text
    assert f'<h1><a href="/representatives/{person}">' in body
    assert 'href="/proceedings/43001-2">Következő felszólalás' in body


def test_a_profile_says_who_this_is(og_client, conn):
    person = conn.execute("SELECT person_id FROM speech WHERE uid='43001-1'").fetchone()[0]
    conn.execute("UPDATE person SET label_full = 'Dr. ' || label, "
                 "photo_uri = '/media/photos/x.jpg' WHERE person_id = ?", (person,))
    conn.commit()
    label = conn.execute("SELECT label FROM person WHERE person_id=?", (person,)).fetchone()[0]
    html = og_client.get(f"/representatives/{person}").text
    m = _meta(html)
    assert "– országgyűlési képviselő" in m["og:title"]
    # Findable with the title as well as without it.
    assert m["og:description"].startswith(f"Dr. {label} országgyűlési képviselő")
    ld = next(b for b in _jsonld(html) if b["@type"] == "Person")
    assert (ld["name"], ld["alternateName"]) == (label, f"Dr. {label}")
    assert f"<h1>Dr. {label}</h1>" in html
    assert f'alt="Dr. {label}"' in html  # the portrait is on the page itself


def test_a_profile_figure_is_the_one_the_profile_shows(og_client, conn):
    """The count comes with its cycle, and from the row the API serves."""
    row = conn.execute("SELECT person_id, speech_count FROM person_stats "
                       "WHERE period_number = 43 AND speech_count > 0").fetchone()
    description = _meta(og_client.get(f"/representatives/{row[0]}").text)["og:description"]
    assert f"{row[1]} felszólalás a 2026– ciklusban" in description


def test_a_profile_carries_the_cv_it_is_searched_for(og_client, conn):
    """A name is typed in with "önéletrajz" more than with anything else but the
    party. The card says the page has one only when it does."""
    conn.execute("UPDATE person SET cv_url = NULL, education_json = NULL "
                 "WHERE person_id = 'k001'")
    conn.commit()
    before = og_client.get("/representatives/k001").text
    assert "önéletrajz" not in _meta(before)["og:description"]
    conn.execute(
        "UPDATE person SET cv_url = 'https://www.parlament.hu/kepv/k001.pdf', "
        "education_json = ?, offices_json = ? WHERE person_id = 'k001'",
        (json.dumps([{"degree": "jogász", "institution": "ELTE", "year": 2001}]),
         json.dumps([{"title": "az Országgyűlés jegyzője",
                      "start": "2018-05-08T10:00:00Z", "end": None}])))
    conn.commit()
    html = og_client.get("/representatives/k001").text
    description = _meta(html)["og:description"]
    assert "önéletrajz, végzettség, " in description
    # Which paper a search result shows about somebody is not ours to pick.
    assert "jogász" not in description
    body = html[html.index('<div id="app">'):]
    assert "<h2>Önéletrajz és végzettség</h2>" in body
    assert 'href="https://www.parlament.hu/kepv/k001.pdf"' in body
    assert "<li>jogász, ELTE, 2001</li>" in body
    assert "<li>az Országgyűlés jegyzője (2018–)</li>" in body


def test_browse_titles_say_whose_they_are(spa_client, conn):
    """In a list of results "Törvényjavaslatok" does not say what the page has. The
    heading on the page and the links to it keep the short name."""
    html = spa_client.get("/bills").text
    assert _meta(html)["og:title"] \
        == "Benyújtott és folyamatban lévő törvényjavaslatok · Parlamonitor"
    assert "<h1>Törvényjavaslatok</h1>" in html
    assert '<a href="/bills">Törvényjavaslatok</a>' in html
    # …and each row says where it stands.
    status = conn.execute("SELECT status FROM bill WHERE id = 'bill-uuid-1'").fetchone()[0]
    assert status and status in html


def test_browse_pages_list_what_they_are_about(spa_client, conn):
    """The rows come from the API, so without this a browse page is a title and a
    menu, and nothing on the site links to a profile, a sitting or a vote."""
    person = conn.execute("SELECT person_id FROM membership m JOIN person p "
                          "USING (person_id) WHERE m.period_number = 43 "
                          "AND p.is_mp = 1").fetchone()[0]
    assert f'href="/representatives/{person}"' in spa_client.get("/representatives").text
    assert 'href="/sessions/43001"' in spa_client.get("/sessions").text
    assert 'href="/sessions/43001"' in spa_client.get("/").text
    assert 'href="/bills/bill-uuid-1"' in spa_client.get("/bills").text
    # Each iromány under its one address, whichever list it is in.
    documents = spa_client.get("/documents").text
    assert 'href="/documents/doc-uuid-3"' in documents
    assert 'href="/documents/bill-uuid-1"' not in documents
    assert 'href="/votes/' in spa_client.get("/votes").text


def test_a_browse_page_survives_a_database_that_cannot_answer(spa_client, monkeypatch):
    monkeypatch.setattr(og, "open_connection",
                        lambda: (_ for _ in ()).throw(sqlite3.OperationalError("no")))
    monkeypatch.setattr(og, "cached_aggregate", lambda name, params, compute: compute())
    r = spa_client.get("/votes")
    assert r.status_code == 200
    assert "<h1>Szavazások</h1>" in r.text


def test_a_sitting_day_event_is_complete(og_client):
    event = next(b for b in _jsonld(og_client.get("/sessions/43001").text)
                 if b["@type"] == "Event")
    assert event["startDate"] == event["endDate"] == "2026-05-09"
    assert event["description"] and event["image"] and event["performer"]
    assert "offers" not in event  # nobody sells tickets to a sitting


def test_a_bundle_of_another_build_is_served_from_the_archive(
        spa_client, tmp_path, monkeypatch):
    """While a deploy has both colors serving, a page from one asks the other for
    its scripts (config.py `assets_archive`)."""
    from app import main as main_module
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "StateBlock-OTHER123.js").write_text("export {}", encoding="utf-8")
    assert spa_client.get("/assets/StateBlock-OTHER123.js").status_code == 404
    monkeypatch.setattr(main_module.settings, "assets_archive", str(archive))
    r = spa_client.get("/assets/StateBlock-OTHER123.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]
    assert spa_client.get("/assets/nowhere-00000000.js").status_code == 404
    # …and only from it: an encoded `..` does not climb out.
    (tmp_path / "secret.txt").write_text("SECRET", encoding="utf-8")
    climbed = spa_client.get("/assets/%2e%2e/secret.txt")
    assert climbed.status_code == 404 and "SECRET" not in climbed.text
