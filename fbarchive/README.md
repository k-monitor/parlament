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
`fbarchive` drives a **real headless Chromium** (Playwright) and reads what
facebook.com itself serves.

It does so **logged out** by default: no Facebook account, no cookies (see
[Logged out](#logged-out-the-default)). Each page's posts are found in the page's
**Page Plugin** feed — the embeddable timeline news sites show in their sidebars,
made for logged-out visitors, paged five posts at a time — and every post not
archived yet is opened once: logged out, a post's own page still carries the
whole post in the same JSON the logged-in timeline gets, and its first comments.
No GraphQL request is made.

With a logged-in account's cookies (optional, the way this started) it scrolls
each page like a person would and **listens** to what facebook.com's own
JavaScript receives: the JSON embedded in the HTML and every `/api/graphql/`
response. It never replays or forges requests by default, so it does not break
every time Facebook rotates its query ids. (Two opt-in options do send the site's
own queries from inside the page, for speed; see
[Faster, opt-in: queries from inside the page](#faster-opt-in-queries-from-inside-the-page).)

Parsing (`fbarchive/extract.py`) does not hard-code Facebook's deeply nested,
constantly changing paths. It reads the payloads the way Relay does, by node
identity — every fragment of a story (id `UzpfS…`), comment (`Y29tbWVudDo…`) or
profile is gathered wherever it appears, and fields are looked up by key within
that node only (never leaking into a shared post or a comment). The raw JSON of
every post is stored too, so anything the parser does not understand yet is not
lost: improve the parser, run `fbarchive reparse`.

Per page and run (logged in; logged out, step 1 reads the plugin feed instead of
scrolling, and opens only the posts it does not have yet):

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

## Logged out (the default)

Without `--cookies` / `FBARCHIVE_COOKIES` the archiver crawls logged out. It was
built after the logged-in account got flagged and rate limited (2026-11-28), and
checked that day from a residential Hungarian IP on four MP pages: 21 new posts,
the page's own "link in the comment" comments, no block.

What a logged-out visitor gets, measured that day:

* **The page itself** (`facebook.com/<page>`): the page's facts (id, name,
  followers, profile and cover picture) and one or two posts in the HTML, then a
  login dialog. The timeline's own GraphQL query answered "Rate limit exceeded"
  after about five page loads in ten minutes, so **the logged-out crawl sends no
  GraphQL at all**: the browser cancels the page scripts' GraphQL calls before they
  leave it — with Chromium's own request blocking, set on each tab, which keeps the
  HTTP cache. (A Playwright route would switch the cache off for the whole browser:
  until 2026-12-04 every load fetched Facebook's ~2.2 MB of scripts again. Should
  the blocking ever fail, or a GraphQL request get an answer anyway, the run logs
  it and falls back to the route.)
* **The Page Plugin** (`/plugins/page.php?href=<page>&tabs=timeline`, fetched like
  an embed fetches it): five posts per request, each with its permalink and time,
  and a cursor for the next five. On a busy page, 26 requests went back a month
  (130 posts) without a sign of a limit. Its markup is Facebook's old "classic" HTML,
  so it only *finds* posts; it is not parsed for content. Every post archived
  earlier from that page was in it, found by its time (exact to the second; reels
  change URL between sightings).
* **A post's own page**: its server-rendered HTML holds the full post in the same
  Relay JSON as the logged-in timeline — same post ids, so the logged-out crawl
  continues the archive the logged-in one built — plus the first ten "most
  relevant" comments. Every page-own comment the logged-in crawl had stored on the
  posts compared (7 of 7) was among them.

So a run, per page: the page's HTML (facts, the one or two posts in it) once a week,
the plugin feed from the newest post until caught up (2 already-archived posts in a
row, whatever their age: the feed is strictly newest first, a pinned post aside), then
the page of each post not archived yet: stored with its comments.
The feed is requested from one tab that stays on a plugin page for the whole browser
session: sent from another page's plugin, the feed request answers for the page it
names all the same (checked live 2026-12-02, both plugin variants, cursor paging
included), so a page's feed costs one load instead of two (its plugin page + the
request). A page whose request fails there gets its own plugin page opened, which
renews the tab's session; if that keeps being needed (3 pages in a row whose own
plugin then worked), the run stops sharing the tab. That is the post's only comment read logged out — no day-old re-read, since
every read is a post page load (logged in, run 10 found a page-own comment the first
read had missed in 55 of 1,165 re-reads).

The page's own view — follower count, profile and cover pictures, name — is opened
once every `--page-view-every` (7 days, `FBARCHIVE_PAGE_VIEW_EVERY`; `0`: every run), on
a weekday picked by the page (a stable hash of its URL), so ~24 of the 168 pages are
viewed a day instead of all of them on one; a page whose day was missed is viewed on
any run once it is 10.5 days old. Never-viewed pages are viewed at once. Its posts
are read every run either way: they come from the plugin feed.

Except a **quiet** page's: one that was not available last time, has no plugin feed
(a personal profile: only its weekly page view shows anything), or has posted nothing
for 14 days is crawled only once every `--quiet-every` (7 days, `FBARCHIVE_QUIET_EVERY`;
`0`: every run), on its page-view day, from its last crawl. A quiet page that starts
posting again is found on its next turn (the feed goes back as far as needed) and is
crawled daily from then on. Never-crawled pages, pages whose last crawl failed, `--only`
and backfill runs are never skipped. The run log names the pages skipped, and
`runs.pages_skipped` counts them.

Known gaps, logged out:

* **Personal profiles** (2 of the 168 pages: no Page behind the profile) have no
  plugin, and their logged-out HTML shows no posts: nothing is archived for them.
* **Reels**: a reel's page has no reaction count logged out (the comment count is
  there). The plugin shows a like count, but only likes, not all reactions, so it is
  not recorded.
* **Comments**: only the first ten per post (the page's own are among them); the
  logged-out pages load no more.
* **Engagement over time and edits**: a logged-in run re-reads every recent post's
  numbers as it scrolls past; logged out, a post's numbers and text are read once,
  when it is found (and by `verify`) — and the one or two posts a weekly page view
  shows.
* **Page facts** (followers, pictures) weekly, not daily (`--page-view-every`).
* `--comments dialog` and `--before` need GraphQL. Logged out, `dialog` reads the
  post pages instead, and `--before DATE|auto` becomes a backfill through the plugin
  feed from the top, opening only posts not archived yet (and none newer than DATE).

**Pace.** Facebook walls off an IP that loads too much while logged out: every
page then redirects to the login page, in every browser, fresh ones included, for
hours. On 2026-11-28 the residential IP the daily pass came from was walled after
about 470 loads in 100 minutes (~280 an hour: 59 pages, 294 of them post pages, a
backlog of day-old comment reads). So a logged-out run loads at most
`--loads-per-hour` (60, `FBARCHIVE_LOADS_PER_HOUR`) things from Facebook an hour,
on average: page HTML, post pages, the plugin and each of its feed requests. The
pauses between pages and posts count toward the spacing, and the watchdog
(`--page-timeout`) does not count the waiting against a page. Each page's loads
are logged and stored (`crawls.loads`, `runs.loads`), so the cap can be tuned
against what Facebook tolerates.

The cap alone did not keep the wall away: on 2026-11-29 the same IP (walled the
day before, clear again 15 h later) was walled after 153 loads in 154 minutes at
the 60-an-hour pace — 13 pages. Both walls were met on a page's **own view**
(`facebook.com/<page>`), never on a post page, though post pages were most of
the loads (88 of 153). So a page view that redirects to the login page no longer
ends a logged-out run: the run notes it, stops asking for page views, and goes on
reading every page through its plugin feed and its posts' own pages. Those pages
get no page facts (followers, pictures) in that run, and the run's `error` says
from which page on. The run stops as `blocked` only when the plugin or a post page
is walled too (or when the feeds of pages that have one fail three pages in a
row, which would mean the same without a redirect). A walled plugin can also look
like this: the plugin page loads, sends its feed request, and its own script then
goes on to the login page as soon as the answer starts (10 datacenter proxy IPs,
2026-12-03: 7 did it) — also `blocked`.

When Facebook does turn logged-out visitors from the IP away, the run stops as
`blocked`, logging how many loads it made in how long, and the daemon waits (12 h
after the first block, doubling up to a day). (With [several exits](#several-exits-at-once-logged-out),
a walled exit drops out and the others go on; the run stops only when all are walled.) The walled page keeps its place, so the
next run starts with it and the pages after it. Don't run it from a server IP:
Facebook sends logged-out visitors from those to its login page. A residential IP works; the [SSH tunnel](#through-an-ssh-host) can
provide one. The logged-out browser has a profile of its own
(`<data>/browser-profile-anon/`), which declines Facebook's optional cookies and
never holds a session cookie.

## Logged in (optional): cookies

Facebook redirects logged-out visitors from server IPs straight to `/login`
(verified while building this). From such an IP, or to read more than the
logged-out pages show (all comments, reel reactions, numbers at every run), the
archiver can use the cookies of a logged-in account instead. Expect the account to
be flagged sooner or later: the one used for the first runs was rate limited
within two days (2026-11-28).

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
* Docker: set `FBARCHIVE_COOKIES_FILE=./cookies.txt` and
  `FBARCHIVE_COOKIES=/config/cookies.txt` in `.env`.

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

# one pass over every page, logged out
python -m fbarchive run --pages pages.csv

# the automatic mode: one pass a day at 04:00 Budapest time (± 30 min), forever —
# what docker-compose.yml runs; a missed or killed day is caught up when it starts
python -m fbarchive daemon --at 04:00 --pages pages.csv

# …or a pass every 6 h (± 30 min)
python -m fbarchive daemon --interval 6h --pages pages.csv

# logged in instead (see "Logged in (optional)")
python -m fbarchive daemon --at 04:00 --comments dialog --pages pages.csv --cookies cookies.txt

# first deep crawl (history), page by page, gently
python -m fbarchive run --only peldakepviselo --backfill --since 2026-01-01 \
    --max-posts 2000 --max-scrolls 400

# continue every page's history below the oldest archived post, by query (see below)
python -m fbarchive run --before auto --since 2026-01-01 --max-posts 300 --max-scrolls 120

# one pass now, comments with one query per post instead of opening each post's page
python -m fbarchive run --comments dialog

# re-open the last two weeks' posts: flags deleted posts, catches late edits
python -m fbarchive verify --days 14

# logged out: reach the archive back to April, two hours of it now (the daemon does
# this by itself after each pass once FBARCHIVE_BACKFILL_UNTIL is set; see below)
python -m fbarchive backfill --backfill-until 2026-04-01 --for 2h
python -m fbarchive status --backfill-until 2026-04-01   # … and how far it has got

python -m fbarchive status                       # per-page overview
python -m fbarchive export --format jsonl --out posts.jsonl
python -m fbarchive export --format csv --out posts.csv --since 2026-11-01
python -m fbarchive reparse                      # re-derive posts from stored raw JSON
python -m fbarchive prune-comments --dry-run       # what the comment policy no longer keeps
```

Or with Docker: `docker compose up -d --build` (see `docker-compose.yml`), logged
out unless `.env` gives it cookies. It crawls the pages in
`hungarian_mps_2026-2030_facebook.csv` (`FBARCHIVE_PAGES_CSV` points elsewhere) and
starts the web UI on <http://localhost:8090/>.

The container updates the archive **once a day at 04:00** Budapest time (± 30 min),
reading comments from the posts' pages (`--comments permalink`); both are settings in `.env`
(`FBARCHIVE_AT`, `FBARCHIVE_COMMENTS`; an empty `FBARCHIVE_AT=` goes back to a pass
every `FBARCHIVE_INTERVAL`). When it starts and no complete run (every page, finished
ok) started in the last 20 hours — the first start, a reboot over 04:00, a run killed
halfway — it runs at once instead of waiting for the next morning. A post's comments
are read at most twice: by the first run after it appears (skipped while it has no
comments, or when the timeline already showed the page's own) and by the first run
once it is a day old; after a week (`--comments-max-age`) it is left alone. Logged out
only the first of those. A logged-in
daily pass should take about three hours, estimated from the first dialog-mode pass
(2026-11-27: 4 h 43 min, most of it a backlog of 1,885 posts' comments that earlier
runs had capped). A logged-out one takes longer: about three loads per page plus
one per post page, at most 60 an hour (`FBARCHIVE_LOADS_PER_HOUR`). Measured on
2026-11-29: 11.7 loads a page (13 pages: 1 page view, 1 plugin page, 2.9 feed
requests and 6.8 post pages each, 4.5 of those the day-old comment re-reads), which
is ~33 hours for 168 pages, more than a day. Since then: the feed is read only until
the first archived posts (not back through the 3-day refresh window, which the feed
cannot refresh anyway: ~1.5 requests a page saved), the day-old comment re-read is
gone, and the page view is weekly. That leaves about 1 plugin page + ~1.5 feed requests
+ one post page per new post (MPs post ~2.2 a day) + 1/7 page view ≈ 5 loads a page,
~14 hours for 168 pages at 60 an hour (an estimate: not measured yet). Run 20
(2026-11-29, the first full logged-out pass) measured it instead: 1,672 loads in 27.9 h,
exactly the cap, of which 1,101 post pages (938 new posts: a 2½-day backlog), 370 feed
requests, and two loads per page even with nothing new (plugin page + feed request).
Since 2026-12-02 the feed request goes out from a shared tab (1 load a page, not 2),
"caught up" takes 2 archived posts instead of 4 (replayed against run 20: 308 feed
requests instead of 370, the same new posts found), and quiet pages are crawled weekly.
Estimated per day for ~200 pages posting ~500 posts: ~200 feed loads + ~120 more feed
requests + ~600 post pages + ~30 page views ≈ 950 loads ≈ 16 hours. A pass costs that
fixed part plus ~1.2 loads per post since the previous pass, so a pass that ran long
makes the next one longer too, and they settle back over a few days. A run that is
cut short (a block, a restart) resumes with the pages it did not reach.

Don't run the container and a local venv on the same `fbdata/`: the image installs
the current Playwright, whose newer Chromium upgrades the browser profile, and the
older Chromium of a venv may then refuse to open it. The data dir's lock already
stops two runs from overlapping.

Every flag has a default; the important ones:

| flag | default | |
| --- | --- | --- |
| `--max-posts` | 60 | posts per page per run (an incremental run stops far earlier) |
| `--stop-after-known` | 4 / 2 | already-archived posts in a row that mean "caught up" (4 logged in; 2 logged out, where the plugin feed is strictly newest first) |
| `--refresh-window` | 3d | posts younger than this get engagement snapshots |
| `--since` | – | never go older than this date |
| `--backfill` | off | ignore "caught up" (history crawl) |
| `--before` | – | start the timeline at a date (`YYYY-MM-DD`), or `auto`: below the oldest post archived so far; paged by query, implies `--backfill` (logged out: a plugin-feed backfill from the top) |
| `--comments` | permalink | [`FBARCHIVE_COMMENTS`] `off` / `feed` (only what the timeline shows) / `permalink` / `dialog` (one query per post; logged in only) |
| `--comments-max-age` | 7d | posts older than this get no comment reads (`0`: no limit) |
| `--top-comments` | 0 | other people's top-level comments kept per post (0: none) |
| `--author-replies` | off | also keep the page's replies inside comment threads, and the comment each one answers |
| `--no-commenter-names` | off | drop names/ids of commenters other than the page (only matters with the two above) |
| `--media` | images | `off` / `images` / `all` (+ videos via yt-dlp) |
| `--screenshots` | off | screenshot each post page when opened |
| `--page-delay` / `--scroll-delay` | 10-30 / 2.5-5 s | politeness (logged out, the scroll delay is the pause between plugin-feed requests) |
| `--loads-per-hour` | 60 | [`FBARCHIVE_LOADS_PER_HOUR`] logged out: at most this many Facebook loads (page, post page, plugin, feed request) an hour on average; `0`: no cap |
| `--page-view-every` | 7d | [`FBARCHIVE_PAGE_VIEW_EVERY`] logged out: open a page's own view (follower count, pictures, name) this often, on a weekday of its own; its posts are read every run regardless; `0`: every run |
| `--quiet-every` | 7d | [`FBARCHIVE_QUIET_EVERY`] logged out: crawl quiet pages (not available, no plugin feed, or no post for 14 days) only this often, on their page-view day; `0`: every run |
| `--extra-ssh-hosts` | – | [`FBARCHIVE_EXTRA_SSH_HOSTS`] logged out: more SSH hosts to crawl through at the same time, `[user@]host[:port][=keyfile]`, comma-separated (see [Several exits at once](#several-exits-at-once-logged-out)); `""`: none for this run |
| `--backfill-until` | – | [`FBARCHIVE_BACKFILL_UNTIL`] logged out: reach every page's archive back to this date in the daemon's spare time (see [History backfill](#history-backfill-logged-out)); unset: no backfill |
| `--backfill-loads` | 400 | [`FBARCHIVE_BACKFILL_LOADS`] Facebook loads per exit per day for the backfill |
| `--backfill-loads-per-hour` | 40 | [`FBARCHIVE_BACKFILL_LOADS_PER_HOUR`] the backfill's pace, per exit |
| `--backfill-margin` | 3h | [`FBARCHIVE_BACKFILL_MARGIN`] the backfill stops this long (plus the jitter) before the next pass is due |
| `--backfill-step` | 20 | feed requests (5 posts each) a page gets per backfill turn before the next page's turn |
| `--page-timeout` | 30m | a page still running after this (not counting `--loads-per-hour` waits) gets its browser killed and restarted; the run goes on with the next page |
| `--debug` | off | dump every payload + screenshots to `<data>/debug/` |
| `daemon --at` | – | one run a day at `HH:MM` (± `--jitter`, 30m) instead of every `--interval` (6h); catches up at start when no complete run started in the last 20 h |

Environment: `FBARCHIVE_DATA_DIR`, `FBARCHIVE_PAGES`, `FBARCHIVE_COOKIES` (unset: logged out),
`FBARCHIVE_COMMENTS` (`--comments`), `FBARCHIVE_LOADS_PER_HOUR` (`--loads-per-hour`),
`FBARCHIVE_PAGE_VIEW_EVERY` (`--page-view-every`), `FBARCHIVE_QUIET_EVERY` (`--quiet-every`),
`FBARCHIVE_AT` / `FBARCHIVE_INTERVAL` (the daemon's
`--at` / `--interval`), `FBARCHIVE_EXTRA_SSH_HOSTS` (`--extra-ssh-hosts`),
`FBARCHIVE_BACKFILL_UNTIL` / `_LOADS` / `_LOADS_PER_HOUR` / `_MARGIN` (the `--backfill-*` flags), `FBARCHIVE_PROXY`, `FBARCHIVE_CHROMIUM`, `FBARCHIVE_HEADLESS`,
`FBARCHIVE_LOCALE` (hu-HU), `FBARCHIVE_TIMEZONE` (Europe/Budapest; also the clock
`--at` follows).

### Through an SSH host

To make Facebook always see one known IP — a residential one for the logged-out
crawl, the account's usual one for a logged-in session — whatever machine the
archiver runs on, it can send everything through an SSH host: the browser,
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

### Several exits at once (logged out)

A logged-out pass is paced by Facebook's login wall, and the wall is per IP: at
60 loads an hour, a pass over ~200 pages takes about a day. Each extra SSH host is
another IP with a cap of its own, and the run crawls through all of them at the
same time — two exits, about half the time:

```bash
FBARCHIVE_EXTRA_SSH_HOSTS=socks@second.example.org:57872, third.example.org:2222=/run/secrets/ssh_key_3
```

Entries are `[user@]host[:port][=keyfile]`, separated by commas or spaces. The user,
the port, the key (with its passphrase) and `known_hosts` default to the
`PARLAMONITOR_SSH_*` values. The main route — the `PARLAMONITOR_SSH_HOST` tunnel, or
the direct connection when that is unset — is always the first exit. On the command
line it is `--extra-ssh-hosts`; `--extra-ssh-hosts ""` turns the extra hosts off for
one run. An entry that cannot be read stops the command before it starts.

Each exit gets its own Chromium (a few hundred MB of memory each), with its own
logged-out profile (`browser-profile-anon-<host>_<port>/`; the main route keeps
`browser-profile-anon/`), its own `--loads-per-hour` and its own login-wall state.
Pages go, least recently crawled first, to whichever exit is free next. Each crawl
records the exit it went through (`crawls.via`), `status` shows how the last run's
pages and loads were split, and log lines carry the exit's `[host:port]`.

An exit that gets walled, or whose tunnel will not come up, drops out of the run,
and the page it was on goes back to the queue for the others. The run is `ok` as
long as every page got crawled (its `error` names the exits that stopped). It is
`blocked` (or `tunnel_down`) only when every exit stopped with pages left. Logged
in, only the main route is used: the account's session keeps one IP.

The extra hosts must have IPs of their own: two tunnels into machines behind the
same home connection share one wall. [`ssh-exit/`](ssh-exit/README.md) turns a
machine into one: a podman-compose sshd that lets the archiver's key forward to
ports 443 and 80 on the internet and do nothing else. In Docker, a key other than the main one
needs its own bind mount: add a line under `volumes:`, such as
`- /home/me/.ssh/key3:/run/secrets/ssh_key_3:ro`.

### History backfill (logged out)

The daily pass keeps up with new posts; most pages' archives reach back only a month
or two before it began. With `FBARCHIVE_BACKFILL_UNTIL=2026-04-01` the daemon spends
the time between a pass and the next reaching every page's archive back to that date,
a little every day:

* It starts after a pass that went `ok`, and stops `FBARCHIVE_BACKFILL_MARGIN` (3h)
  plus the jitter before the next pass is due — so the next day's pass is never in
  question. With less than half an hour left, it does not start.
* Each exit spends at most `FBARCHIVE_BACKFILL_LOADS` (400) Facebook loads a day on
  it, at `FBARCHIVE_BACKFILL_LOADS_PER_HOUR` (40). The day's loads are counted from
  the start of the latest pass, so restarting the daemon does not give it a fresh
  budget. Why so careful: on 2026-12-06 the main exit was walled after 739 loads in
  12 hours at 60 an hour, while a pass costs ~260 loads per exit (two exits, ~4.5 h).
* An exit that met the login wall in the pass is left out; one walled during the
  backfill stops for the day (`blocked` in its run), the others go on.

**What it reads.** Each page's plugin feed, below what the archive already has, and it
stores the posts **from the feed's own markup** — five posts a load, no post page
opened (the daily crawl opens one per new post, ~1.2 loads). The feed's classic HTML
carries a post's full text (the part behind "Továbbiak" is there, only hidden),
photos (the same photo ids the full read keys media by), link previews, a shared
post, a video's thumbnail and its like / comment / share counts; the numeric post id
— the same `post_key` the full read gives — comes from the like button's setup in the
answer's `jsmods` (whose element names sometimes carry an `@<hash>` the button's
reference to them does not). Checked live on 2026-12-08 against posts the archive had
read in full: the same ids, texts, photo and video ids, links and shared posts; the
page id there is the page's `fb_id`, so the posts count as the page's own. A trial on
one page that day: 144 posts back to mid-September in 62 loads, resumed from its saved
cursor in a fresh browser. What these posts
lack: reactions by type (the feed shows likes only, stored as `{"like": n}` with the
total unknown), the page's own comments, mentions' ids, the raw Relay JSON (their
markup is kept in `post_raw` instead, `source = 'plugin'`, and `reparse` reads it
again). Their normalised JSON says `"read_from": "plugin_feed"`; should a post's own
page ever be read later, that reading replaces the feed's (not counted as an edit),
and the feed never overwrites a full reading. Posts younger than a week are left to
the daily crawl, which reads their comments. A post the answer gives no id for is
opened from its own page, as the daily crawl would.

**In what order.** A page gets 20 feed requests (`--backfill-step`) a turn, then goes
back in line; the page whose archive reaches back least far is always next, so the
archive grows back evenly in time across the pages (all pages to October, then to
September…). After every feed request the page's place in the feed is saved (its
cursor, `pages.backfill_cursor`), and the next turn — the next day, from a fresh
browser — goes on from there: a cursor answered the same five posts from a new profile
through another page's plugin (checked live 2026-12-08). A cursor that no longer
answers is dropped and the feed read again from the newest post (skipping what is
archived), which the log says. On a page's first turn the feed is read from the top,
past what the daily crawl archived (~17k posts across the pages on 2026-12-08, ~3,300
feed requests once). A page is done when its archive reaches the date (two posts in a
row older than it), or its feed ends (`pages.backfill_end`). Pages whose plugin feed no
crawl has read (personal profiles, pages gone) are not backfilled. Each turn is a
`crawls` row of a `runs` row with mode `backfill`; the page's own crawl state
(`last_crawled_at`, `status`, the quiet-page rules) is left to the daily crawl.

Roughly: ~200 pages × ~2.3 posts a day × the months since April ≈ 90–125k posts ≈
20–25k feed requests; at 2 × 400 loads a day, about a month. `status --backfill-until
DATE` shows how many pages are there and how far back the rest reach.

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
| `post_raw` | the raw Facebook JSON of the post (compressed): with each new version and the first permalink visit; for a post the history backfill read from the plugin feed, its markup there (`source = 'plugin'`) |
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

Logged out, on 2026-11-28, from a residential Hungarian IP: page facts from the
page's HTML; the Page Plugin feed (5 posts a request, its cursor, the `@<hash>`
module name on later pages, 130 posts / a month deep); posts read from their own
pages (text, time, reactions by type, comments, shares, attachments, the page's
own comments with their links); a crawl of four MP pages through the archiver
itself (21 new posts, 2 page-own comments, no block, no GraphQL request). The
first full daily pass, before the load cap existed, was walled after 59 pages
(see **Pace** above). Not
available logged out: anonymous GraphQL (rate limited), reel reactions, more than
ten comments per post, anything of a personal profile.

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
(`tests/fbfake.py`; `tests/test_plugin.py` for the Page Plugin feed's markup;
`tests/test_pacer.py` for the logged-out load cap and the watchdog).
`tests/test_integration.py` drives a real headless Chromium
against a mock facebook.com (`tests/mockfb.py`: embedded JSON, infinite-scroll
GraphQL with streamed and deferred parts, permalinks, images, a login redirect,
the Relay session fields and module registry the in-page queries use, and the Page
Plugin with its cursor-paged feed) through first
crawl, incremental re-crawl, edit detection, deletion detection, comment selection,
media download, export, comments by the dialog query and its fallback, a
backfill resumed by query, and the logged-out crawl (plugin feed, caught-up
re-run, no GraphQL sent, login wall, a profile without plugin, two exits through two
stand-in SSH tunnels with one of them walled). `tests/test_exits.py` covers the extra
SSH hosts, the page queue and a several-exit run's status. Set `FBARCHIVE_CHROMIUM` if
Playwright's own browser is not installed. `tests/test_ui.py` runs the web UI's API
over a real HTTP server on a synthetic archive: search, filters, index freshness,
auth, and that nothing outside `media/` can be fetched.
