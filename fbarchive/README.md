# fbarchive — Facebook archive of the representatives' pages

Archives, automatically and on a schedule, every post of a list of Facebook pages
— each linked to a member of parliament (name + id) — with as much metadata as
Facebook gives its own web app, every later edit, engagement over time, the
images, and **the page's own comments**: that is where politicians put "the link is
in the first comment" and follow-up context. By default nobody else's comments are
kept.

It is a standalone tool next to the [scraper](../scraper/); it shares nothing with
it at runtime. The CSV's `id` is meant to be the parlament.hu `kepviseloId`
(`personID` in the Parlamonitor registry), so the archive joins to Parlamonitor
without name matching.

## How it works

There is no API for reading public page timelines (the Graph API's "Page Public
Content Access" needs an app review that a project like this does not get), so
`fbarchive` drives a **real headless Chromium** (Playwright) logged in with a
Facebook account's cookies, scrolls each page like a person would, and **listens**
to what facebook.com's own JavaScript receives: the JSON embedded in the HTML and
every `/api/graphql/` response. By default it never replays or forges requests, so it
does not break every time Facebook rotates its query ids. (Two opt-in options do send
the site's own queries from inside the page, for speed; see
[Faster, opt-in: queries from inside the page](#faster-opt-in-queries-from-inside-the-page).)

Parsing (`fbarchive/extract.py`) does not hard-code Facebook's deeply nested,
constantly changing paths. It reads the payloads the way Relay does, by node
identity — every fragment of a story (id `UzpfS…`), comment (`Y29tbWVudDo…`) or
profile is gathered wherever it appears, and fields are looked up by key within
that node only (never leaking into a shared post or a comment). The raw JSON of
every post is stored too, so anything the parser does not understand yet is not
lost: improve the parser, run `fbarchive reparse`.

Per page and run:

1. open the page, scroll, store each post: **new** posts, **new versions** of
   edited posts, a **stats snapshot** (reactions by type, comments, shares, views);
2. stop when caught up — 4 already-archived posts in a row (an old pinned post on
   top does not fool it) — or at `--max-posts`, `--since`, or the end of the timeline;
3. open each new post's own page to read the page's comments under it once it is
   a day old (authors often add the link/context later), and early too unless
   there is nothing to wait for: the post has no comments yet, or the timeline
   already showed the page's own comment. Posts older than `--comments-max-age`
   (7 days) are not opened;
4. download the images while their signed CDN links still work.

Facebook lazy-loads parts of a post (a link preview's target URL, for one) only
once the post scrolls into view, so the archiver scrolls in less-than-a-screen
steps and re-reads a post when such late parts arrive.

Facebook keeps some responses streaming open indefinitely (a live video's
comment feed, say). Their bodies are never waited for: only finished responses
are read, and one still open after 3 s is skipped. As a last line of defence,
whatever else might hang, each page has a deadline (`--page-timeout`). Past it,
the browser is killed and restarted, the page is recorded as failed
("timed out"), and the run continues.

Pages are crawled least-recently-crawled first with random pauses. If Facebook
redirects to a login/checkpoint page or says "temporarily blocked", the run stops
immediately (the daemon then waits hours, not seconds) — retrying is how accounts
get locked.

## Cookies are required

Facebook redirects logged-out visitors from server IPs straight to `/login`
(verified while building this), so the archiver needs the cookies of a logged-in
account.

* **Use a dedicated account**, not anyone's personal one. Automated browsing is
  against Facebook's terms; the account may get checkpoints or be restricted.
  Log in with it in a normal browser first, from the same country, and let it
  "age" a little (a profile photo, a few days of normal use) before automating.
* Export the cookies for `facebook.com` with a browser extension — e.g.
  *Cookie-Editor* (Export → JSON) or *Get cookies.txt LOCALLY* (Netscape
  format) — or copy the `Cookie:` request header from DevTools. All three formats
  (and Playwright `storage_state` JSON) are accepted. `c_user` and `xs` are the
  essential ones; keep `datr`, `sb`, `fr` too.
* **Do not log out** in that browser afterwards — logging out invalidates the
  session. Closing the window is fine.
* Test: `python -m fbarchive check-login --cookies cookies.txt`
* The cookies are imported once into a persistent browser profile
  (`<data>/browser-profile/`) that keeps the session fresh afterwards; they are
  re-imported only when the export file changes. Treat both the export and that
  directory as passwords (they are git-ignored here).

When the session dies (`status: login_required` in the logs), log in again in a
normal browser, clear any checkpoint, export fresh cookies over the old file.
Facebook does not always redirect a dead session to `/login`. It may simply show
pages logged out: a dozen posts, then a "see more on Facebook" login dialog. So
every page and post visit also checks that the `c_user` cookie is still there and
that no login form is on the page; otherwise the run stops as `login_required`.
Without this check, every timeline would silently end after 12 posts.

## The CSV

One row per representative (or per page), comma / semicolon / tab separated, with
Hungarian or English headers:

```csv
név;id;facebook;frakció
Példa Képviselő;v123;https://www.facebook.com/peldakepviselo;Független
Másik Képviselő;v456;https://www.facebook.com/masik https://www.facebook.com/profile.php?id=1000640…;
```

* name: `name`, `név`, `képviselő`; id: `id`, `rep_id`, `person_id`, `kepviselo_id`,
  `personID`; URL: `url`, `facebook`, `fb`, `page`, `link`, `oldal`
* several pages per person: several rows, or several URLs in the cell
* rows without a URL are skipped; other columns are kept in `representatives.extra_json`
* a page removed from the CSV is marked inactive; its archive is kept

See [`pages.example.csv`](pages.example.csv).

### The 2026–2030 MP list

[`hungarian_mps_2026-2030_facebook.csv`](hungarian_mps_2026-2030_facebook.csv) is the
real list: all 203 people who have held a seat in this term (including the 4 who
resigned and their replacements), 168 of them with a known page. Its columns:
`name`, `id`, `group` (party), `mandate`, `status`, `facebook_url`, `source`, `note`.

* `id` is the parlament.hu `kepviseloId`. It was filled in by matching names
  against Parlamonitor's cycle-43 MPs. 12 names differed only by a middle name or
  spelling (`Juhász Roland` = `Juhász Roland Csongor`, `Csézi` = `Csézy`), and
  each of those was confirmed by its constituency. **Kardosné Gyurkó Katalin has no
  id yet**: she took her seat on 2026-10-19, after the Parlamonitor snapshot used.
  Without an id, a row falls back to its name as the id. Add her id once
  Parlamonitor has it (the archive then relinks her page to the new id).
* `group` / `mandate` / `status` are just extra columns to the archiver
  (`representatives.extra_json`). The web UI reads them as party, mandate and
  status. A `status` that says *resigned* marks the MP as no longer sitting, but
  **their page is still crawled**: delete the URL from the row to stop that.
* `note` often names a second, personal page (`personal profile: facebook.com/…`).
  Those pages are **not** crawled; move one into `facebook_url` (space-separated)
  to add it.
* Most TISZA MPs' URLs are their constituency's campaign page
  (`tisza.<megye>.<nn>oevk`), from the *stopkriptovalidacio* dataset. Some notes
  flag a variant URL without `oevk` to check.

The first pass over 168 pages is long: with the defaults, up to 60 posts and 25
post-page visits per page, plus 10–30 s pauses between pages (the first full pass,
on 2026-11-26, took 13.5 h with `--max-permalinks 10` and the old 20–60 s pauses:
~65 s of scrolling, ~195 s of post-page visits and ~40 s of pause per page). For
the first few days, consider spreading it out, e.g.
`daemon --max-pages 40 --max-permalinks 10`, or use `--comments dialog`. Pages are
crawled least-recently-crawled first, so every run picks up where the last one stopped.

## Faster, opt-in: queries from inside the page

Reading a post's comments by opening its page takes ~20 s; a timeline scrolled down
to its old posts reloads every newer one on the way. Two options ask Facebook
directly instead, with the queries its own web app sends
([`fbarchive/relay.py`](fbarchive/relay.py)):

* `--comments dialog` reads a post's comments (and a fresh copy of the post) with
  `CometSinglePostDialogContentQuery`, which the site sends when a post is opened in
  its dialog. ~1 s per post instead of ~20 s; on real pages it returned every page-own
  comment the post-page visits had found. Posts it does not answer for (deleted, say)
  are still opened; if Facebook rejects the query itself (rotated doc_id, a newly
  required variable), the run falls back to opening every post's page.
* `--before DATE|auto` starts the timeline at a date and pages it with the timeline's
  own `ProfileCometTimelineFeedRefetchQuery` (`beforeTime` + cursor), 3 posts per
  ~1 s request, instead of scrolling. `auto` resumes below the oldest post a crawl of
  the page has reached, so a long backfill can be done in slices over several runs.
  Paged posts came back identical to scrolled ones (text, links, link previews,
  attachments: 12 of 12 compared). A page that never sends that query falls back to
  scrolling from the top.

How they send: by `fetch()` from inside the logged-in facebook.com tab (the browser's
own TLS, cookies and headers), with the session fields (`fb_dtsg`, `lsd`, `__dyn`,
`__rev`…) copied from the page's own last request, and the query's doc_id and Relay
"provided variables" taken from the page's own request or from the site's module
registry. Nothing about the session is forged, and doc_id rotations are followed
automatically. It is still a request the site's JavaScript did not make itself,
which is why both are opt-in. Python HTTP replay, as some scraping libraries do it,
would look less like a browser to Facebook: a Python TLS fingerprint under a
browser's user agent.

## Running

```bash
cd fbarchive
pip install -r requirements.txt
python -m playwright install --with-deps chromium

# one pass over every page
python -m fbarchive run --pages pages.csv --cookies cookies.txt

# the automatic mode: one pass a day at 04:00 Budapest time (± 30 min), forever —
# what docker-compose.yml runs; a missed or killed day is caught up when it starts
python -m fbarchive daemon --at 04:00 --comments dialog --pages pages.csv --cookies cookies.txt

# …or a pass every 6 h (± 30 min)
python -m fbarchive daemon --interval 6h --pages pages.csv --cookies cookies.txt

# first deep crawl (history), page by page, gently
python -m fbarchive run --only peldakepviselo --backfill --since 2026-01-01 \
    --max-posts 2000 --max-scrolls 400

# continue every page's history below the oldest archived post, by query (see below)
python -m fbarchive run --before auto --since 2026-01-01 --max-posts 300 --max-scrolls 120

# one pass now, comments with one query per post instead of opening each post's page
python -m fbarchive run --comments dialog

# re-open the last two weeks' posts: flags deleted posts, catches late edits
python -m fbarchive verify --days 14

python -m fbarchive status                       # per-page overview
python -m fbarchive export --format jsonl --out posts.jsonl
python -m fbarchive export --format csv --out posts.csv --since 2026-11-01
python -m fbarchive reparse                      # re-derive posts from stored raw JSON
python -m fbarchive prune-comments --dry-run       # what the comment policy no longer keeps
```

Or with Docker: put the cookie export at `./cookies.txt`, then
`docker compose up -d --build` (see `docker-compose.yml`). It crawls the pages in
`hungarian_mps_2026-2030_facebook.csv` (`FBARCHIVE_PAGES_CSV` points elsewhere) and
starts the web UI on <http://localhost:8090/>.

The container updates the archive **once a day at 04:00** Budapest time (± 30 min),
reading comments with `--comments dialog`; both are settings in `.env`
(`FBARCHIVE_AT`, `FBARCHIVE_COMMENTS`; an empty `FBARCHIVE_AT=` goes back to a pass
every `FBARCHIVE_INTERVAL`). When it starts and no complete run (every page, finished
ok) started in the last 20 hours — the first start, a reboot over 04:00, a run killed
halfway — it runs at once instead of waiting for the next morning. A post's comments
are read at most twice: by the first run after it appears (skipped while it has no
comments, or when the timeline already showed the page's own) and by the first run
once it is a day old; after a week (`--comments-max-age`) it is left alone. A daily
pass should take about three hours, estimated from the first dialog-mode pass
(2026-11-27: 4 h 43 min, most of it a backlog of 1,885 posts' comments that earlier
runs had capped).

Don't run the container and a local venv on the same `fbdata/`: the image installs
the current Playwright, whose newer Chromium upgrades the browser profile, and the
older Chromium of a venv may then refuse to open it. The data dir's lock already
stops two runs from overlapping.

Every flag has a default; the important ones:

| flag | default | |
| --- | --- | --- |
| `--max-posts` | 60 | posts per page per run (an incremental run stops far earlier) |
| `--stop-after-known` | 4 | already-archived posts in a row that mean "caught up" |
| `--refresh-window` | 3d | posts younger than this get engagement snapshots |
| `--since` | – | never go older than this date |
| `--backfill` | off | ignore "caught up" (history crawl) |
| `--before` | – | start the timeline at a date (`YYYY-MM-DD`), or `auto`: below the oldest post archived so far; paged by query, implies `--backfill` |
| `--comments` | permalink | [`FBARCHIVE_COMMENTS`] `off` / `feed` (only what the timeline shows) / `permalink` / `dialog` (one query per post) |
| `--comments-max-age` | 7d | posts older than this get no comment reads (`0`: no limit) |
| `--top-comments` | 0 | other people's top-level comments kept per post (0: none) |
| `--author-replies` | off | also keep the page's replies inside comment threads, and the comment each one answers |
| `--no-commenter-names` | off | drop names/ids of commenters other than the page (only matters with the two above) |
| `--media` | images | `off` / `images` / `all` (+ videos via yt-dlp) |
| `--screenshots` | off | screenshot each post page when opened |
| `--page-delay` / `--scroll-delay` | 10-30 / 2.5-5 s | politeness |
| `--page-timeout` | 30m | a page still running after this gets its browser killed and restarted; the run goes on with the next page |
| `--debug` | off | dump every payload + screenshots to `<data>/debug/` |
| `daemon --at` | – | one run a day at `HH:MM` (± `--jitter`, 30m) instead of every `--interval` (6h); catches up at start when no complete run started in the last 20 h |

Environment: `FBARCHIVE_DATA_DIR`, `FBARCHIVE_PAGES`, `FBARCHIVE_COOKIES`,
`FBARCHIVE_COMMENTS` (`--comments`), `FBARCHIVE_AT` / `FBARCHIVE_INTERVAL` (the daemon's
`--at` / `--interval`), `FBARCHIVE_PROXY`, `FBARCHIVE_CHROMIUM`, `FBARCHIVE_HEADLESS`,
`FBARCHIVE_LOCALE` (hu-HU), `FBARCHIVE_TIMEZONE` (Europe/Budapest; also the clock
`--at` follows).

### Through an SSH host

To make the logged-in session always come from one known IP, whatever machine
the archiver runs on, it can send everything through an SSH host: the browser,
the media downloads and yt-dlp. It is the same tunnel as Parlamonitor's
scraper (`fbarchive/ssh_proxy.py` is a copy of `scraper/parlamonitor/ssh_proxy.py`),
configured by the same variables, so the lines of Parlamonitor's `.env` can be
pasted into this directory's `.env` as they are:

```bash
PARLAMONITOR_SSH_HOST=ssh.example.org
PARLAMONITOR_SSH_PORT=22
PARLAMONITOR_SSH_USER=someuser
PARLAMONITOR_SSH_KEY_FILE=/home/me/.ssh/tunnel_key   # Docker: host path, mounted read-only
# PARLAMONITOR_SSH_KEY=/home/me/.ssh/tunnel_key      # without Docker: the key's path
# PARLAMONITOR_SSH_KEY_PASSPHRASE=…                  # if the key is encrypted
# PARLAMONITOR_SSH_KNOWN_HOSTS=/path/known_hosts     # else any host key is accepted
```

It needs `paramiko` (in `requirements.txt` and the image). It is on once
`PARLAMONITOR_SSH_HOST` is set, and then takes the place of `FBARCHIVE_PROXY`.
It fails closed: if the tunnel will not come up, the run stops with status
`tunnel_down` (`status` shows the SSH error) and the daemon tries again within
the hour; it never falls back to the direct route. A tunnel that drops during a
run is re-dialled. With any proxy, Chromium's WebRTC is kept off non-proxied UDP,
which would otherwise reveal the real address. `check-login` goes through the
tunnel as well, so it also checks that the tunnel works.

## Web UI

```bash
python -m fbarchive serve                          # http://localhost:8090/
python -m fbarchive serve --host 0.0.0.0 --auth kmonitor:jelszo
```

A small, read-only UI for searching and filtering the archive. It is
separate from Parlamonitor and uses only the standard library (`http.server` +
SQLite), so it runs from the same image with nothing extra to install. In Docker
it is the `ui` service. The UI is in Hungarian.

* **Posts**: full-text search, combinable with filters for party, MP (several at
  once), date range, content (external link, photo, video, shared post, a comment
  by the page itself) and flags (edited, deleted/unavailable, collaborative), plus
  own posts vs. others' posts shown on the page. Results sort by relevance, date,
  reactions, comments, shares or views. Above the results: a timeline of the
  matching posts (click a bar to narrow to that day/week/month), the split by party,
  and the most active MPs (all clickable). Each post opens into a detail view with
  every archived version (word-level diff), the engagement history, the kept
  comments and all metadata. Every filter is in the URL, so a search can be
  shared as a link.
* **Pages** (*Oldalak*): one row per page: MP, party, followers (and their
  change), number of archived posts, newest post, last crawl, and the crawl status
  or last error.

The filters sit in one panel above the results. The search box has two scope
switches, the post text and "links, comments" (link previews plus the page's own
comments), and an accent-sensitive switch (*Ékezetérzékeny*). Below it: MP (type
to pick one or more), party, date range, sort and page size; then one-click chips
for the content and flag filters.

Search: by default diacritics do not matter (`migracio` finds *migráció*; the
accent-sensitive switch turns that off), and every word matches as a prefix
(`migráci` finds *migrációs*, *migrációról*). SQLite has no
Hungarian stemmer, so prefixes do that job. `"…"` is an exact phrase, `-szó`
excludes, `OR` makes either term enough. Indexed per post: its text, title,
hashtags, link previews, the shared post's text, the place, and **the page's own
comments** (the "link in the first comment"). If an archive holds other people's
comments (from `--top-comments` / `--author-replies`), the post view shows them, but
they are deliberately **not** searchable: they were written by private persons.

The UI opens the archive read-only and keeps its own search index in
`<data>/ui-index.db`, picking up new and changed posts every minute (`--refresh`).
That file can be deleted at any time; it is rebuilt on the next start. Images are
served from the archive's `media/` (and `videos/`) folders only, never from
facebook.com, so viewing the archive tells Facebook nothing. The rest of the data
dir is never served (the browser profile there is a live login). It binds to
127.0.0.1 unless told otherwise; `--auth user:password` (`FBARCHIVE_UI_AUTH`) adds
HTTP basic auth.

## Collaborative posts, and posts by others

A **collaborative (co-authored) post** — "Bóka János and 3 others" — is one post on
every co-author's timeline. Facebook lists all authors in it, and the post id is
the same everywhere (only its internal story id differs per timeline), so it is
archived **once** and linked to every archived page it appears on
(`post_pages`): it counts as already known on each of those pages, its comments
are read once, a comment by *any* co-author is kept as an author comment, and the
export lists every representative involved (`rep_ids`, `pages`, `authors`,
`collaborative: true`). `posts.author_count` > 1 marks them.

A post by someone else shown on a representative's timeline (one they are
tagged in, say) is archived too but marked `is_page_author = 0`, and its
comments are not fetched.

## What is stored

Everything lives in `<data>/fbarchive.db` (SQLite) plus files under `<data>/`:

| table | |
| --- | --- |
| `representatives`, `pages`, `page_representatives` | the CSV; `pages` adds the resolved numeric id, name, crawl status, last error |
| `page_snapshots` | per crawl: name, followers, likes, verified, category, profile/cover picture, raw header JSON |
| `post_pages` | which archived pages each post was seen on, and whether that page is one of its authors |
| `posts` | latest state of each post: text, URL, time, author/actors, privacy, hashtags, mentions (with ids), external links (unwrapped from `l.facebook.com`), link preview cards, attachments, shared post, place, tagged people, media count, latest stats, `unavailable_at` when it disappeared |
| `post_versions` | every distinct content a post was seen with — edits are new versions |
| `post_stats` | reactions (total and per type), comments, shares, views — a row whenever they change |
| `post_raw` | the raw Facebook JSON of the post (compressed): with each new version and the first permalink visit |
| `media` | photos (best resolution, with Facebook's alt text), video thumbnails/metadata, link preview images, profile/cover pictures; the file is at `local_path` (content-addressed `media/ab/<sha256>.jpg`) |
| `comments` | by default the page's own top-level comments only; `--author-replies` adds its replies in threads and the comments they answer, `--top-comments N` the first N others ("most relevant"); edits kept in `text_history_json`. `fbarchive prune-comments` deletes what a narrower policy no longer keeps |
| `runs`, `crawls` | what each run did per page, stop reason, errors |

A post counts as edited only when its content really differs: a truncated
"See more" text, or an album showing only its first photos, is the same version
seen less completely (the fuller copy is kept). Images are downloaded right away
because Facebook's CDN links expire within days. Albums: the timeline (and possibly
the post page) shows only the first few photos; `media_count` records the album's
full size.

## Checked against the real facebook.com (November 2026)

With a logged-in account, on a civil-society page and a large politician's page:
page id, name, follower count, profile/cover pictures; post text, time,
permalink, privacy, reactions by type, comment and share counts, photos (with
Facebook's alt text), albums, link previews and their target URL, shared posts,
events, reels, a 4-author collaborative post; the page's own comments with the
links in them ("A tanulmányok itt érhetőek el: https://…"); image downloads;
stopping when caught up; the login redirect when logged out. On 2026-11-27, the two
in-page queries: the post dialog query (doc_id read from the site's module registry,
~1 s, every page-own comment the post-page visits had stored) and the timeline query
with `beforeTime` (3 posts per request, identical to the scrolled copies). Known gaps: video
**view counts** are not in the timeline data (Facebook shows them only on the
video's page), and an album's photos beyond the first few are not fetched.

## When Facebook changes something

It will. Symptoms: posts with empty text/stats, or `posts_new` stuck at 0 while
the page is clearly active. Run one page with `--debug`, look at (or share) the
dumped `debug/<page>/<time>/*.html` / `*-graphql-*.txt` payloads, adjust
`extract.py` (tests in `tests/test_extract.py` show the expected shapes), and run
`python -m fbarchive reparse` to re-read what was already archived. If
`--comments dialog` logs "comments by query failed" on every page, the query's
variables changed: compare `DIALOG_VARIABLES` in `relay.py` with what the site
sends when you open a post's comments in DevTools (the run keeps working through
post pages meanwhile).

## Notes on law and ethics

Scraping is against Facebook's terms of service, whatever the purpose; weigh that
and the account risk. Posts of public pages of elected officials are the point of
the archive. Comments are written by private people, so by default none of
theirs are kept, not even in the threads the page replies in (GDPR data
minimisation). If you widen that with `--top-comments` / `--author-replies`,
`--no-commenter-names` stores none of their identities. The archive contains personal data either way
— keep the data directory access-controlled.

## Tests

```bash
pip install pytest
python -m pytest            # from this directory
```

The unit tests run on synthetic payloads shaped like facebook.com's
(`tests/fbfake.py`). `tests/test_integration.py` drives a real headless Chromium
against a mock facebook.com (`tests/mockfb.py`: embedded JSON, infinite-scroll
GraphQL with streamed and deferred parts, permalinks, images, a login redirect,
the Relay session fields and module registry the in-page queries use) through first
crawl, incremental re-crawl, edit detection, deletion detection, comment selection,
media download, export, comments by the dialog query and its fallback, and a
backfill resumed by query. Set `FBARCHIVE_CHROMIUM` if
Playwright's own browser is not installed. `tests/test_ui.py` runs the web UI's API
over a real HTTP server on a synthetic archive: search, filters, index freshness,
auth, and that nothing outside `media/` can be fetched.
