#!/usr/bin/env python3
"""08 - A leggyakoribb csillagjegy az idén megválasztott képviselők közt.

"Elected this year" = the MPs of the cycle that began in the year (2026: cycle
43). By default everyone who held a cycle-43 mandate is counted, including
members who replaced someone who left; --active-only keeps only those still
sitting.

The signs are the site's own (REP-16): derived from the Wikidata birth date
(day precision) and served on each MP's profile (/representatives/{id}) as
zodiac_sign / chinese_zodiac_sign. MPs with no Wikidata birth date have no sign;
they are counted as "unknown", not guessed. Check the coverage before using
the result: on the live site in Dec 2026 only 78 of the 203 cycle-43 MPs had a
birth date (most new TISZA members have none on Wikidata).

Output: out/08_zodiac/zodiac.csv (sign counts), by_faction.csv, mps.csv
"""
import argparse
from collections import Counter, defaultdict

import common as c

HU = {"aries": "Kos", "taurus": "Bika", "gemini": "Ikrek", "cancer": "Rák", "leo": "Oroszlán",
      "virgo": "Szűz", "libra": "Mérleg", "scorpio": "Skorpió", "sagittarius": "Nyilas",
      "capricorn": "Bak", "aquarius": "Vízöntő", "pisces": "Halak"}
HU_CN = {"rat": "Patkány", "ox": "Bivaly", "tiger": "Tigris", "rabbit": "Nyúl",
         "dragon": "Sárkány", "snake": "Kígyó", "horse": "Ló", "goat": "Kecske",
         "monkey": "Majom", "rooster": "Kakas", "dog": "Kutya", "pig": "Disznó"}


def main() -> None:
    ap = argparse.ArgumentParser(description="Zodiac signs of the year's newly elected MPs")
    ap.add_argument("--active-only", action="store_true",
                    help="only MPs whose mandate has not ended")
    args = ap.parse_args()

    meta = c.get("/meta")
    started = [p["number"] for p in meta["periods"]
               if (p.get("date_start") or "").startswith(str(c.YEAR))]
    if not started:
        raise SystemExit(f"no cycle started in {c.YEAR}")
    period = max(started)

    mps, offset = [], 0
    while True:
        d = c.get("/representatives", {"period": period, "role": "mp", "limit": 300,
                                       "offset": offset,
                                       "mandate": "active" if args.active_only else "all"})
        mps.extend(d["representatives"])
        offset += d["limit"]
        if offset >= d["total"]:
            break
    profiles = c.get_many([(f"/representatives/{m['person_id']}", {"period": period})
                           for m in mps], label="profiles")

    rows = []
    for m, p in zip(mps, profiles):
        p = p or {}
        rows.append({"name": m["label"], "faction": (m.get("faction") or {}).get("label"),
                     "zodiac": HU.get(p.get("zodiac_sign"), "ismeretlen"),
                     "chinese_zodiac": HU_CN.get(p.get("chinese_zodiac_sign"), "ismeretlen"),
                     "person_id": m["person_id"]})
    signs = Counter(r["zodiac"] for r in rows)
    known = sum(n for s, n in signs.items() if s != "ismeretlen")
    sign_rows = [{"sign": s, "mps": n,
                  "share_of_known": f"{n / known:.1%}" if s != "ismeretlen" and known else None}
                 for s, n in signs.most_common()]
    cn = Counter(r["chinese_zodiac"] for r in rows)
    by_fac = defaultdict(Counter)
    for r in rows:
        by_fac[r["faction"] or "-"][r["zodiac"]] += 1
    fac_rows = [{"faction": f, "mps": sum(cnt.values()),
                 "most_common": ", ".join(f"{s} ({n})" for s, n in cnt.most_common(3)
                                          if s != "ismeretlen"),
                 "unknown": cnt.get("ismeretlen", 0)}
                for f, cnt in sorted(by_fac.items(), key=lambda kv: -sum(kv[1].values()))]

    out = c.out_dir("08_zodiac")
    c.write_csv(out / "zodiac.csv", sign_rows)
    c.write_csv(out / "chinese_zodiac.csv",
                [{"sign": s, "mps": n} for s, n in cn.most_common()])
    c.write_csv(out / "by_faction.csv", fac_rows)
    c.write_csv(out / "mps.csv", sorted(rows, key=lambda r: (r["zodiac"], r["name"])))
    c.write_json(out / "summary.json", {"year": c.YEAR, "cycle": period,
                                        "active_only": args.active_only, "mps": len(rows),
                                        "with_sign": known, "signs": sign_rows,
                                        "chinese": dict(cn.most_common())})
    c.print_table(sign_rows, ["sign", "mps", "share_of_known"], 13,
                  f"Cycle {period} MPs ({len(rows)}, {known} with a known birth date)")
    c.print_table(fac_rows, ["faction", "mps", "most_common", "unknown"], 12, "By faction")
    print(f"\n-> {out}/zodiac.csv   ({c.http_summary()})")


if __name__ == "__main__":
    main()
