# Parlamonitor Wrapped 2026 — data scripts

One-off scripts that pull the figures for the 2026 year recap from the
**production site's public API** (`https://parlamonitor.k-monitor.hu/api/v1`).
They only make read-only GET requests, use only the Python standard library
(3.10+), and share no code with the webapp.

```sh
cd wrapped-2026
python3 run_all.py              # everything -> out/, all printed tables also in out/report.txt
python3 run_all.py 05 10        # only some, by number
python3 05_interjections.py     # or run one directly (each has --help)
```

## What each script answers

| # | Recap item | Script | How | Main output |
| --- | --- | --- | --- | --- |
| 1 | Legtöbbet tapsolt / nevetett képviselő | `01_applause.py` | site search breakdown for *taps*, *derültség* (+ *moraj*), with chairing turns taken out | `applause.csv` |
| 2 | Top 10 szó / kifejezés | `02_year_words.py` | every sitting day's word cloud summed, then each candidate's 2026 frequency compared with May 2022 – Dec 2025 | `year_words.csv` (sorted by score) |
| 3 | Ki mondta legtöbbször? (karácsony, virgács, cica, pezsgő, bejgli…) | `03_holiday_words.py [own words…]` | site search; "Karácsony Gergely / főpolgármester" subtracted | `holiday_words.csv`, `holiday_speakers.csv` |
| 4 | Fura szavak (először elhangzott) | `04_new_words.py` | every day's "first said" list; `--context WORD…` shows who said it and in what sentence | `shortlist.csv`, `new_words.csv` |
| 5 | Bekiabálások | `05_interjections.py` | every interjection of the year, day by day | `hecklers.csv`, `targets.csv`, `pairs.csv`, `phrases.csv` |
| 6 | Települések (Budapest + top 10, említés dátumaival) | `06_settlements.py` | settlement module; yearly counts, then every mention's date | `top.csv`, `by_day.csv`, `by_month.csv` |
| 7 | Legtöbbet tárgyalt törvényjavaslat | `07_bills.py` | speech time per iromány across all its debate stages | `bills.csv`, `all_items.csv` |
| 8 | Leggyakoribb csillagjegy (idén megválasztottak) | `08_zodiac.py` | cycle-43 MPs' profiles | `zodiac.csv`, `by_faction.csv` |
| 9 | Leghosszabb ülésnap | `09_longest_day.py` | first speech start to last speech end, plus clock times | `days.csv` |
| 10 | Leggyakrabban említett országok | `10_countries.py` | site search per country name (inflected forms), weekly series, top speakers | `countries.csv`, `weekly.csv`, `top_speakers.csv` |
| 11 | Képviselők: legtöbbet beszéltek | `11_speakers.py` | summed speech length, chairing turns excluded | `speakers.csv`, `factions.csv` |

Each script's docstring explains its method and limits in more detail.

## Scope

"2026" is the **calendar year, by date**: the last sittings of cycle 42
(January–March) and cycle 43 from May. Nothing is scoped by cycle alone, except
the zodiac item, which by definition is about the MPs elected in 2026.

The site still lists sittings on 14–16 December 2026 as scheduled. **Re-run
after the last sitting of the year**, with a fresh cache:

```sh
WRAPPED_CACHE_TTL=0 python3 run_all.py
```

## Settings (environment variables)

| Variable | Default | |
| --- | --- | --- |
| `WRAPPED_API` | `https://parlamonitor.k-monitor.hu/api/v1` | API root |
| `WRAPPED_YEAR` | `2026` | the year |
| `WRAPPED_OUT` | `./out` | output folder |
| `WRAPPED_CACHE_TTL` | `86400` | seconds a cached response is reused (`0` = always refetch); the cache is in `./.cache` |
| `WRAPPED_DELAY` | `0.25` | pause after each request, in seconds |
| `WRAPPED_WORKERS` | `3` | parallel requests |

With an empty cache, a full run makes roughly 1,500 requests (estimated from the
per-script counts). Later runs within the TTL are served from the cache.

## Things to know before using the numbers

- **Chairing turns are excluded** from every per-person and per-faction count.
  The site search counts every sentence of a person's speeches, including the
  hours a deputy speaker spends in the chair. Without this, two presiding
  officers ranked 3rd and 9th for applause (204 and 121 sentences, of which 8
  and 2 came from their own speeches). The roughly 7% of applause and laughter
  markers that sit inside chairing turns are attributed to nobody.
- **The unit of the search-based items (1, 3, 10) is a sentence**: a sentence
  naming Ukraine twice counts once.
- **Countries**: a mention is the country's name in any inflected form,
  including its "-i" adjective (ukrajnai, kínai, amerikai). It does not include
  the separate nationality words (ukrán, orosz, német). Stems that collide with
  common words (Irán/irány, Kína/kínál, Gáza/gázár, Katar/KATA, Kuba/Kubatov,
  India/indítvány) are counted by their exact forms instead. The full query of
  each country is in `countries.csv`.
- **Karácsony**: sentences naming Karácsony Gergely are subtracted. A bare
  "Karácsony" that still means the mayor cannot be told apart and stays in.
- **Words (items 2 and 4)**: on the live site only cycle 43 is lemmatized. The
  7 cycle-42 days of 2026 have raw inflected forms in their word clouds and
  first-said lists. They are marked `lemmatized=no` in the new-words output and
  kept out of its shortlist.
- **Zodiac**: signs come only from Wikidata birth dates, and in December 2026
  only **78 of the 203** cycle-43 MPs had one (114 of TISZA's 141 had none).
  The winning sign is not meaningful at that coverage.
- **Timings** on the newest sitting days can still be estimates
  (`estimated_share` columns). The site refines them later.
- **Interjections** count only those the site resolved to one heckler and one
  speaker, and not those shouted while the chair held the floor, as on the
  Közbeszólások page.
- **Search statistics**: the scripts use the search *trend* and *breakdown*
  endpoints and browse lists without keywords, none of which the site records in
  its search analytics. The only exception is `04_new_words.py --context`, which
  calls `/search` and is counted like any visitor's search.
