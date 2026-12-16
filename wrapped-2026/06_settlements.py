#!/usr/bin/env python3
"""06 - Települések: a legtöbbet említett települések, az említések dátumaival
(oszlopdiagramhoz; Budapest és a top 10 külön).

The site's Települések module finds settlement names in the transcript
(gazetteer-based, Hungarian settlements only). Its per-settlement trend
(/settlements/{id}/trend) is per calendar year, so the year's count is exact
across the cycle change:

  1. candidates = the top --candidates settlements of each cycle the year
     touches (by that cycle's mentions);
  2. each candidate's mentions in the year from its trend;
  3. Budapest (01/000) on its own, and the top 10 outside Budapest (its
     districts, 01/xxx, are left out of that ranking and listed separately);
  4. for those 11, every mention's date from /settlements/{id}/mentions.

A settlement outside every cycle's candidate list cannot have more mentions this
year than the sum of the cut-off counts; the script checks that bound and warns
if the top 10 might be incomplete (then raise --candidates).

Output: out/06_settlements/
  top.csv             rank, settlement, mentions this year (+ Budapest, districts)
  by_day.csv          mentions per sitting day, one column per settlement
  by_month.csv        the same per month
  mentions.csv        every mention (date, settlement, speaker, sentence)
"""
import argparse
from collections import Counter, defaultdict

import common as c

BUDAPEST = "01/000"


def main() -> None:
    ap = argparse.ArgumentParser(description="Most mentioned settlements")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--candidates", type=int, default=200)
    args = ap.parse_args()

    periods = c.periods_in_year()
    cand: dict[str, dict] = {}
    cutoff = 0
    for p in periods:
        d = c.get("/settlements", {"period": p, "sort": "mentions", "mentioned": "yes",
                                   "limit": args.candidates})
        lst = d["settlements"]
        for s in lst:
            cand.setdefault(s["id"], s)
        # The weakest count that made this cycle's list: anything not listed has
        # at most this many in the cycle (only full lists bound anything).
        if len(lst) == args.candidates:
            cutoff += lst[-1]["mentions"]

    year = str(c.YEAR)
    trends = c.get_many([(f"/settlements/{sid}/trend", {"period": periods}) for sid in cand],
                        label="settlement trends")
    rows = []
    for (sid, s), t in zip(cand.items(), trends):
        n = next((b["hits"] for b in (t or {}).get("buckets") or [] if b["period"] == year), 0)
        if n:
            rows.append({"id": sid, "name": s["name"], "county": s["county"], "mentions": n,
                         "page": f"{c.SITE}/analyses/settlements/{sid}"})
    rows.sort(key=lambda r: (-r["mentions"], r["name"]))

    budapest = next((r for r in rows if r["id"] == BUDAPEST), None)
    districts = [r for r in rows if r["id"].startswith("01/") and r["id"] != BUDAPEST]
    others = [r for r in rows if not r["id"].startswith("01/")]
    for i, r in enumerate(others, 1):
        r["rank"] = i
    top = others[:args.top]
    complete = bool(top) and top[-1]["mentions"] > cutoff
    if not complete:
        c.log(f"WARNING: #{args.top} has {top[-1]['mentions'] if top else 0} mentions but an "
              f"unlisted settlement could have up to {cutoff}; raise --candidates")

    # Every mention's date for Budapest + the top N.
    chart = ([budapest] if budapest else []) + top
    mentions = []
    for r in chart:
        offset = 0
        while True:
            page = c.get(f"/settlements/{r['id']}/mentions",
                         {"period": periods, "limit": 100, "offset": offset})
            got = page["mentions"]
            mentions.extend({"settlement": r["name"], "date": m["date"], "surface": m["surface"],
                             "speaker": m["name"],
                             "faction": (m.get("faction") or {}).get("label"),
                             "sentence": m["text"], "agenda": m["agenda_title"],
                             "link": f"{c.SITE}/proceedings/{m['speech_uid']}"}
                            for m in got if (m["date"] or "").startswith(year))
            offset += page["limit"]
            # newest first: stop once past the year
            if offset >= page["total"] or not got or got[-1]["date"] < f"{year}-01-01":
                break
        c.log(f"  {r['name']}: dates fetched")

    names = [r["name"] for r in chart]
    days = c.sitting_days()
    by_day = defaultdict(Counter)
    for m in mentions:
        by_day[m["date"]][m["settlement"]] += 1
    day_rows = [{"date": d, **{n: by_day[d].get(n, 0) for n in names}}
                for d in sorted({x["date"] for x in days} | set(by_day))]
    by_month = defaultdict(Counter)
    for m in mentions:
        by_month[m["date"][:7]][m["settlement"]] += 1
    month_rows = [{"month": f"{year}-{mm:02d}",
                   **{n: by_month[f"{year}-{mm:02d}"].get(n, 0) for n in names}}
                  for mm in range(1, 13)]
    # The trend total and the listed mentions are the same rows; say so if not.
    for r in chart:
        listed = sum(1 for m in mentions if m["settlement"] == r["name"])
        if listed != r["mentions"]:
            c.log(f"  note: {r['name']}: trend says {r['mentions']}, {listed} mentions listed")

    out = c.out_dir("06_settlements")
    top_rows = (([{**budapest, "rank": "Budapest"}] if budapest else []) + top
                + [{**r, "rank": "district"} for r in districts])
    c.write_csv(out / "top.csv", top_rows, ["rank", "name", "county", "mentions", "id", "page"])
    c.write_csv(out / "by_day.csv", day_rows, ["date", *names])
    c.write_csv(out / "by_month.csv", month_rows, ["month", *names])
    c.write_csv(out / "mentions.csv", mentions)
    c.write_json(out / "summary.json", {
        "year": c.YEAR, "budapest": budapest, "top": top,
        "budapest_districts_total": sum(r["mentions"] for r in districts),
        "candidates_mentioned_this_year": len(rows), "top_is_complete": complete,
        "candidate_cutoff_bound": cutoff,
    })
    c.print_table(([budapest] if budapest else []) + top, ["name", "county", "mentions"],
                  args.top + 1, f"Settlements named most in {c.YEAR} (top {args.top} provably complete: {complete})")
    c.print_table(month_rows, ["month", *names[:6]], 12, "Per month (first 6 columns)")
    print(f"\n-> {out}/   ({c.http_summary()})")


if __name__ == "__main__":
    main()
