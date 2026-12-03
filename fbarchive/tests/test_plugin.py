"""The Page Plugin feed parser (logged-out discovery of a page's posts)."""

from __future__ import annotations

import json

import pytest

from fbarchive.plugin import (PluginUnavailable, norm_post_url, parse_renderer, plugin_url,
                              with_cursor)

from . import fbfake as F

BASE = "https://www.facebook.com"


def _item(path: str, ts: int, **kw) -> str:
    return F.plugin_feed_item(path, ts, page_href=f"{BASE}/{F.VANITY}", **kw)


def test_posts_and_cursor_of_a_feed_page():
    body = F.plugin_renderer_body([
        _item(f"/{F.VANITY}/posts/pfbid0AbC?ref=embed_page", 1795860271),
        _item("/reel/2619554061858810/?ref=embed_page", 1795805208),
        _item(f"{BASE}/photo.php?fbid=1120495417480161&set=a.112045598325153&type=3&ref=embed_page",
              1795800000),
    ], cursor="AQHTbVDW")
    fp = parse_renderer(body)
    assert [(e.url, e.ts) for e in fp.entries] == [
        (f"{BASE}/{F.VANITY}/posts/pfbid0AbC", 1795860271),         # tracking removed, case kept
        (f"{BASE}/reel/2619554061858810/", 1795805208),
        (f"{BASE}/photo.php?fbid=1120495417480161", 1795800000),    # only the id parameter
    ]
    assert fp.cursor == "AQHTbVDW" and not fp.no_more


def test_a_shared_posts_inner_timestamp_is_not_a_post_of_its_own():
    body = F.plugin_renderer_body([
        _item(f"/{F.VANITY}/posts/pfbid01003", 1000, shared=(f"{BASE}/masikoldal/posts/pfbid09003", 500)),
        _item(f"/{F.VANITY}/posts/pfbid01004", 900),
    ])
    assert [e.ts for e in parse_renderer(body).entries] == [1000, 900]


def test_later_pages_name_the_module_with_a_hash_and_the_last_says_no_more():
    later = F.plugin_renderer_body([_item("/x/posts/pfbid01", 1)], cursor="next",
                                   module="PluginTabLoadMore@70d78c439bf3")
    assert parse_renderer(later).cursor == "next"
    last = F.plugin_renderer_body([_item("/x/posts/pfbid01", 1)], no_more=True,
                                  module="PluginTabLoadMore@70d78c439bf3")
    fp = parse_renderer(last)
    assert fp.cursor is None and fp.no_more


def test_an_error_answer_or_garbage_is_reported():
    err = "for (;;);" + json.dumps({"__ar": 1, "error": 1357001, "errorSummary": "Nem vagy bejelentkezve"})
    with pytest.raises(PluginUnavailable, match="1357001"):
        parse_renderer(err)
    with pytest.raises(PluginUnavailable):
        parse_renderer("<html>nope</html>")


def test_without_a_feed_element_every_timestamp_counts():
    body = "for (;;);" + json.dumps({"payload": {"content": {"markup": {"__html": (
        '<div><a href="/p/posts/pfbid01"><abbr data-utime="5">x</abbr></a></div>'
        '<div><a href="/p/posts/pfbid02"><abbr data-utime="4">y</abbr></a></div>')}}}})
    assert [e.ts for e in parse_renderer(body).entries] == [5, 4]


def test_two_sightings_of_a_permalink_normalise_alike():
    assert norm_post_url("/reel/2619554061858810/?ref=embed_page") == \
        norm_post_url("https://www.facebook.com/reel/2619554061858810/")
    assert norm_post_url("https://m.facebook.com/a/posts/pfbid0X?__cft__[0]=AZ") == \
        norm_post_url("https://www.facebook.com/a/posts/pfbid0X")
    # pfbid ids are case-sensitive
    assert norm_post_url("/a/posts/pfbid0abc") != norm_post_url("/a/posts/pfbid0ABC")
    assert norm_post_url("/permalink.php?id=2&story_fbid=1&ref=x") == \
        norm_post_url("/permalink.php?story_fbid=1&id=2")
    assert norm_post_url(None) is None


def test_plugin_and_cursor_urls():
    u = plugin_url("https://www.facebook.com/latorcaicsaba")
    assert u.startswith("https://www.facebook.com/plugins/page.php?href=https%3A%2F%2Fwww.facebook.com"
                        "%2Flatorcaicsaba&tabs=timeline")
    assert plugin_url("http://127.0.0.1:8080/x").startswith("http://127.0.0.1:8080/plugins/page.php?")
    r = "https://www.facebook.com/platform/plugin/tab/renderer/?key=timeline&config_json=%7B%22a%22%7D"
    assert with_cursor(r, "AQ+/=") == r + "&cursor=AQ%2B%2F%3D"            # config_json untouched
    assert with_cursor(r + "&cursor=old", "new") == r + "&cursor=new"


class _Tab:
    """Stands in for a browser tab: PluginTab only hands it to PluginFeed."""


class _Session:
    def __init__(self):
        self.tabs = 0

    def new_page(self):
        self.tabs += 1
        return _Tab()


def _fake_feeds(monkeypatch, *, shared_ok, own_ok=lambda url: True):
    """PluginFeed's two ways in, without a browser: ``first`` (the page's own
    plugin page, which leaves its session headers) and ``first_shared``."""
    from fbarchive import plugin
    calls = []

    def first(self):
        calls.append(("own", self.page_url))
        self._headers = {"x-fb-lsd": f"LSD-{self.page_url}"}
        if not own_ok(self.page_url):
            raise PluginUnavailable("the plugin showed no timeline (a personal profile?)")
        return plugin.FeedPage(entries=[plugin.FeedEntry(self.page_url + "/posts/1", 1)]), "{}"

    def first_shared(self, headers):
        calls.append(("shared", self.page_url, headers["x-fb-lsd"]))
        if not shared_ok(self.page_url):
            raise PluginUnavailable("error 1357004")
        return plugin.FeedPage(entries=[plugin.FeedEntry(self.page_url + "/posts/1", 1)]), "{}"

    monkeypatch.setattr(plugin.PluginFeed, "first", first)
    monkeypatch.setattr(plugin.PluginFeed, "first_shared", first_shared)
    return calls


def test_plugin_tab_opens_one_plugin_page_and_asks_it_for_every_feed(monkeypatch):
    from fbarchive.plugin import PluginTab
    calls = _fake_feeds(monkeypatch, shared_ok=lambda url: url != "c")
    sess = _Session()
    tab = PluginTab(sess)
    for url in "abcd":
        tab.open(url)
    assert sess.tabs == 1
    # c's request failed from a's plugin: c's own plugin was opened, and its session
    # is the one shared from then on
    assert calls == [("own", "a"), ("shared", "b", "LSD-a"), ("shared", "c", "LSD-a"),
                     ("own", "c"), ("shared", "d", "LSD-c")]
    assert tab.shared


def test_plugin_tab_stops_sharing_when_only_own_plugins_work(monkeypatch):
    from fbarchive import plugin
    calls = _fake_feeds(monkeypatch, shared_ok=lambda url: False)
    tab = plugin.PluginTab(_Session())
    for url in "abcde":
        tab.open(url)
    assert not tab.shared
    assert [c[0] for c in calls] == ["own"] + ["shared", "own"] * plugin.SHARED_MISS_LIMIT + ["own"]


def test_plugin_tab_a_page_without_plugin_does_not_count_against_sharing(monkeypatch):
    from fbarchive import plugin
    _fake_feeds(monkeypatch, shared_ok=lambda url: url not in "bcd", own_ok=lambda url: url not in "bcd")
    tab = plugin.PluginTab(_Session())
    tab.open("a")
    for url in "bcd":
        with pytest.raises(PluginUnavailable):
            tab.open(url)
    assert tab.shared and tab._misses == 0
