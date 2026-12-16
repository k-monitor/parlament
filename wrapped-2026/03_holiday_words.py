#!/usr/bin/env python3
"""03 - Ki mondta legtöbbször? (karácsony, virgács, cica, pezsgő, bejgli, ...)

Holiday-themed words: who said each one most often this year, straight from the
public site search (/proceedings/search/trend for the total,
/proceedings/search/breakdown for the speakers and factions). A bare word is a
prefix term, as on the site: "karácsony" also counts "karácsonyi",
"karácsonykor", "karácsonyfa". The unit is a sentence.

"karácsony" is mostly Karácsony Gergely, the mayor of Budapest, so sentences
naming him ("Karácsony Gergely...", "Karácsony főpolgármester") are subtracted.
A bare "Karácsony" that still means the mayor cannot be told apart and stays in.
The speaker and faction tables leave out what was said from the chair (the
total does not).

Usage
  03_holiday_words.py                 the default word list below
  03_holiday_words.py hó szánkó       your own words instead (no subtraction)

Output: out/03_holiday_words/holiday_words.csv, holiday_speakers.csv
"""
import argparse
from collections import Counter, defaultdict

import common as c

# label -> queries to add up, queries to subtract (each a subset of the first)
TERMS = {
    "karácsony": (["karácsony"], ["Karácsony-Gergely", "Karácsony-főpolgármester"]),
    "virgács": (["virgács"], []),
    "cica": (["cica"], []),
    "pezsgő": (["pezsgő"], []),
    "bejgli": (["bejgli", "beigli"], []),
    # extras on the same theme
    "Mikulás": (["Mikulás"], []),
    "szaloncukor": (["szaloncukor"], []),
    "advent": (["advent"], []),
    "fenyőfa": (["fenyőfa"], []),
    "ajándék": (["ajándék"], []),
    "halászlé": (["halászlé"], []),
    "töltött káposzta": (["töltött-káposzt"], []),
    "Jézuska": (["Jézuska"], []),
    "macska": (["macska"], []),
}
def main() -> None:
    ap = argparse.ArgumentParser(description="Who said the holiday words most")
    ap.add_argument("words", nargs="*", help="your own words instead of the default list")
    args = ap.parse_args()
    terms = {w: ([w], []) for w in args.words} if args.words else TERMS

    # Each speaker's faction this year, from the sitting-day crawl.
    days = c.sitting_days()
    factions: dict[str, Counter] = defaultdict(Counter)
    for d in c.session_details(days):
        for sp in c.iter_speeches(d):
            pid = (sp.get("speaker") or {}).get("person_id")
            if pid and sp.get("faction"):
                factions[pid][sp["faction"]["label"]] += 1

    summary, speaker_rows = [], []
    for label, (qs, minus) in terms.items():
        total = sum(c.search_trend(q)[0] for q in qs) - sum(c.search_trend(q)[0] for q in minus)
        speakers, s_ok = c.breakdown_tally(qs, minus, "speakers")
        facs, _ = c.breakdown_tally(qs, minus, "factions")
        speakers, facs = c.drop_chair_turns(speakers, facs, qs, minus, complete=s_ok)
        for rank, (name, pid, n) in enumerate(speakers, 1):
            speaker_rows.append({
                "term": label, "rank": rank, "name": name, "hits": n,
                "faction": (factions[pid].most_common(1)[0][0] if factions.get(pid) else None),
                "person_id": pid})
        top = speakers[:3]
        summary.append({
            "term": label, "sentences": total,
            "top_speaker": top[0][0] if top else None,
            "top_speaker_hits": top[0][2] if top else None,
            "top3": "; ".join(f"{n} ({h})" for n, _, h in top),
            "top_faction": f"{facs[0][0]} ({facs[0][2]})" if facs else None,
            "speakers": len(speakers),
            "complete": s_ok,
            "queries": " + ".join(qs) + "".join(f" - {m}" for m in minus),
            "search": c.search_link(qs[0]),
        })
        c.log(f"  {label}: {total}")

    out = c.out_dir("03_holiday_words")
    c.write_csv(out / "holiday_words.csv", summary)
    c.write_csv(out / "holiday_speakers.csv", speaker_rows)
    c.print_table(summary, ["term", "sentences", "top_speaker", "top_speaker_hits",
                            "top_faction", "top3"], 40,
                  f"Holiday words in {c.YEAR}: who said them most (sentences)")
    print(f"\n-> {out}/holiday_words.csv, holiday_speakers.csv   ({c.http_summary()})")


if __name__ == "__main__":
    main()
