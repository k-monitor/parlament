#!/usr/bin/env python3
"""11 - Képviselők: kik beszéltek a legtöbbet idén.

Summed speaking time per person over the year's sitting days
(/proceedings/sessions/{id}), the same measure as the day page's "top
speakers" and the profiles: the length of each speech, chairing turns left
out. Exact across the cycle change because it is summed per day.

  speakers.csv   everyone who spoke (incl. ministers who are not MPs), with an
                 is_mp column; the printed ranking is MPs only
  factions.csv   speaking time per faction

Speech lengths on the newest sitting days can still be estimates (the
estimated_share column); the site refines them once the video is aligned.

Output: out/11_speakers/
"""
import argparse
from collections import Counter, defaultdict

import common as c


def main() -> None:
    ap = argparse.ArgumentParser(description="Who spoke most this year")
    ap.add_argument("--top", type=int, default=25)
    args = ap.parse_args()

    days = c.sitting_days()
    people = defaultdict(lambda: {"seconds": 0.0, "speeches": 0, "estimated": 0,
                                  "days": set(), "factions": Counter(), "longest": 0.0,
                                  "longest_uid": None})
    names = {}
    fac_seconds = Counter()
    for d in c.session_details(days):
        for sp in c.iter_speeches(d):
            pid = (sp.get("speaker") or {}).get("person_id")
            if not pid or sp["procedural"]:
                continue
            dur = sp.get("duration") or 0
            p = people[pid]
            names[pid] = sp["speaker"]["label"]
            p["seconds"] += dur
            p["speeches"] += 1
            p["estimated"] += bool((sp.get("timing") or {}).get("estimated"))
            p["days"].add(sp["date"])
            f = (sp.get("faction") or {}).get("label")
            if f:
                p["factions"][f] += 1
            fac_seconds[f or "-"] += dur
            if dur > p["longest"]:
                p["longest"], p["longest_uid"] = dur, sp["uid"]

    mps = set()
    for period in c.periods_in_year():
        offset = 0
        while True:
            r = c.get("/representatives", {"period": period, "role": "mp", "limit": 300,
                                           "offset": offset})
            mps.update(m["person_id"] for m in r["representatives"])
            offset += r["limit"]
            if offset >= r["total"]:
                break

    rows = []
    for pid, p in people.items():
        rows.append({
            "name": names[pid], "faction": p["factions"].most_common(1)[0][0] if p["factions"] else None,
            "is_mp": pid in mps, "time": c.hours(p["seconds"]),
            "hours": round(p["seconds"] / 3600, 2), "speeches": p["speeches"],
            "sitting_days": len(p["days"]),
            "avg_minutes": round(p["seconds"] / p["speeches"] / 60, 1),
            "longest_speech": c.hours(p["longest"]),
            "longest_link": f"{c.SITE}/proceedings/{p['longest_uid']}",
            "estimated_share": round(p["estimated"] / p["speeches"], 2),
            "person_id": pid, "profile": f"{c.SITE}/representatives/{pid}",
            "seconds": p["seconds"],
        })
    rows.sort(key=lambda r: -r["seconds"])
    mp_rows = [r for r in rows if r["is_mp"]]
    for i, r in enumerate(mp_rows, 1):
        r["mp_rank"] = i
    total = sum(fac_seconds.values())
    fac_rows = [{"faction": f, "time": c.hours(s), "hours": round(s / 3600, 1),
                 "share": f"{s / total:.1%}"} for f, s in fac_seconds.most_common()]

    out = c.out_dir("11_speakers")
    fields = ["mp_rank", "name", "faction", "is_mp", "time", "hours", "speeches",
              "sitting_days", "avg_minutes", "longest_speech", "longest_link",
              "estimated_share", "person_id", "profile"]
    c.write_csv(out / "speakers.csv", rows, fields)
    c.write_csv(out / "factions.csv", fac_rows)
    c.write_json(out / "summary.json", {
        "year": c.YEAR, "sitting_days": len(days), "processing": c.processing_note(days),
        "speakers": len(rows), "mps_who_spoke": len(mp_rows),
        "total_speaking_hours": round(total / 3600, 1),
        "top_mps": mp_rows[:10], "top_all": rows[:10], "factions": fac_rows,
    })
    c.print_table(mp_rows, ["mp_rank", "name", "faction", "time", "speeches", "sitting_days",
                            "avg_minutes"], args.top, f"MPs who spoke most in {c.YEAR}")
    non_mp = [r for r in rows[:args.top] if not r["is_mp"]]
    if non_mp:
        c.print_table(non_mp, ["name", "faction", "time", "speeches"], len(non_mp),
                      f"Non-MPs in the overall top {args.top}")
    c.print_table(fac_rows, ["faction", "time", "share"], 12, "By faction")
    print(f"\n-> {out}/speakers.csv   ({c.http_summary()})")


if __name__ == "__main__":
    main()
