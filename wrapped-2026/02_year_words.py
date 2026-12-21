#!/usr/bin/env python3
"""02 - Top 10 szó / kifejezés idén (az idei évre leginkább jellemző szavak).

Candidates come from the sitting-day word clouds: each day's cloud
(/proceedings/sessions/{id}/wordcloud, top 200) ranks words by TF-IDF, i.e. by
how much more that day used them than the rest of its cycle. Summing those
scores over the year's sitting days gives the words that kept topping the
days ("weight").

The best candidates are then checked against the years before: the site search
counts each word's sentences in the year and in the reference window (from the
start of the earliest cycle the year touches up to the end of last year - for
2026, May 2022 - Dec 2025), per sitting day. "keyness" is how many times more
often it was said per sitting day this year than before (>1 = grew).
The CSV is sorted by score = weight x log2(1 + keyness).

Caveat: on the live site only the current cycle is lemmatized. Days of the
previous cycle (2026: 7 days, Jan-Mar) have raw inflected forms in their clouds
("kőolajvezetéket"), so their words are split across forms and weigh less.

Output: out/02_year_words/year_words.csv (+ summary.json)
"""
import argparse
import math
from collections import defaultdict

import common as c


def query_for(word: str) -> str | None:
    """A search query for a cloud word: a prefix term for anything long enough
    (catches the inflected forms), an exact token for short words, whose prefix
    would match unrelated words."""
    w = word.strip()
    if not w or w.startswith("-") or w.endswith("-"):
        return None
    if " " in w:
        return w                        # multi-word name: all words, same sentence
    return w if len(w) >= 6 else f'"{w}"'


def main() -> None:
    ap = argparse.ArgumentParser(description="Words of the year")
    ap.add_argument("--candidates", type=int, default=150,
                    help="how many top-weight words to check for keyness (0 = skip)")
    ap.add_argument("--min-hits", type=int, default=25,
                    help="minimum sentences this year for the keyness ranking")
    ap.add_argument("--top", type=int, default=30)
    args = ap.parse_args()

    days = c.sitting_days()
    clouds = c.get_many([(f"/proceedings/sessions/{d['id']}/wordcloud", {"limit": 200})
                         for d in days], label="word clouds")
    lemmatized = {}                      # period -> clouds carry entities/lemmas
    words: dict[str, dict] = {}
    spellings: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for day, cloud in zip(days, clouds):
        p = day["period_number"]
        ws = (cloud or {}).get("words") or []
        lemmatized[p] = lemmatized.get(p, False) or any(w["kind"] == "entity" for w in ws)
        for w in ws:
            key = w["text"].lower()
            spellings[key][w["text"]] += w["count"]
            row = words.setdefault(key, {"days": 0, "count": 0, "weight": 0.0,
                                         "kind": w["kind"], "periods": set()})
            row["days"] += 1
            row["count"] += w["count"]
            row["weight"] += w["weight"]
            row["periods"].add(p)
            if w["kind"] == "entity":
                row["kind"] = "entity"
    # The site folds an "-i" adjective into its noun within one day ("kamarai" ->
    # "kamara"); across days both survive, so fold them for the year too.
    for key in [k for k in words if len(k) > 4 and k.endswith("i") and k[:1].islower()]:
        base = key[:-1]
        if base in words and words[key]["kind"] != "entity":
            src, dst = words.pop(key), words[base]
            dst["days"] = max(dst["days"], src["days"])
            dst["count"] += src["count"]
            dst["weight"] += src["weight"]
            dst["periods"] |= src["periods"]
            for s, n in spellings.pop(key).items():
                spellings[base][s[:-1]] += n
    rows = []
    for key, r in words.items():
        forms = spellings[key]
        if r["kind"] == "entity" and any(s[:1].isupper() for s in forms):
            forms = {s: n for s, n in forms.items() if s[:1].isupper()}
        word = max(forms.items(), key=lambda kv: kv[1])[0]
        rows.append({"word": word, "kind": r["kind"], "days": r["days"],
                     "count": r["count"], "weight": round(r["weight"], 1),
                     "cycles": ",".join(map(str, sorted(r["periods"])))})
    rows.sort(key=lambda r: -r["weight"])

    # Keyness against the reference window, per sitting day.
    periods = c.periods_in_year()
    meta = c.get("/meta")
    ref_from = min(p["date_start"] for p in meta["periods"] if p["number"] in periods)
    ref_to = f"{c.YEAR - 1}-12-31"
    all_days = c.sitting_days(whole_periods=True)
    n_year = len(days)
    n_ref = sum(1 for d in all_days if ref_from <= d["date"] <= ref_to)
    if args.candidates and n_ref:
        todo = [r for r in rows if query_for(r["word"])][:args.candidates]
        c.log(f"keyness: {len(todo)} words, {n_year} sitting days in {c.YEAR} "
              f"vs {n_ref} in {ref_from}..{ref_to}")
        for i, r in enumerate(todo, 1):
            q = query_for(r["word"])
            try:
                _, buckets = c.search_trend(q, date_from=ref_from)
            except Exception as e:      # a too-broad term can hit the search budget
                c.log(f"  {r['word']}: {e}")
                continue
            hy = sum(b["hits"] for b in buckets if b["period"] >= f"{c.YEAR}")
            hr = sum(b["hits"] for b in buckets if ref_from[:7] <= b["period"] <= ref_to)
            r["query"] = q
            r["hits_year"], r["hits_before"] = hy, hr
            r["per_day_year"] = round(hy / n_year, 2)
            r["per_day_before"] = round(hr / n_ref, 2)
            r["keyness"] = round((hy / n_year) / ((hr + 0.5) / n_ref), 2)
            # Recommended ranking: topical across the year's days AND grown vs the
            # years before. Generic floor vocabulary (keyness <= 1) sinks; a name
            # new this year cannot win on growth alone.
            r["score"] = round(r["weight"] * math.log2(1 + r["keyness"]), 1)
            r["search"] = c.search_link(q)
            if i % 25 == 0:
                c.log(f"  keyness: {i}/{len(todo)}")

    rows.sort(key=lambda r: (-(r.get("score") or 0), -r["weight"]))
    grown = sorted((r for r in rows if r.get("hits_year", 0) >= args.min_hits),
                   key=lambda r: -r["keyness"])

    out = c.out_dir("02_year_words")
    fields = ["word", "kind", "score", "weight", "keyness", "days", "count", "cycles",
              "hits_year", "hits_before", "per_day_year", "per_day_before", "query", "search"]
    c.write_csv(out / "year_words.csv", rows, fields)
    c.write_json(out / "summary.json", {
        "year": c.YEAR, "sitting_days": n_year, "reference_window": [ref_from, ref_to],
        "reference_sitting_days": n_ref,
        "lemmatized_clouds_by_cycle": lemmatized,
        "top_by_score": rows[:args.top], "top_by_keyness": grown[:args.top],
    })
    c.print_table(rows, ["word", "kind", "score", "weight", "keyness", "days", "hits_year"],
                  args.top, f"Words of {c.YEAR}: score = summed day TF-IDF x log2(1 + keyness)")
    c.print_table(grown, ["word", "kind", "keyness", "per_day_year", "per_day_before",
                          "hits_year", "weight"], args.top,
                  f"Grew most vs {ref_from[:4]}-{c.YEAR - 1} (>= {args.min_hits} sentences)")
    print(f"\n-> {out}/year_words.csv   ({c.http_summary()})")


if __name__ == "__main__":
    main()
