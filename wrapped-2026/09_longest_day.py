#!/usr/bin/env python3
"""09 - A leghosszabb ülésnap idén.

For each sitting day of the year (/proceedings/sessions/{id}): how long the
sitting lasted, from the first speech's start to the last speech's end (speech
times are seconds from the start of the day's recording). The clock times come
from the House's video playlist link (start of recording + the sitting's
offsets), which agrees with the speech span to within seconds.

Two sittings can share a date (e.g. an extraordinary sitting in the evening);
they are separate rows, as on the site. Such a pair can carry the same playlist
link, so clock times that disagree with the speech span are left blank.

top_words: the day's three biggest word-cloud words, in the order the day page
ranks them (/proceedings/sessions/{id}/wordcloud with the page's default of 80
words, so the ranking is the same; TF-IDF against the rest of the cycle, chairing
turns excluded). Since 22 December the site reduces cloud words to their base
form on every cycle; the cycle-42 days (Feb-Mar) have no multi-word names.

Output: out/09_longest_day/days.csv (longest first) + summary.json
"""
import argparse
import urllib.parse
from datetime import datetime, timedelta

import common as c

CLOUD_WORDS = 80  # the day page's word cloud size (the API default)


def hms(s: str) -> timedelta:
    s = s.split(".")[0].rjust(6, "0")
    return timedelta(hours=int(s[:2]), minutes=int(s[2:4]), seconds=int(s[4:6]))


def clock(session: dict):
    """(start, end) wall-clock times of the sitting from the playlist link, or
    (None, None)."""
    link = session.get("video_playseq") or ""
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(link).query)
    try:
        base = datetime.strptime(q["date1"][0] + q["time1"][0], "%Y%m%d%H%M%S")
        return base + hms(q["offset1"][0]), base + hms(q["offset2"][0])
    except (KeyError, ValueError, IndexError):
        return None, None


def main() -> None:
    ap = argparse.ArgumentParser(description="Longest sitting days of the year")
    ap.add_argument("--top", type=int, default=15)
    args = ap.parse_args()

    days = c.sitting_days()
    clouds = c.get_many([(f"/proceedings/sessions/{d['id']}/wordcloud", {"limit": CLOUD_WORDS})
                         for d in days], label="word clouds")
    top_words = {d["id"]: ", ".join(w["text"] for w in ((cl or {}).get("words") or [])[:3])
                 for d, cl in zip(days, clouds)}
    rows = []
    for d in c.session_details(days):
        s = d["session"]
        sps = list(c.iter_speeches(d))
        starts = [x["time_start"] for x in sps if x.get("time_start") is not None]
        ends = [x["time_end"] for x in sps if x.get("time_end") is not None]
        span = (max(ends) - min(starts)) if starts and ends else None
        t0, t1 = clock(s)
        # Two sittings on one date can carry the same playlist link (seen on
        # 2026-09-28): a clock that disagrees with the speeches is not this day's.
        if t0 and span is not None and abs((t1 - t0).total_seconds() - span) > 600:
            t0 = t1 = None
        own = [x for x in sps if not x["procedural"]]
        rows.append({
            "date": s["date"], "sitting": s["sitting"], "cycle": s["period"],
            "length": c.hours(span) if span is not None else None,
            "hours": round(span / 3600, 2) if span is not None else None,
            "start": t0.strftime("%H:%M") if t0 else None,
            "end": t1.strftime("%H:%M") if t1 else None,
            "clock_hours": round((t1 - t0).total_seconds() / 3600, 2) if t0 and t1 else None,
            "speeches": len(own),
            "speakers": len({(x.get("speaker") or {}).get("person_id") for x in own} - {None}),
            "speaking_time": c.hours(sum(x.get("duration") or 0 for x in own)),
            "agenda_items": len(d.get("agenda") or []),
            "top_words": top_words.get(s["id"], ""),
            "processing": s.get("processing"),
            "page": f"{c.SITE}/sessions/{s['id']}", "seconds": span or 0,
        })
    rows.sort(key=lambda r: -r["seconds"])
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    total = sum(r["seconds"] for r in rows)

    out = c.out_dir("09_longest_day")
    fields = ["rank", "date", "sitting", "cycle", "length", "hours", "start", "end",
              "clock_hours", "speeches", "speakers", "speaking_time", "agenda_items",
              "top_words", "processing", "page"]
    c.write_csv(out / "days.csv", rows, fields)
    c.write_json(out / "summary.json", {
        "year": c.YEAR, "sitting_days": len(rows), "total_hours": round(total / 3600, 1),
        "average_hours": round(total / 3600 / len(rows), 2) if rows else None,
        "longest": rows[0] if rows else None, "shortest": rows[-1] if rows else None,
    })
    c.print_table(rows, ["rank", "date", "length", "start", "end", "speeches", "speakers",
                         "agenda_items", "top_words"], args.top,
                  f"{len(rows)} sitting days in {c.YEAR}, {total / 3600:.0f} hours in all")
    print(f"\n-> {out}/days.csv   ({c.http_summary()})")


if __name__ == "__main__":
    main()
