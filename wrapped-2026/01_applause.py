#!/usr/bin/env python3
"""01 - Legtöbbet tapsolt / nevetett képviselő (taps / derültség).

Who got the most applause and laughter this year. The transcript logs the
House's reactions as parentheticals inside the speech they interrupted -
"(Taps a TISZA soraiban.)", "(Derültség az ellenzéki padsorokban.)" - so a
speaker's score is the number of sentences of *their own speeches* that carry
such a marker. "Moraj" (murmur) is counted too, as a bonus column.

Method
  1. /proceedings/search/breakdown over the year gives each speaker's count of
     matching sentences - the site's own search ("taps" also matches
     "(X tapsol.)", where one member applauds).
  2. That count also covers the turns a person spent in the chair, where the
     shorthand writers often log applause meant for the previous speaker or a
     vote result. For everyone who chaired at least once this year the count is
     redone exactly from their speech texts, keeping only their own speeches.

Reactions logged inside a chairing turn (roughly 7% of them) are attributed to
nobody.

Output: out/01_applause/applause.csv (+ summary.json)
"""
import argparse
from collections import defaultdict

import common as c

REACTIONS = {"taps": "applause", "derültség": "laughter", "moraj": "murmur"}


def main() -> None:
    ap = argparse.ArgumentParser(description="Most applauded / laughed-at speakers")
    ap.add_argument("--top", type=int, default=30, help="rows to print")
    args = ap.parse_args()

    days = c.sitting_days()
    details = c.session_details(days)
    speeches: dict[str, list[dict]] = defaultdict(list)
    for d in details:
        for sp in c.iter_speeches(d):
            pid = (sp.get("speaker") or {}).get("person_id")
            if pid:
                speeches[pid].append(sp)

    chairs = c.chairs()
    people: dict[str, dict] = {}
    year_totals = {}
    for word, key in REACTIONS.items():
        year_totals[key], _ = c.search_trend(word)
        ranked, _ = c.breakdown_tally([word])
        # No faction table here, so a chair outside the top 50 needs no
        # correction: complete=True skips them.
        ranked, _ = c.drop_chair_turns(ranked, [], [word], complete=True)
        for label, pid, n in ranked:
            row = people.setdefault(pid, {"person_id": pid, "name": label,
                                          **{k: None for k in REACTIONS.values()},
                                          "chaired": pid in chairs})
            row[key] = n
    # Someone in one reaction's top 50 but not another's: ask for their exact
    # count of the missing reaction instead of printing a misleading 0.
    for pid, row in people.items():
        for word, key in REACTIONS.items():
            if row[key] is None:
                raw = c.person_raw(pid, [word])
                row[key] = raw - c.chair_hits(pid, [word], raw=raw)

    for pid, row in people.items():
        sps = [s for s in speeches.get(pid, []) if not s["procedural"]]
        row["speeches"] = len(sps)
        row["faction"] = next(((s.get("faction") or {}).get("label")
                               for s in reversed(sps) if s.get("faction")), None)
        row["applause_per_speech"] = (round(row["applause"] / len(sps), 2)
                                      if sps else None)
        row["profile"] = f"{c.SITE}/representatives/{pid}"

    rows = sorted(people.values(), key=lambda r: (-r["applause"], -r["laughter"]))
    by_laughter = sorted(people.values(), key=lambda r: (-r["laughter"], -r["applause"]))

    out = c.out_dir("01_applause")
    fields = ["name", "faction", "applause", "laughter", "murmur", "speeches",
              "applause_per_speech", "chaired", "person_id", "profile"]
    c.write_csv(out / "applause.csv", rows, fields)
    c.write_json(out / "summary.json", {
        "year": c.YEAR, "sitting_days": len(days),
        "processing": c.processing_note(days),
        "sentences_with_marker_in_year": year_totals,
        "top_applause": rows[:10], "top_laughter": by_laughter[:10],
        "note": "Counts are sentences of the person's own (non-chairing) speeches "
                "containing the marker word (prefix match, as on the site search). "
                "Only the top 50 per reaction from the search breakdown are listed.",
    })
    c.print_table(rows, ["name", "faction", "applause", "laughter", "murmur", "speeches"],
                  args.top, f"Most applause, {c.YEAR}  (year total: {year_totals})")
    c.print_table(by_laughter, ["name", "faction", "laughter", "applause", "speeches"],
                  15, "Most laughter")
    print(f"\n-> {out}/applause.csv   ({c.http_summary()})")


if __name__ == "__main__":
    main()
