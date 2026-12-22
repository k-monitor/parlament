# Parlamonitor Wrapped 2026 — data scripts

One-off scripts that pull the figures for the 2026 year recap from the
**production site's public API** (`https://parlamonitor.k-monitor.hu/api/v1`).
They only make read-only GET requests, use only the Python standard library
(3.10+; item 4 also uses the system's Hunspell library if it is there), and
share no code with the webapp.

```sh
cd wrapped-2026
python3 run_all.py              # everything -> out/, all printed tables also in out/report.txt
python3 run_all.py 05 10        # only some, by number
python3 05_interjections.py     # or run one directly (each has --help)
python3 to_xlsx.py              # fill the recap workbook -> out/parlamonitor wrapped 2026.xlsx
```

`to_xlsx.py` refills the hand-made recap workbook `parlamonitor wrapped 2026.xlsx` (next to the
scripts, never modified) from `out/report.txt` and the `10_countries` CSVs. The result keeps the
template's sheet names, table positions, styles, dropdowns and chart. The words picked by hand in bold
stay bold wherever they land. Columns the scripts have gained since then (04 `as_listed`, 09 `top_words`)
are added on the right. It is the one script that needs a package outside the standard library:
`openpyxl` (`pip install openpyxl`, in a virtualenv if the system Python refuses).

## What each script answers

| # | Recap item | Script | How | Main output |
| --- | --- | --- | --- | --- |
| 1 | Legtöbbet tapsolt / nevetett képviselő | `01_applause.py` | site search breakdown for *taps*, *derültség* (+ *moraj*), with chairing turns taken out | `applause.csv` |
| 2 | Top 10 szó / kifejezés | `02_year_words.py` | every sitting day's word cloud summed, then each candidate's 2026 frequency compared with May 2022 – Dec 2025 | `year_words.csv` (sorted by score) |
| 3 | Ki mondta legtöbbször? (karácsony, virgács, cica, pezsgő, bejgli…) | `03_holiday_words.py [own words…]` | site search; "Karácsony Gergely / főpolgármester" subtracted | `holiday_words.csv`, `holiday_speakers.csv` |
| 4 | Fura szavak (először elhangzott) | `04_new_words.py` | every day's "first said" list, each candidate checked against all earlier transcripts; `--context WORD…` shows who said it and in what sentence | `shortlist.csv`, `rejected.csv`, `new_words.csv` |
| 5 | Bekiabálások | `05_interjections.py` | every interjection of the year, day by day | `hecklers.csv`, `targets.csv`, `pairs.csv`, `phrases.csv` |
| 6 | Települések (Budapest + top 10, említés dátumaival) | `06_settlements.py` | settlement module; yearly counts, then every mention's date | `top.csv`, `by_day.csv`, `by_month.csv` |
| 7 | Legtöbbet tárgyalt törvényjavaslat | `07_bills.py` | speech time per iromány across all its debate stages | `bills.csv`, `all_items.csv` |
| 8 | Leggyakoribb csillagjegy (idén megválasztottak) | `08_zodiac.py` | cycle-43 MPs' profiles | `zodiac.csv`, `by_faction.csv` |
| 9 | Leghosszabb ülésnap | `09_longest_day.py` | first speech start to last speech end, plus clock times and the day's top 3 word-cloud words | `days.csv` |
| 10 | Leggyakrabban említett országok | `10_countries.py` | site search per country name (inflected forms), weekly series, top speakers | `countries.csv`, `weekly.csv`, `top_speakers.csv` |
| 11 | Képviselők: legtöbbet beszéltek | `11_speakers.py` | summed speech length, chairing turns excluded | `speakers.csv`, `factions.csv` |

Each script's docstring explains its method and limits in more detail.

## Scope

"2026" is the **calendar year, by date**: the last sittings of cycle 42
(January–March) and cycle 43 from May. Nothing is scoped by cycle alone, except
the zodiac item, which by definition is about the MPs elected in 2026.

The outputs in `out/` were last produced on 22 December 2026, from the data
the site published that day (every sitting through 16 December; the
26 November sitting still has no video timing, so its speech lengths are
estimates). **Re-run
after any later sitting or data update**, with a fresh cache:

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

With an empty cache, a full run makes roughly 1,500 requests, plus about 7,000
quick search-trend calls for the new-words check in `04_new_words.py` (about 25
minutes at the default pace; `--no-verify` skips it). Later runs within the TTL
are served from the cache.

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
- **Words (items 2, 4 and 9)**: since 22 December the site reduces every word
  to its base form with a Hungarian dictionary, in both cycles, so the clouds
  and first-said lists no longer hold inflected forms or lemmatizer slips. Only
  cycle 43 has multi-word entities (names); the 7 cycle-42 days are marked
  `lemmatized=no` in the new-words output. The site's dictionary step makes two
  kinds of mistake: a word the dictionary only knows as a verb disappears
  (*telefontok*, read as "tele-fon-tok"), and an adjective ending in *-ú/-ű*
  is cut back to its noun (*kontrollingagyú* → *kontrollingagy*).
- **The site's "first said" list is not reliable on its own.** Until
  22 December about half of its words had been said before (2,210 of 4,699
  candidates); since then 151 of 2,397. It compares
  lemmas, while most earlier transcripts are stored as inflected forms, so a
  word said thousands of times can still "debut". *Megkocogtatás* is an
  example: the stage direction "a csengő megkocogtatásával" has been in the
  transcripts since 1992. The list also has inflected forms the lemmatizer
  left alone (*háborúikkal*) and lemmatizer slips that nobody said
  (*államvasuot*). `04_new_words.py` therefore restores each word's base form
  with a Hungarian dictionary, then searches every candidate in all
  transcripts before its debut day, and on the day itself. `rejected.csv` says
  which test each rejected word failed. The check is a prefix match, so a word
  that was said earlier only inside a longer word is rejected too. Look over
  the rows with a low `said_before` count. With the dictionary, the cycle-42
  days' words take part as well (nouns and adjectives only).
- **The dictionary** for `04_new_words.py`: `libhunspell` (Arch: `hunspell`,
  Debian: `libhunspell-1.7-0`) and the Hungarian `hu_HU.aff`/`hu_HU.dic` from
  LibreOffice. That is the `hunspell-hu` package, or the two files from
  `github.com/LibreOffice/dictionaries/tree/master/hu_HU` put in `.dict/`
  (gitignored; this copy has them). `WRAPPED_HUNSPELL_DICT` points elsewhere.
  Without the dictionary the script still runs: it warns, leaves the inflected
  forms in, and leaves out the cycle-42 days.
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
