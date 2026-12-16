#!/usr/bin/env python3
"""05 - Bekiabálások: ki kiabált be (szólt be, szólított meg mást) a legtöbbször,
és mi volt a leggyakrabban bekiabált mondat.

The site's Közbeszólások module extracts the heckles the shorthand writers
record inside the interrupted speech - "(Balla György: Úgy van!)" - with who
shouted and at whom. This script pages through every sitting day of the year
(/interjections/list?session=...), so the year is exact even across the cycle
change, and tallies:

  hecklers.csv   who shouted most (made)
  targets.csv    who was shouted at most (received)
  pairs.csv      the most frequent heckler -> speaker pairs
  phrases.csv    the most often shouted texts (case/punctuation-insensitive)
  all.csv        every interjection of the year

As on the site, heckles shouted while the chair held the floor (votes, the
chair's announcements) are left out, as are those whose shouter or target the
module could not resolve to one person.

Output: out/05_interjections/
"""
import argparse
import re
from collections import Counter, defaultdict

import common as c


def normalize(text: str) -> str:
    t = c.fold(text)
    t = re.sub(r"[^\w\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def main() -> None:
    ap = argparse.ArgumentParser(description="Interjections of the year")
    ap.add_argument("--top", type=int, default=25)
    args = ap.parse_args()

    days = c.sitting_days()
    factions: dict[str, Counter] = defaultdict(Counter)
    for d in c.session_details(days):
        for sp in c.iter_speeches(d):
            pid = (sp.get("speaker") or {}).get("person_id")
            if pid and sp.get("faction"):
                factions[pid][sp["faction"]["label"]] += 1

    def faction(pid):
        return factions[pid].most_common(1)[0][0] if factions.get(pid) else None

    rows = []
    for i, d in enumerate(days, 1):
        offset = 0
        while True:
            page = c.get("/interjections/list", {"session": d["id"], "limit": 100,
                                                 "offset": offset})
            rows.extend(page["interjections"])
            offset += page["limit"]
            if offset >= page["total"]:
                break
        if i % 10 == 0 or i == len(days):
            c.log(f"  days: {i}/{len(days)}  ({len(rows)} interjections)")

    names = {}
    made, received, pairs = Counter(), Counter(), Counter()
    phrase_count, phrase_forms = Counter(), defaultdict(Counter)
    phrase_people = defaultdict(Counter)
    flat = []
    for r in rows:
        s, t = r["speaker"], r["target"]
        names[s["person_id"]], names[t["person_id"]] = s["label"], t["label"]
        made[s["person_id"]] += 1
        received[t["person_id"]] += 1
        pairs[(s["person_id"], t["person_id"])] += 1
        key = normalize(r["text"])
        if key:
            phrase_count[key] += 1
            phrase_forms[key][r["text"].strip()] += 1
            phrase_people[key][s["label"]] += 1
        flat.append({"date": r["date"], "heckler": s["label"], "target": t["label"],
                     "text": r["text"], "agenda": r["agenda_title"],
                     "link": f"{c.SITE}/proceedings/{r['speech_uid']}"})

    def people(counter, other):
        return [{"rank": i, "name": names[pid], "faction": faction(pid), "count": n,
                 other: (received if other == "received" else made)[pid],
                 "person_id": pid}
                for i, (pid, n) in enumerate(counter.most_common(), 1)]

    hecklers = people(made, "received")
    targets = people(received, "made")
    pair_rows = [{"rank": i, "heckler": names[a], "heckler_faction": faction(a),
                  "target": names[b], "target_faction": faction(b), "count": n}
                 for i, ((a, b), n) in enumerate(pairs.most_common(), 1)]
    phrases = [{"rank": i, "text": phrase_forms[k].most_common(1)[0][0], "count": n,
                "people": len(phrase_people[k]),
                "said_most_by": "; ".join(f"{p} ({m})" for p, m in phrase_people[k].most_common(3))}
               for i, (k, n) in enumerate(phrase_count.most_common(), 1)]
    fac_made = Counter()
    for pid, n in made.items():
        fac_made[faction(pid) or "-"] += n

    out = c.out_dir("05_interjections")
    c.write_csv(out / "hecklers.csv", hecklers)
    c.write_csv(out / "targets.csv", targets)
    c.write_csv(out / "pairs.csv", pair_rows)
    c.write_csv(out / "phrases.csv", phrases)
    c.write_csv(out / "all.csv", flat)
    c.write_json(out / "summary.json", {
        "year": c.YEAR, "sitting_days": len(days), "interjections": len(rows),
        "hecklers": len(made), "by_heckler_faction": dict(fac_made.most_common()),
        "top_hecklers": hecklers[:10], "top_targets": targets[:10],
        "top_pairs": pair_rows[:10], "top_phrases": phrases[:20],
    })
    c.print_table(hecklers, ["rank", "name", "faction", "count", "received"], args.top,
                  f"{len(rows)} interjections in {c.YEAR}: who shouted most")
    c.print_table(targets, ["rank", "name", "faction", "count", "made"], 10,
                  "Shouted at most")
    c.print_table(pair_rows, ["heckler", "target", "count"], 10, "Pairs")
    c.print_table(phrases, ["text", "count", "people", "said_most_by"], args.top,
                  "Most shouted")
    print(f"\n-> {out}/   ({c.http_summary()})")


if __name__ == "__main__":
    main()
