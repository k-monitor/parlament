#!/usr/bin/env python3
"""10 - Leggyakrabban említett országok (geopolitikailag érdekes).

How many sentences of the year name each country, counted with the public site
search (/proceedings/search/trend, which also gives the weekly series), plus
who mentioned the top countries most (/proceedings/search/breakdown).

What counts as a mention: the country's name in any inflected form, including
its "-i" adjective made from the name (ukrajnai, kínai, amerikai), but not the
separate nationality words (ukrán, orosz, német), which in Hungarian are also
languages and people. Each name is checked against the corpus for prefix
collisions; where a stem is also an everyday word the exact forms are listed
instead:
  Irán   - not "irány", "iránt" (so the accusative "Iránt" is not counted)
  Kína   - not "kínál", "kínálat"
  Gáza   - not "gázár", "gázát"
  Katar  - not "KATA" ("katára", "kataról")
  Kuba   - not "Kubatov"
  India  - not "indít", "indítvány"
"Amerika" counts for the United States minus "Latin-/Dél-/Észak-Amerika".
A sentence naming one country in two different forms ("Kína ... kínai")
counts twice; the subtractions keep the one known overlap ("Amerikai Egyesült
Államok") single.

The speaker and faction columns leave out what was said from the chair
(announcements, reports read out); the sentence totals do not.

A second table counts a few places that are not countries but carry the same
weight in the debates (Brüsszel, EU, NATO, the regions across the border).

Output: out/10_countries/countries.csv, places.csv, weekly.csv, top_speakers.csv
"""
import argparse
from collections import defaultdict

import common as c


def exact(*forms):
    return [f'"{f}"' for f in forms]


# name -> (queries summed, queries subtracted). Query syntax is the site's:
# bare = prefix, "quoted" = exact word, hyphenated = phrase with a prefix end.
COUNTRIES = {
    "Ukrajna": (["Ukrajn"], []),
    "Oroszország": (["Oroszorsz"], []),
    "Egyesült Államok": (["Egyesült-Államok", "USA", "Amerika"],
                         ["Amerikai Egyesült-Államok", "Latin-Amerika", "Dél-Amerika",
                          "Észak-Amerika"]),
    "Kína": (exact("Kína", "Kínát", "Kínának", "Kínában", "Kínából", "Kínába", "Kínával",
                   "Kínáról", "Kínára", "Kínától", "Kínáig", "Kínáé") + ["kínai"], []),
    "Németország": (["Németorsz"], []),
    "Franciaország": (["Franciaorsz"], []),
    "Lengyelország": (["Lengyelorsz"], []),
    "Olaszország": (["Olaszorsz"], []),
    "Spanyolország": (["Spanyolorsz"], []),
    "Csehország": (["Csehorsz"], []),
    "Szlovákia": (["Szlováki"], []),
    "Románia": (["Románi"], []),
    "Szerbia": (["Szerbi"], []),
    "Horvátország": (["Horvátorsz"], []),
    "Ausztria": (["Ausztri"], []),
    "Szlovénia": (["Szlovéni"], []),
    "Egyesült Királyság": (["Egyesült-Királyság", "Nagy-Britanni", "Anglia"], []),
    "Hollandia": (["Hollandi"], []),
    "Belgium": (["Belgium"], []),
    "Svédország": (["Svédorsz"], []),
    "Finnország": (["Finnorsz"], []),
    "Norvégia": (["Norvégi"], []),
    "Dánia": (["Dánia"], []),
    "Grönland": (["Grönland"], []),
    "Svájc": (["Svájc"], []),
    "Írország": (["Írorsz"], []),
    "Portugália": (["Portugáli"], []),
    "Görögország": (["Görögorsz"], []),
    "Bulgária": (["Bulgári"], []),
    "Moldova": (["Moldov"], []),
    "Grúzia": (["Grúzi"], []),
    "Örményország": (["Örményorsz"], []),
    "Azerbajdzsán": (["Azerbajdzs"], []),
    "Fehéroroszország": (["Fehéroroszorsz", "Belarusz"], []),
    "Törökország": (["Törökorsz"], []),
    "Izrael": (["Izrael"], []),
    "Palesztina": (["Palesztin"], []),
    "Gáza": (exact("Gáza", "Gázában", "Gázából", "Gázába", "Gázáért") + ["gázai"], []),
    "Irán": (exact("Irán", "Iránnak", "Iránban", "Iránból", "Iránba", "Iránnal", "Iránról",
                   "Iránra", "Irántól") + ["iráni"], []),
    "Irak": (["Irak"], []),
    "Szíria": (["Szíri"], []),
    "Libanon": (["Libanon"], []),
    "Jemen": (["Jemen"], []),
    "Szaúd-Arábia": (["Szaúd"], []),
    "Katar": (exact("Katar", "Katart", "Katarban", "Katarnak", "Katarral") + ["katari"], []),
    "Egyiptom": (["Egyiptom"], []),
    "Afganisztán": (["Afganiszt"], []),
    "Pakisztán": (["Pakiszt"], []),
    "India": (exact("India", "Indiát", "Indiának", "Indiában", "Indiából", "Indiába",
                    "Indiával", "Indiáról") + ["indiai"], []),
    "Japán": (["Japán"], []),
    "Korea (Dél-/Észak-)": (["Korea"], []),
    "Tajvan": (["Tajvan"], []),
    "Vietnam": (["Vietnam"], []),
    "Kazahsztán": (["Kazahszt"], []),
    "Kanada": (["Kanad"], []),
    "Mexikó": (["Mexik"], []),
    "Brazília": (["Brazíli"], []),
    "Argentína": (["Argentín"], []),
    "Venezuela": (["Venezuel"], []),
    "Kuba": (exact("Kuba", "Kubát", "Kubában", "Kubának") + ["kubai"], []),
    "Dél-Afrika": (["Dél-Afrik"], []),
    "Ausztrália": (["Ausztráli"], []),
    "Vatikán": (["Vatikán"], []),
}
PLACES = {
    "Brüsszel": (["Brüsszel"], []),
    "Európai Unió": (["Európai-Unió", '"EU"', "uniós"], []),
    "NATO": (["NATO"], []),
    "Kárpátalja": (["Kárpátalj"], []),
    "Erdély": (["Erdély"], []),
    "Felvidék": (["Felvidék"], []),
    "Vajdaság": (["Vajdaság"], []),
    "Magyarország": (["Magyarorsz"], []),
}


def count(spec: dict) -> tuple[list[dict], dict]:
    rows, weekly = [], defaultdict(dict)
    for name, (qs, minus) in spec.items():
        total = 0
        for sign, group in ((1, qs), (-1, minus)):
            for q in group:
                n, buckets = c.search_trend(q)
                total += sign * n
                for b in buckets:
                    weekly[b["period"]][name] = weekly[b["period"]].get(name, 0) + sign * b["hits"]
        rows.append({"name": name, "sentences": total,
                     "queries": " + ".join(qs) + "".join(f" - {m}" for m in minus),
                     "search": c.search_link(qs[0])})
        c.log(f"  {name}: {total}")
    rows.sort(key=lambda r: -r["sentences"])
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    return rows, weekly


def main() -> None:
    ap = argparse.ArgumentParser(description="Most mentioned countries")
    ap.add_argument("--speakers-for", type=int, default=10,
                    help="list the top speakers for this many top countries")
    args = ap.parse_args()

    countries, weekly = count(COUNTRIES)
    places, _ = count(PLACES)

    speaker_rows = []
    for r in countries[:args.speakers_for]:
        qs, minus = COUNTRIES[r["name"]]
        ranked, exact_ = c.breakdown_tally(qs, minus, "speakers")
        facs, _ = c.breakdown_tally(qs, minus, "factions")
        ranked, facs = c.drop_chair_turns(ranked, facs, qs, minus, complete=exact_)
        r["top_speaker"] = f"{ranked[0][0]} ({ranked[0][2]})" if ranked else None
        r["top_faction"] = f"{facs[0][0]} ({facs[0][2]})" if facs else None
        for i, (name, pid, n) in enumerate(ranked[:15], 1):
            speaker_rows.append({"country": r["name"], "rank": i, "name": name, "sentences": n,
                                 "person_id": pid, "exact": exact_})

    names = [r["name"] for r in countries[:15]]
    week_rows = [{"week": w, **{n: weekly[w].get(n, 0) for n in names}} for w in sorted(weekly)]

    out = c.out_dir("10_countries")
    c.write_csv(out / "countries.csv", countries,
                ["rank", "name", "sentences", "top_speaker", "top_faction", "queries", "search"])
    c.write_csv(out / "places.csv", places, ["rank", "name", "sentences", "queries", "search"])
    c.write_csv(out / "weekly.csv", week_rows, ["week", *names])
    c.write_csv(out / "top_speakers.csv", speaker_rows)
    c.write_json(out / "summary.json", {"year": c.YEAR, "countries": countries[:20],
                                        "places": places})
    c.print_table(countries, ["rank", "name", "sentences", "top_speaker", "top_faction"], 25,
                  f"Countries named in {c.YEAR} (sentences)")
    c.print_table(places, ["name", "sentences"], 10, "Not countries, for comparison")
    print(f"\n-> {out}/countries.csv   ({c.http_summary()})")


if __name__ == "__main__":
    main()
