#!/usr/bin/env python3
"""04 - Fura szavak: először elhangzott szavak.

Every word that debuted in the House this year: /proceedings/sessions/{id}/new-words
lists, per sitting day, the words never said before in any cycle ("Először
elhangzott szavak" on the day page). These are where the odd compounds turn up
(cipőkontextus, háttérdolgozó, pénzköteg) - this script collects them all so
they can be picked by hand.

  new_words.csv   every debut of the year, with date, count and a search link
  shortlist.csv   the likeliest picks: from lemmatized days, letters only, at
                  least --min-len letters, not an "-i" adjective, not a likely
                  truncated lemma; most-said first, then longest

Caveat: on the live site only the current cycle is lemmatized. On the previous
cycle's days (2026: Jan-Mar) "new" is per inflected form, so many of their
debuts are just a new suffix on an old word ("bénáknak"). Those rows are marked
lemmatized=no and kept out of the shortlist.

Context for picked words (who said it, in what sentence):
  04_new_words.py --context cipőkontextus háttérdolgozó
This uses /proceedings/search, which - like any visitor's search - is counted in
the site's search statistics; the main run never calls it.

Output: out/04_new_words/
"""
import argparse
import html
import re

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
    for r in rows:
        print(f"\n{r['word']}  {r['date']}  {r['speaker']}\n  {r['sentence']}\n  {r['link']}")
    print(f"\n-> {out}/context.csv")


def main() -> None:
    ap = argparse.ArgumentParser(description="First-said words of the year")
    ap.add_argument("--min-len", type=int, default=9, help="shortlist: minimum length")
    ap.add_argument("--context", nargs="+", metavar="WORD",
                    help="look up who said these words and in what sentence")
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

    rows = []
    for d, nw in zip(days, lists):
        for w in (nw or {}).get("words") or []:
            text = w["text"]
            rows.append({
                "word": text, "date": d["date"], "count": w["count"], "length": len(text),
                "cycle": d["period_number"],
                "lemmatized": "yes" if lemmatized.get(d["period_number"]) else "no",
                "maybe_truncated": "yes" if TRUNCATED.search(text) else "",
                "day_page": f"{c.SITE}/sessions/{d['id']}",
                "search": c.search_link(text),
            })
    rows.sort(key=lambda r: (r["date"], -r["count"], r["word"]))
    short = [r for r in rows
             if r["lemmatized"] == "yes" and LETTERS.match(r["word"])
             and r["word"][:1].islower() and r["length"] >= args.min_len
             and not r["word"].endswith("i") and not r["maybe_truncated"]]
    short.sort(key=lambda r: (-r["count"], -r["length"], r["word"]))

    out = c.out_dir("04_new_words")
    c.write_csv(out / "new_words.csv", rows)
    c.write_csv(out / "shortlist.csv", short)
    c.write_json(out / "summary.json", {
        "year": c.YEAR, "sitting_days": len(days), "debuts": len(rows),
        "shortlist": len(short), "lemmatized_by_cycle": lemmatized,
        "per_day": {d["date"] + "/" + d["id"]: len((nw or {}).get("words") or [])
                    for d, nw in zip(days, lists)},
    })
    c.print_table(short, ["word", "count", "date", "length"], 40,
                  f"{len(rows)} debuts in {c.YEAR}; shortlist of {len(short)} (most said first)")
    print(f"\n-> {out}/new_words.csv, shortlist.csv   ({c.http_summary()})")


if __name__ == "__main__":
    main()
