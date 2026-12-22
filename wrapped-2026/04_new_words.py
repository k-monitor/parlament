#!/usr/bin/env python3
"""04 - Fura szavak: először elhangzott szavak.

Every word that debuted in the House this year: /proceedings/sessions/{id}/new-words
lists, per sitting day, the words never said before in any cycle ("Először
elhangzott szavak" on the day page). These are where the odd compounds turn up
(cipőkontextus, háttérdolgozó, pénzköteg) - this script collects them all so
they can be picked by hand.

  new_words.csv   every debut of the year as the site lists it (base form
                  restored), with date, count, a search link and, for the
                  candidates, the check below
  shortlist.csv   the candidates that passed the check, most-said first, then
                  longest
  rejected.csv    the candidates that failed it, and why, with a link to the
                  earlier sentences

Candidates: letters only, at least --min-len letters (base form), not an "-i"
adjective, not a likely truncated lemma; and from a day the site lemmatized, or
else a word the dictionary reads as a noun or adjective (see the caveat).

The site's list is NOT reliable on its own:
  - it compares lemmas, and most earlier transcripts are stored only as
    inflected forms, so a word said thousands of times before can still
    "debut" (megkocogtatás: the stock stage direction "a csengő
    megkocogtatásával" has been in the transcripts since 1992);
  - the lemmatizer leaves some inflected forms as they are (háborúikkal,
    korrupcióddal), and every one of those "debuts";
  - it lists lemmatizer slips that nobody said (államvasuot, akaratereej).

So the script first restores the base form of an inflected word with a
Hungarian Hunspell dictionary (háborúikkal -> háború; the site's form is kept in
as_listed), then checks every candidate against the transcripts themselves with
the site search (prefix match, case- and accent-insensitive, every cycle since
1990, chairing turns included):

  said_before   a word starting with the base form was said before the debut
                day (said_before_as = what was searched, first_said = the month
                of the earliest such sentence)
  not_in_text   no word starting with the listed form was said on its debut
                day: a lemmatizer slip
  new           neither: the shortlist

A base form whose last vowel drops when inflected (birodalom -> birodalmat) is
searched as the vowel-less stem too ("magánbirodalm"). The prefix match is
generous on purpose. Its known cost: a word that only appeared earlier inside a
longer word ("egyciklus" < "egyciklusos") is rejected too, so look over the low
said_before counts in rejected.csv. --no-verify skips the check (at most a few
search-trend calls per candidate, ~5,000 candidates).

The dictionary: libhunspell (Arch: hunspell, Debian: libhunspell-1.7-0) and the
hu_HU.aff/.dic pair LibreOffice ships (hunspell-hu, or the two files from
github.com/LibreOffice/dictionaries/tree/master/hu_HU put in .dict/). Set
WRAPPED_HUNSPELL_DICT to another path prefix (without .aff/.dic). Without them
the base forms are not restored (a warning says so) and the inflected forms the
lemmatizer missed stay in the shortlist. A word the dictionary cannot parse
(streetfighternek) stays as listed.

Since 22 December 2026 the site reduces every listed word to its base form
with the same dictionary (both cycles), which removed most of the problems
above: 151 of 2,397 candidates were said before, against 2,210 of 4,699 the day
before. Its known slips: a word the dictionary knows only as a verb is dropped
("telefontok" = "tele-fon-tok"), and an -ú/-ű adjective is cut to its noun
("kontrollingagyú" -> "kontrollingagy").

Caveat: on the live site only the current cycle is lemmatized by a model. Before
22 December the previous cycle's days (2026: Feb-Mar) listed raw word forms, so
"new" was per inflected form and most debuts were a new suffix on an old word
("bénáknak").
With the dictionary those forms get their base form too and go through the same
check, but only when the dictionary reads them as a noun or adjective: a verb
form, or a form it cannot parse ("csernobilját"), may be inflected and is left
out (lemmatized=no, dictionary=other/unknown). Without the dictionary those
days are left out entirely.

Context for picked words (who said it, in what sentence):
  04_new_words.py --context cipőkontextus háttérdolgozó
This uses /proceedings/search, which - like any visitor's search - is counted in
the site's search statistics; the main run never calls it (the check uses
/proceedings/search/trend, which is not counted).

Output: out/04_new_words/
"""
import argparse
import ctypes
import ctypes.util
import html
import os
import re
import urllib.parse
from datetime import date, timedelta
from pathlib import Path

import common as c

LETTERS = re.compile(r"^[^\W\d_]+$")
# Lemmatizer leftovers: a stem cut before a suffix ("sekrestyé" < sekrestyébe,
# "reklámeszközö" < reklámeszközök, "cipőfűzőj" < cipőfűzője).
TRUNCATED = re.compile(r"(?:[áéö]|[aeiouáéíóöőúüű]j)$")


def context(words: list[str]) -> None:
    out = c.out_dir("04_new_words")
    rows = []
    for w in words:
        d = c.get("/proceedings/search", {**c.year_filters(), "q": w, "limit": 5,
                                          "sort": "date_asc"})
        for h in d.get("results") or []:
            rows.append({"word": w, "date": h["date"],
                         "speaker": (h.get("speaker") or {}).get("label"),
                         "faction": (h.get("faction") or {}).get("label"),
                         "sentence": html.unescape(re.sub(r"</?mark>", "", h.get("highlighted") or "")),
                         "agenda": h.get("agenda_title"),
                         "link": f"{c.SITE}/proceedings/{h['speech_uid']}"})
        c.log(f"  {w}: {d.get('total')} hits")
    c.write_csv(out / "context.csv", rows)
    c.print_table(rows, ["word", "date", "speaker", "faction", "sentence", "link"], len(rows))
    print(f"\n-> {out}/context.csv")


def _day_before(iso: str) -> str:
    return (date.fromisoformat(iso) - timedelta(days=1)).isoformat()


def _trend(word: str, **dates) -> tuple:
    return "/proceedings/search/trend", {"q": word, **dates}


def _hits(trend) -> int:
    if trend is None:
        raise RuntimeError("search trend came back empty")
    return sum(b["hits"] for b in trend.get("buckets") or [])


# ---------------------------------------------------------------------------
# Hungarian dictionary (optional): turns the inflected forms the site's
# lemmatizer left in its list back into their base form
# ---------------------------------------------------------------------------
# libhunspell through ctypes, so the script still needs only the standard
# library; the hu_HU dictionary is the one LibreOffice ships. Without either the
# step is skipped with a warning, and inflected forms stay in the shortlist.

DICT_PATHS = (os.environ.get("WRAPPED_HUNSPELL_DICT", ""), str(c.HERE / ".dict" / "hu_HU"),
              "/usr/share/hunspell/hu_HU", "/usr/share/myspell/hu_HU",
              "/usr/share/myspell/dicts/hu_HU")
_PP = ctypes.POINTER(ctypes.POINTER(ctypes.c_char_p))


class Dictionary:
    def __init__(self, prefix: str):
        lib = None
        for name in (ctypes.util.find_library("hunspell-1.7"), "libhunspell-1.7.so.0",
                     ctypes.util.find_library("hunspell")):
            try:
                lib = ctypes.CDLL(name) if name else None
            except OSError:
                continue
            if lib:
                break
        if lib is None:
            raise OSError("libhunspell not found")
        lib.Hunspell_create.restype = ctypes.c_void_p
        lib.Hunspell_create.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        lib.Hunspell_analyze.argtypes = [ctypes.c_void_p, _PP, ctypes.c_char_p]
        lib.Hunspell_analyze.restype = ctypes.c_int
        lib.Hunspell_stem2.argtypes = [ctypes.c_void_p, _PP,
                                       ctypes.POINTER(ctypes.c_char_p), ctypes.c_int]
        lib.Hunspell_stem2.restype = ctypes.c_int
        lib.Hunspell_free_list.argtypes = [ctypes.c_void_p, _PP, ctypes.c_int]
        self.lib, self.prefix = lib, prefix
        self.h = lib.Hunspell_create(f"{prefix}.aff".encode(), f"{prefix}.dic".encode())

    def _take(self, out, n: int) -> list[str]:
        try:
            return [out[i].decode("utf-8", "replace") for i in range(n)]
        finally:
            self.lib.Hunspell_free_list(self.h, ctypes.byref(out), n)

    def analyze(self, word: str) -> list[str]:
        out = ctypes.POINTER(ctypes.c_char_p)()
        return self._take(out, self.lib.Hunspell_analyze(self.h, ctypes.byref(out),
                                                         word.encode("utf-8")))

    def stem_of(self, analysis: str) -> list[str]:
        out = ctypes.POINTER(ctypes.c_char_p)()
        arr = (ctypes.c_char_p * 1)(analysis.encode("utf-8"))
        return self._take(out, self.lib.Hunspell_stem2(self.h, ctypes.byref(out), arr, 1))


def open_dictionary() -> Dictionary | None:
    for prefix in DICT_PATHS:
        if prefix and Path(prefix + ".aff").is_file() and Path(prefix + ".dic").is_file():
            try:
                return Dictionary(prefix)
            except OSError as e:
                c.log(f"  Hungarian dictionary unusable ({e})")
                return None
    return None


def _reading(analysis: str) -> tuple[bool, bool]:
    """(noun/adjective?, inflected?) for one Hunspell analysis. Only the head of
    a compound counts (the fields after the last "pa:"); the category follows
    the derivations ("röplabdázik" + -Ás = a noun); a case, number or possessive
    ending ("is:INSTR", "is:PLUR") makes the reading inflected."""
    fields = analysis.split()
    last = max((i for i, f in enumerate(fields) if f.startswith("pa:")), default=-1)
    cat, inflected = "", False
    for f in fields[last + 1:]:
        tag, _, val = f.partition(":")
        end = val.rsplit("_", 1)[-1]
        if tag == "po" and not cat:
            cat = "content" if val in ("noun", "noun_prs", "adj") else "other"
        elif tag in ("ds", "is") and end in ("noun", "adj"):
            cat = "content"
        elif tag in ("ds", "is") and end in ("vrb", "adv", "inf"):
            cat = "other"
        elif tag == "is" and val != "NOM":
            inflected = True
    return cat == "content", inflected


def base_form(d: Dictionary, word: str) -> tuple[str, str]:
    """(base form, kind). kind: "content" when the dictionary reads the word as a
    noun or adjective, "other" when it knows it only as something else (a verb,
    an adverb), "unknown" when it cannot parse it. The base form is the stem
    when every noun/adjective reading is inflected (háborúikkal -> háború,
    eszkortgyereket -> eszkortgyerek), else the word itself. Verb readings are
    ignored: the dictionary also reads "telefontok" as "tele-fon-tok" (you
    weave)."""
    analyses = d.analyze(word)
    readings = [(a, infl) for a in analyses for content, infl in [_reading(a)] if content]
    kind = "content" if readings else "other" if analyses else "unknown"
    if not readings or not all(infl for _a, infl in readings):
        return word, kind
    stems = {s for a, _i in readings for s in d.stem_of(a) if s[:1].islower()}
    if not stems or word in stems:
        return word, kind

    def shared(s: str) -> int:
        return next((i for i, (x, y) in enumerate(zip(s, word)) if x != y), min(len(s), len(word)))
    return max(sorted(stems), key=lambda s: (shared(s), -len(s))), kind


# A stem that drops its last vowel when inflected (birodalom -> birodalmat,
# kérelem -> kérelmek, bokor -> bokrot): its inflected forms do not start with
# the base form, so the vowel-less stem is searched as well.
EPENTHETIC = re.compile(r"(?<=[^aeiouáéíóöőúüű])[aeoö](?=[lmrk]$)")


def _oblique(word: str) -> list[str]:
    alt = EPENTHETIC.sub("", word, count=1)
    return [alt] if alt != word else []


# For a word the dictionary cannot parse: a case ending unlikely to end a base
# form, then a plural (streetfighternek -> streetfighter, konteókkal -> konteó,
# pestújhelyiekért -> pestújhelyi). Short endings (-t, -on, -ra) are left alone:
# too many base forms end that way.
CASE_ENDING = re.compile(r"(?:nak|nek|ban|ben|ból|ből|ról|ről|tól|től|hoz|hez|höz|ért|"
                         r"ként|val|vel|kal|kel|[aeoö]?k[ae]t)$")
PLURAL = re.compile(r"(?:(?<=[^aeiouáéíóöőúüű])|(?<=i))[aeoö]k$|(?<=[aeiouáéíóöőúüű])k$")


def _stripped(word: str) -> list[str]:
    stem = CASE_ENDING.sub("", word, count=1)
    if stem == word:
        return []
    stem = PLURAL.sub("", stem, count=1)
    return [stem] if len(stem) >= 6 else []


def _terms(r: dict) -> list[str]:
    """What to search before the debut day: the base form, its vowel-less stem,
    and for a word the dictionary cannot parse, the word without its ending."""
    extra = _stripped(r["word"]) if r.get("dictionary") == "unknown" else []
    return [r["word"]] + _oblique(r["word"]) + extra


# ---------------------------------------------------------------------------
# The check against the transcripts
# ---------------------------------------------------------------------------

def _count(rows: list[dict], field: str, terms, dates, label: str) -> None:
    """row[field] = the search hits of the row's first term that has any (each
    term tried in turn, only for rows still at zero), row[field + "_as"] = that
    term, row[field + "_from"] = the earliest bucket."""
    todo = [(r, list(terms(r))) for r in rows]
    for r in rows:
        r[field], r[field + "_as"], r[field + "_from"] = 0, "", ""
    while todo:
        got = c.get_many([_trend(ts[0], **dates(r)) for r, ts in todo], label=label)
        nxt = []
        for (r, ts), t in zip(todo, got):
            if n := _hits(t):
                r[field], r[field + "_as"] = n, ts[0]
                r[field + "_from"] = t["buckets"][0]["period"]
            elif len(ts) > 1:
                nxt.append((r, ts[1:]))
        todo = nxt


def verify(cands: list[dict]) -> None:
    """Check each candidate against the transcripts: was a word starting with its
    base form (or another of its _terms) said before the debut day, in any
    cycle, and was a word starting with the listed form said on the day itself?
    Fills said_before / first_said / debut_hits / verdict / earlier_search."""
    _count(cands, "said_before", _terms,
           lambda r: {"date_to": _day_before(r["date"])}, "said before?")
    unseen = [r for r in cands if not r["said_before"]]
    _count(unseen, "debut_hits", lambda r: [r["as_listed"] or r["word"]] + _oblique(r["word"]),
           lambda r: {"date_from": r["date"], "date_to": r["date"]}, "said that day?")
    for r in cands:
        r["first_said"] = r.pop("said_before_from")
        if r["said_before"]:
            r["verdict"] = "said_before"
            r["earlier_search"] = f"{c.SITE}/search?" + urllib.parse.urlencode(
                {"q": r["said_before_as"], "date_to": _day_before(r["date"]), "cycle": "all"})
        elif not r.get("debut_hits"):
            r["verdict"] = "not_in_text"
        else:
            r["verdict"] = "new"


def _most_said(r: dict) -> tuple:
    return -r["count"], -r["length"], r["word"]


def main() -> None:
    ap = argparse.ArgumentParser(description="First-said words of the year")
    ap.add_argument("--min-len", type=int, default=9, help="shortlist: minimum length")
    ap.add_argument("--context", nargs="+", metavar="WORD",
                    help="look up who said these words and in what sentence")
    ap.add_argument("--no-verify", action="store_true",
                    help="skip the check against earlier transcripts (shortlist = "
                         "every candidate, as before)")
    args = ap.parse_args()
    if args.context:
        return context(args.context)

    days = c.sitting_days()
    lists = c.get_many([(f"/proceedings/sessions/{d['id']}/new-words", {"limit": 400})
                        for d in days], label="new-word lists")
    clouds = c.get_many([(f"/proceedings/sessions/{d['id']}/wordcloud", {"limit": 200})
                         for d in days], label="word clouds")
    # A cycle is lemmatized on the live site when its clouds carry entities.
    lemmatized: dict[int, bool] = {}
    for d, cl in zip(days, clouds):
        p = d["period_number"]
        lemmatized[p] = lemmatized.get(p, False) or any(
            w["kind"] == "entity" for w in (cl or {}).get("words") or [])

    dic = open_dictionary()
    if dic is None:
        c.log("  WARNING: no Hungarian Hunspell dictionary (hu_HU.aff/.dic) found - inflected "
              "forms stay in the list. Put one in .dict/ or set WRAPPED_HUNSPELL_DICT.")
    rows = []
    for d, nw in zip(days, lists):
        lemm = bool(lemmatized.get(d["period_number"]))
        for w in (nw or {}).get("words") or []:
            text = w["text"]
            base, kind = (base_form(dic, text) if dic and LETTERS.match(text)
                          else (text, "unchecked"))
            rows.append({
                "word": base, "as_listed": text if base != text else "",
                "date": d["date"], "count": w["count"], "length": len(base),
                "cycle": d["period_number"], "lemmatized": "yes" if lemm else "no",
                "dictionary": kind,
                "maybe_truncated": "yes" if lemm and TRUNCATED.search(text) else "",
                "day_page": f"{c.SITE}/sessions/{d['id']}",
                "search": c.search_link(base),
            })
    rows.sort(key=lambda r: (r["date"], -r["count"], r["word"]))
    # A day the site did not lemmatize lists raw word forms. With the dictionary
    # they are usable too, as long as it reads them as a noun or adjective (what
    # the lemmatized lists hold): a form it cannot parse may be inflected, and
    # then the prefix check would miss the word's earlier forms.
    cands = [r for r in rows
             if (r["lemmatized"] == "yes" or r["dictionary"] == "content")
             and LETTERS.match(r["word"])
             and r["word"][:1].islower() and r["length"] >= args.min_len
             and not r["word"].endswith("i") and not r["maybe_truncated"]]
    if not args.no_verify:
        verify(cands)
    short: dict = {}
    for r in cands:
        if r.get("verdict", "new") != "new":
            continue
        # Two inflected forms of one word on its debut day become one entry.
        if r["word"] in short:
            first = short[r["word"]]
            first["count"] += r["count"]
            first["as_listed"] = ", ".join(x for x in (first["as_listed"], r["as_listed"]) if x)
        else:
            short[r["word"]] = dict(r)
    # Two forms of one word on one day that the dictionary could not unite
    # (gyógyszerkérelem, gyógyszerkérelmek): the longer one joins the shorter.
    kept: list[dict] = []
    for r in sorted(short.values(), key=lambda r: (r["date"], r["length"], r["word"])):
        word = c.fold(r["word"])
        host = next((k for k in kept if k["date"] == r["date"] and any(
            word.startswith(c.fold(t)) for t in [k["word"]] + _oblique(k["word"]))), None)
        if host is None:
            kept.append(r)
            continue
        host["count"] += r["count"]
        host["as_listed"] = ", ".join(x for x in (host["as_listed"], r["as_listed"] or r["word"]) if x)
    short = sorted(kept, key=_most_said)
    rejected = [r for r in cands if r.get("verdict", "new") != "new"]
    rejected.sort(key=lambda r: (r["verdict"], *_most_said(r)))
    verdicts: dict[str, int] = {}
    for r in cands:
        v = r.get("verdict", "unchecked")
        verdicts[v] = verdicts.get(v, 0) + 1

    out = c.out_dir("04_new_words")
    fields = ["word", "as_listed", "date", "count", "length", "cycle", "lemmatized",
              "dictionary", "maybe_truncated", "verdict", "said_before", "said_before_as", "first_said",
              "debut_hits", "day_page", "search", "earlier_search"]
    c.write_csv(out / "new_words.csv", rows, fields)
    c.write_csv(out / "shortlist.csv", short, fields)
    c.write_csv(out / "rejected.csv", rejected, fields)
    c.write_json(out / "summary.json", {
        "year": c.YEAR, "sitting_days": len(days), "debuts": len(rows),
        "candidates": len(cands), "verdicts": verdicts, "shortlist": len(short),
        "dictionary": dic.prefix if dic else None,
        "base_forms_restored": sum(1 for r in cands if r["as_listed"]),
        "lemmatized_by_cycle": lemmatized,
        "per_day": {d["date"] + "/" + d["id"]: len((nw or {}).get("words") or [])
                    for d, nw in zip(days, lists)},
    })
    c.print_table(short, ["word", "count", "date", "length", "as_listed"], 200,
                  f"{len(rows)} debuts listed by the site in {c.YEAR}; {len(cands)} candidates "
                  f"({', '.join(f'{k}: {v}' for k, v in sorted(verdicts.items()))}); "
                  f"shortlist of {len(short)} (most said first)")
    print(f"\n-> {out}/shortlist.csv, rejected.csv, new_words.csv   ({c.http_summary()})")


if __name__ == "__main__":
    main()
