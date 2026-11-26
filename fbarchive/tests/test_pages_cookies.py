from __future__ import annotations

import json

import pytest

from fbarchive.cookies import (CookieError, account_id, load_cookies, missing_required,
                               parse_cookies, to_netscape)
from fbarchive.pages import normalize_page_url, read_pages_csv


@pytest.mark.parametrize("raw,expected", [
    ("https://www.facebook.com/OrbanViktor/", "https://www.facebook.com/orbanviktor"),
    ("https://m.facebook.com/SomePage?ref=bookmarks", "https://www.facebook.com/somepage"),
    ("facebook.com/SomePage/posts", "https://www.facebook.com/somepage"),
    ("https://www.facebook.com/pg/SomePage/about/", "https://www.facebook.com/somepage"),
    ("https://www.facebook.com/profile.php?id=100064123&sk=about", "https://www.facebook.com/profile.php?id=100064123"),
    ("https://www.facebook.com/people/Kovács-Béla/100064999/", "https://www.facebook.com/people/Kovács-Béla/100064999"),
    ("SomePage", "https://www.facebook.com/somepage"),
    ("https://fb.com/SomePage", "https://www.facebook.com/somepage"),
    ("http://127.0.0.1:8080/teszt/", "http://127.0.0.1:8080/teszt"),
])
def test_normalize_page_url(raw, expected):
    assert normalize_page_url(raw) == expected


def test_csv_semicolon_hungarian_headers_bom(tmp_path):
    p = tmp_path / "pages.csv"
    p.write_bytes(("﻿Név;Képviselő ID;Facebook;Frakció\n"
                   "Kovács Béla;v123;https://www.facebook.com/kovacsbela, https://www.facebook.com/kovacsbela.hivatalos;Fidesz\n"
                   "Nagy Anna;v456;;Tisza\n"
                   "Szabó Éva;v789;facebook.com/szaboeva;\n").encode("utf-8"))
    entries = read_pages_csv(p)
    assert [(e.rep_id, e.url) for e in entries] == [
        ("v123", "https://www.facebook.com/kovacsbela"),
        ("v123", "https://www.facebook.com/kovacsbela.hivatalos"),
        ("v789", "https://www.facebook.com/szaboeva"),
    ]
    assert entries[0].rep_name == "Kovács Béla" and entries[0].extra == {"Frakció": "Fidesz"}


def test_csv_english_comma(tmp_path):
    p = tmp_path / "pages.csv"
    p.write_text('name,id,url\n"Doe, John",42,https://www.facebook.com/johndoe\n')
    (e,) = read_pages_csv(p)
    assert (e.rep_name, e.rep_id, e.url) == ("Doe, John", "42", "https://www.facebook.com/johndoe")


def test_csv_without_url_column(tmp_path):
    p = tmp_path / "pages.csv"
    p.write_text("name,id\nX,1\n")
    with pytest.raises(ValueError):
        read_pages_csv(p)


def test_cookies_netscape():
    text = ("# Netscape HTTP Cookie File\n"
            ".facebook.com\tTRUE\t/\tTRUE\t1999999999\tc_user\t100001\n"
            "#HttpOnly_.facebook.com\tTRUE\t/\tTRUE\t1999999999\txs\t12%3Aabc\n"
            ".example.com\tTRUE\t/\tFALSE\t0\tother\t1\n")
    cookies = parse_cookies(text)
    assert {c["name"] for c in cookies} == {"c_user", "xs", "other"}
    xs = next(c for c in cookies if c["name"] == "xs")
    assert xs["httpOnly"] and xs["secure"] and xs["sameSite"] == "None"
    other = next(c for c in cookies if c["name"] == "other")
    assert other["expires"] == -1 and other["sameSite"] == "Lax"
    # round trip for yt-dlp
    assert "#HttpOnly_.facebook.com" in to_netscape(cookies)


def test_cookies_cookie_editor_json(tmp_path):
    data = [{"domain": ".facebook.com", "name": "c_user", "value": "100001", "path": "/",
             "secure": True, "httpOnly": False, "expirationDate": 1999999999.5,
             "sameSite": "no_restriction", "hostOnly": False, "session": False},
            {"domain": ".facebook.com", "name": "xs", "value": "abc", "secure": True,
             "httpOnly": True, "sameSite": "unspecified", "session": True},
            {"domain": "www.google.com", "name": "NID", "value": "x"}]
    p = tmp_path / "c.json"
    p.write_text(json.dumps(data))
    cookies = load_cookies(p)
    assert [c["name"] for c in cookies] == ["c_user", "xs"]          # google cookie dropped
    assert cookies[0]["expires"] == 1999999999.5 and cookies[1]["expires"] == -1
    assert account_id(cookies) == "100001" and missing_required(cookies) == []


def test_cookies_storage_state_and_header():
    state = {"cookies": [{"name": "c_user", "value": "1", "domain": ".facebook.com", "path": "/",
                          "expires": -1, "httpOnly": False, "secure": True, "sameSite": "None"}],
             "origins": []}
    assert parse_cookies(json.dumps(state))[0]["name"] == "c_user"
    header = parse_cookies("Cookie: c_user=100001; xs=12%3Aabc; datr=zzz")
    assert [c["name"] for c in header] == ["c_user", "xs", "datr"]
    assert all(c["domain"] == ".facebook.com" for c in header)
    with pytest.raises(CookieError):
        parse_cookies("   ")
