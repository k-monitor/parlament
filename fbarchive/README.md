# fbarchive — Facebook archive of the representatives' pages

Archives, automatically and on a schedule, every post of a list of Facebook pages
— each linked to a member of parliament (name + id) — with as much metadata as
Facebook gives its own web app, every later edit, engagement over time, the
images, and a **minimal** set of comments (the page's own comments first: that is
where politicians put "the link is in the first comment" and follow-up context).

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
every `/api/graphql/` response. It never replays or forges requests, so it does
not break every time Facebook rotates its query ids.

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
3. open each new post's own page to read its comments, and once more when it is a
   day old (authors often add the link/context later);
4. download the images while their signed CDN links still work.

Facebook lazy-loads parts of a post (a link preview's target URL, for one) only
once the post scrolls into view, so the archiver scrolls in less-than-a-screen
steps and re-reads a post when such late parts arrive.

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

## Running

```bash
cd fbarchive
pip install -r requirements.txt
python -m playwright install --with-deps chromium

# one pass over every page
python -m fbarchive run --pages pages.csv --cookies cookies.txt

# the automatic mode: a pass every 6 h (± 30 min), forever
python -m fbarchive daemon --interval 6h --pages pages.csv --cookies cookies.txt

# first deep crawl (history), page by page, gently
python -m fbarchive run --only peldakepviselo --backfill --since 2026-01-01 \
    --max-posts 2000 --max-scrolls 400

# re-open the last two weeks' posts: flags deleted posts, catches late edits
python -m fbarchive verify --days 14

python -m fbarchive status                       # per-page overview
python -m fbarchive export --format jsonl --out posts.jsonl
python -m fbarchive export --format csv --out posts.csv --since 2026-11-01
python -m fbarchive reparse                      # re-derive posts from stored raw JSON
```

Or with Docker: `cp pages.example.csv pages.csv`, put the cookie export at
`./cookies.txt`, then `docker compose up -d --build` (see `docker-compose.yml`).

Every flag has a default; the important ones:

| flag | default | |
| --- | --- | --- |
| `--max-posts` | 60 | posts per page per run (an incremental run stops far earlier) |
| `--stop-after-known` | 4 | already-archived posts in a row that mean "caught up" |
| `--refresh-window` | 3d | posts younger than this get engagement snapshots |
| `--since` | – | never go older than this date |
| `--backfill` | off | ignore "caught up" (history crawl) |
| `--comments` | permalink | `off` / `feed` (only what the timeline shows) / `permalink` |
| `--top-comments` | 3 | non-page comments kept per post |
| `--no-commenter-names` | off | drop names/ids of commenters other than the page |
| `--media` | images | `off` / `images` / `all` (+ videos via yt-dlp) |
| `--screenshots` | off | screenshot each post page when opened |
| `--page-delay` / `--scroll-delay` | 20-60 / 2.5-5 s | politeness |
| `--debug` | off | dump every payload + screenshots to `<data>/debug/` |

Environment: `FBARCHIVE_DATA_DIR`, `FBARCHIVE_PAGES`, `FBARCHIVE_COOKIES`,
`FBARCHIVE_INTERVAL`, `FBARCHIVE_PROXY`, `FBARCHIVE_CHROMIUM`, `FBARCHIVE_HEADLESS`,
`FBARCHIVE_LOCALE` (hu-HU), `FBARCHIVE_TIMEZONE` (Europe/Budapest).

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
| `comments` | the minimal selection: all comments by the page itself, the comment each page reply answers, the first 3 others ("most relevant"); edits kept in `text_history_json` |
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
stopping when caught up; the login redirect when logged out. Known gaps: video
**view counts** are not in the timeline data (Facebook shows them only on the
video's page), and an album's photos beyond the first few are not fetched.

## When Facebook changes something

It will. Symptoms: posts with empty text/stats, or `posts_new` stuck at 0 while
the page is clearly active. Run one page with `--debug`, look at (or share) the
dumped `debug/<page>/<time>/*.html` / `*-graphql-*.txt` payloads, adjust
`extract.py` (tests in `tests/test_extract.py` show the expected shapes), and run
`python -m fbarchive reparse` to re-read what was already archived.

## Notes on law and ethics

Scraping is against Facebook's terms of service, whatever the purpose; weigh that
and the account risk. Posts of public pages of elected officials are the point of
the archive; comments are written by private people, so they are kept to the
minimum the archive needs, and `--no-commenter-names` stores none of their
identities (GDPR data minimisation). The archive contains personal data either way
— keep the data directory access-controlled.

## Tests

```bash
pip install pytest
python -m pytest            # from this directory
```

The unit tests run on synthetic payloads shaped like facebook.com's
(`tests/fbfake.py`). `tests/test_integration.py` drives a real headless Chromium
against a mock facebook.com (`tests/mockfb.py`: embedded JSON, infinite-scroll
GraphQL with streamed and deferred parts, permalinks, images, a login redirect)
through first crawl, incremental re-crawl, edit detection, deletion detection,
comment selection, media download and export. Set `FBARCHIVE_CHROMIUM` if
Playwright's own browser is not installed.
