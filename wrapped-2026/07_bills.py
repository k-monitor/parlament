#!/usr/bin/env python3
"""07 - A legtöbbet tárgyalt törvényjavaslat idén (a felszólalások időhossza
alapján).

Every agenda item names the iromány it is about - "Általános vita lefolytatása
(T/1111) A médiaszolgáltatásokról..." - so the year's sitting days
(/proceedings/sessions/{id}) give, per bill, the summed length of the speeches
made on it across all its stages (general debate, committee reports, detailed
debate, closing words, ...). Chairing turns are left out of the time; a bill is
keyed by cycle + number (T/ numbers restart each cycle).

  bills.csv       törvényjavaslatok (T/), longest-debated first
  all_items.csv   every iromány debated this year (T, H, B, S, I, A, ...)

The top rows are matched to the site's bill pages (/bills) for status and link.
Speech times on the newest sitting days can still be estimates (the
estimated_share column).

Output: out/07_bills/
"""
import argparse
import re
from collections import defaultdict

import common as c

IROMANY = re.compile(r"\(([A-Z])/(\d+)\)")
TYPES = {"T": "törvényjavaslat", "H": "határozati javaslat", "B": "beszámoló",
         "S": "személyi javaslat", "I": "interpelláció", "A": "azonnali kérdés",
         "K": "írásbeli kérdés", "J": "jelentés"}


def bill_index(period: int, main_type: str) -> dict:
    """bill_number -> bill row for one cycle, by browsing /bills (no keyword, so
    nothing is recorded in the site's search statistics)."""
    out, offset = {}, 0
    while True:
        d = c.get("/bills", {"period": period, "main_type": main_type,
                             "limit": 200, "offset": offset})
        for b in d.get("bills") or d.get("items") or []:
            out[b["bill_number"]] = b
        offset += d["limit"]
        if offset >= d["total"]:
            return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Most debated bills of the year")
    ap.add_argument("--types", default="T", help="iromány types for bills.csv, e.g. T or T,H")
    ap.add_argument("--top", type=int, default=15)
    args = ap.parse_args()
    wanted = set(args.types.split(","))

    days = c.sitting_days()
    items = defaultdict(lambda: {"seconds": 0.0, "all_seconds": 0.0, "speeches": 0,
                                 "estimated": 0, "speakers": set(), "dates": set(),
                                 "stages": set(), "titles": defaultdict(int)})
    for d in c.session_details(days):
        for sp in c.iter_speeches(d):
            title = sp["agenda"].get("official_title") or ""
            for typ, num in sorted(set(IROMANY.findall(title))):
                it = items[(sp["period"], f"{typ}/{num}")]
                dur = sp.get("duration") or 0
                it["all_seconds"] += dur
                it["dates"].add(sp["date"])
                head, _, rest = title.partition(f"({typ}/{num})")
                it["stages"].add(head.strip())
                it["titles"][rest.strip()] += 1
                if sp["procedural"]:
                    continue
                it["seconds"] += dur
                it["speeches"] += 1
                it["estimated"] += bool((sp.get("timing") or {}).get("estimated"))
                if (sp.get("speaker") or {}).get("person_id"):
                    it["speakers"].add(sp["speaker"]["person_id"])

    rows = []
    for (period, number), it in items.items():
        rows.append({
            "iromany": number, "type": TYPES.get(number[0], number[0]), "cycle": period,
            "title": max(it["titles"].items(), key=lambda kv: kv[1])[0],
            "hours": round(it["seconds"] / 3600, 2), "time": c.hours(it["seconds"]),
            "speeches": it["speeches"], "speakers": len(it["speakers"]),
            "sitting_days": len(it["dates"]),
            "first": min(it["dates"]), "last": max(it["dates"]),
            "stages": " | ".join(sorted(s for s in it["stages"] if s)),
            "estimated_share": round(it["estimated"] / it["speeches"], 2) if it["speeches"] else None,
            "seconds": round(it["seconds"]),
        })
    rows.sort(key=lambda r: -r["seconds"])
    bills = [r for r in rows if r["iromany"][0] in wanted]
    for i, r in enumerate(bills, 1):
        r["rank"] = i

    # Status + link for the top bills.
    index = {}
    for period, typ in sorted({(r["cycle"], r["iromany"][0]) for r in bills[:args.top]}):
        index[(period, typ)] = bill_index(period, typ)
    for r in bills[:args.top]:
        b = index.get((r["cycle"], r["iromany"][0]), {}).get(r["iromany"])
        if b:
            r["status"] = b.get("status")
            r["sponsors"] = "; ".join(s.get("label") or s.get("name") or "" for s in b.get("sponsors") or [])
            r["page"] = f"{c.SITE}/bills/{b['id']}"

    out = c.out_dir("07_bills")
    fields = ["rank", "iromany", "cycle", "title", "time", "hours", "speeches", "speakers",
              "sitting_days", "first", "last", "status", "sponsors", "stages",
              "estimated_share", "page"]
    c.write_csv(out / "bills.csv", bills, fields)
    c.write_csv(out / "all_items.csv", rows,
                [f for f in fields if f not in ("rank", "status", "sponsors", "page")] + ["type"])
    c.write_json(out / "summary.json", {"year": c.YEAR, "types": sorted(wanted),
                                        "top": bills[:args.top]})
    c.print_table(bills, ["rank", "iromany", "time", "speeches", "speakers", "sitting_days",
                          "status", "title"], args.top,
                  f"Most debated {'/'.join(sorted(wanted))} in {c.YEAR} (speaking time, chair excluded)")
    print(f"\n-> {out}/bills.csv   ({c.http_summary()})")


if __name__ == "__main__":
    main()
