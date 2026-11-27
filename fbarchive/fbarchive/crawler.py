"""One crawl of one page, and a run over every page in the CSV.

Per page:

1. open the page, read the HTML's embedded JSON, then scroll; every
   ``/api/graphql/`` response the timeline fetches is parsed;
2. each timeline post is stored as soon as its response has settled (one scroll
   later, so ``@defer`` parts have arrived): new posts, new *versions* of edited
   posts, and a stats snapshot of posts still in the refresh window;
3. stop when caught up (``stop_after_known`` already-archived posts in a row
   that are older than the refresh window), at ``--since``, at ``--max-posts``,
   or when scrolling stops bringing anything new;
4. visit the permalink of new posts (and once more a day later) to collect the
   page's own comments and a few top comments;
5. download the images those posts show while their CDN links are still valid.

A run walks the pages least-recently-crawled first, with a random pause between
them, and stops at once — leaving the remaining pages for next time — if
Facebook asks for a login, a checkpoint, or says the account is rate limited.
"""

from __future__ import annotations

import itertools
import json
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import extract as X
from .browser import (BLOCK_PATTERNS, BrowserSession, Capture, LoginRequired, PageUnavailable,
                      TemporarilyBlocked, check_landing, check_logged_in, dismiss_overlays, is_payload,
                      page_unavailable, scroll, tab)
from .config import CrawlConfig, Paths
from .media import download_pending, download_videos
from .pages import page_handle
from .store import Store

logger = logging.getLogger(__name__)

REBUILD_EVERY = 10          # scrolls between collector rebuilds (bounds memory on deep crawls)


@dataclass
class PageResult:
    status: str = "ok"
    stop_reason: str = ""
    scrolls: int = 0
    posts_seen: int = 0
    posts_new: int = 0
    posts_changed: int = 0
    comments_new: int = 0
    permalinks: int = 0
    media_downloaded: int = 0
    error: str | None = None
    page_id: str | None = None
    page_name: str | None = None


@dataclass
class _StopState:
    consecutive_known: int = 0
    older_streak: int = 0
    stored: int = 0
    reason: str = ""


@dataclass
class _Visit:
    """Payloads of one page visit, with the bookkeeping to process them in order."""
    log: list = field(default_factory=list)          # [(scroll_idx, obj)]
    col: X.Collector = field(default_factory=X.Collector)
    processed: dict = field(default_factory=dict)    # story id -> collector seq when stored
    seen: set = field(default_factory=set)           # top-level story ids seen (survives rebuilds)
    fresh: set = field(default_factory=set)          # stored as new / new version in this visit
    errors: list = field(default_factory=list)
    seq: object = field(default_factory=lambda: itertools.count(1))

    def __post_init__(self):
        self.col = X.Collector(seq=self.seq)

    def updated_since_stored(self) -> list[str]:
        """Stored stories that received more fragments afterwards — Facebook
        lazy-loads parts of a post (e.g. a link preview's target) only when it
        scrolls into view, so they can arrive a response or two later."""
        return [s for s in self.col.toplevel_stories()
                if s in self.processed and self.col.story_updated.get(s, 0) > self.processed[s]]

    def newly_seen(self) -> int:
        new = set(self.col.toplevel_stories()) - self.seen
        self.seen |= new
        return len(new)

    def add(self, idx: int, objs: list) -> None:
        for o in objs:
            self.log.append((idx, o))
            self.col.add(o)
        self.errors.extend(X.graphql_errors(objs))

    def rebuild(self, keep_from: int) -> None:
        self.log = [(i, o) for i, o in self.log if i >= keep_from]
        self.col = X.Collector(seq=self.seq)
        for _, o in self.log:
            self.col.add(o)
        for sid in self.processed:            # re-adding is not an update
            if sid in self.col.story_updated:
                self.processed[sid] = self.col.story_updated[sid]


class Crawler:
    def __init__(self, session: BrowserSession, store: Store, paths: Paths, cfg: CrawlConfig):
        self.session = session
        self.store = store
        self.paths = paths
        self.cfg = cfg

    # --- public -----------------------------------------------------------------

    def crawl_page(self, page_row, run_id: int | None = None) -> PageResult:
        url = page_row["page_url"]
        res = PageResult()
        crawl_id = self.store.start_crawl(run_id, url)
        started = datetime.now(timezone.utc).isoformat()
        try:
            self._crawl(page_row, res)
        except (LoginRequired, TemporarilyBlocked) as e:
            res.status, res.error = "blocked", f"{type(e).__name__}: {e}"
            self.store.update_page(url, last_crawled_at=started, last_error=res.error)
            self._finish(crawl_id, res)
            raise
        except PageUnavailable as e:
            res.status, res.error = "unavailable", str(e)
        except Exception as e:                       # noqa: BLE001 — next page still runs
            logger.exception("%s: crawl failed", url)
            res.status, res.error = "error", f"{type(e).__name__}: {e}"
        fields = dict(last_crawled_at=started, status=res.status, last_error=res.error)
        if page_row["first_crawled_at"] is None:
            fields["first_crawled_at"] = started
        if res.status == "ok":
            fields["last_success_at"] = started
        self.store.update_page(url, **fields)
        self._finish(crawl_id, res)
        return res

    # --- internals ---------------------------------------------------------------

    def _finish(self, crawl_id: int, res: PageResult) -> None:
        self.store.finish_crawl(
            crawl_id, status=res.status, stop_reason=res.stop_reason, scrolls=res.scrolls,
            posts_seen=res.posts_seen, posts_new=res.posts_new, posts_changed=res.posts_changed,
            comments_new=res.comments_new, permalinks=res.permalinks,
            media_downloaded=res.media_downloaded, error=res.error)

    def _debug_dir(self, url: str) -> Path | None:
        if not self.cfg.debug:
            return None
        d = self.paths.debug / page_handle(url) / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _open(self, page, url: str, cap: Capture, visit: _Visit, debug: Path | None, tag: str):
        resp = page.goto(url, wait_until="domcontentloaded")
        check_landing(page, url)
        check_logged_in(self.session, page, url)
        html = ""
        try:
            html = resp.text() if resp is not None else page.content()
        except Exception:                            # noqa: BLE001
            html = page.content()
        visit.add(0, X.parse_html_payloads(html))
        self.session.pause(self.cfg.settle_delay, page)
        dismiss_overlays(page)
        if debug:
            (debug / f"{tag}.html").write_text(html)
            page.screenshot(path=str(debug / f"{tag}-0.png"))
        self._drain(cap, visit, 0, debug, tag)
        return html

    def _drain(self, cap: Capture, visit: _Visit, idx: int, debug: Path | None, tag: str) -> int:
        n = 0
        for i, (rurl, _rtype, body) in enumerate(cap.drain()):
            objs = X.parse_graphql_body(body)
            if debug:
                (debug / f"{tag}-graphql-{idx:03d}-{i:02d}.txt").write_text(body)
            visit.add(idx, objs)
            n += len(objs)
        for msg in visit.errors:
            if BLOCK_PATTERNS.search(msg) or "rate limit" in msg.lower():
                raise TemporarilyBlocked(msg)
        if visit.errors:
            logger.debug("graphql errors: %s", visit.errors[:3])
            visit.errors.clear()
        return n

    def _page_ids(self, page_row, visit: _Visit, url: str) -> tuple[str | None, set[str]]:
        actor_ids = []
        for sid in visit.col.toplevel_stories():
            actors = X.extract_story(visit.col, sid).get("actors") or []
            if actors and actors[0].get("id"):
                actor_ids.append(actors[0]["id"])
        pid = page_row["fb_id"] or X.resolve_page_id(visit.col, url, actor_ids)
        ids = {i for i in (pid, page_row["delegate_page_id"]) if i}
        return pid, ids

    def _crawl(self, page_row, res: PageResult) -> None:
        url = page_row["page_url"]
        cfg = self.cfg
        known = self.store.known_posts(url)
        now = time.time()
        stop = _StopState()
        debug = self._debug_dir(url)
        visit = _Visit()
        with tab(self.session) as page:
            cap = Capture(page, is_payload)
            html = self._open(page, url, cap, visit, debug, "timeline")
            page_id, page_ids = self._page_ids(page_row, visit, url)
            info = X.extract_page(visit.col, page_id)
            if not info.get("followers_text"):
                m = X._FOLLOWERS_RE.search(html or "")
                if m:
                    info["followers_text"] = m.group(0)
                    info["followers"] = X.parse_count(m.group(1))
            if not visit.col.story_frags and not info.get("name") and page_unavailable(page):
                raise PageUnavailable(f"{url}: page not available")
            res.page_id, res.page_name = page_id, info.get("name")
            if info.get("delegate_page_id"):
                page_ids.add(info["delegate_page_id"])
            self.store.add_page_snapshot(url, info)
            for kind in ("profile_pic", "cover_photo"):
                if info.get(f"{kind}_url"):
                    self.store.add_profile_media(url, kind, info[f"{kind}_url"])
            self.store.update_page(url, fb_id=page_id or page_row["fb_id"],
                                   delegate_page_id=info.get("delegate_page_id") or page_row["delegate_page_id"],
                                   name=info.get("name") or page_row["name"])
            self.store.commit()

            visit.newly_seen()
            idle = 0
            for idx in range(1, cfg.max_scrolls + 1):
                settled = [s for s in visit.col.toplevel_stories() if s not in visit.processed]
                scroll(page)
                self.session.pause(cfg.scroll_delay, page)
                res.scrolls = idx
                self._drain(cap, visit, idx, debug, "timeline")
                if debug and idx % 5 == 0:
                    page.screenshot(path=str(debug / f"timeline-{idx:03d}.png"))
                # "idle" = this scroll brought no timeline post we had not seen; other
                # GraphQL traffic (notifications, presence…) does not count
                idle = 0 if visit.newly_seen() else idle + 1
                self._process(visit, settled, url, known, page_ids, now, stop, res)
                self._refresh(visit, url, page_ids, res)
                if stop.reason:
                    break
                if idle >= cfg.max_idle_scrolls:
                    stop.reason = "end_of_timeline"
                    break
                if idx % REBUILD_EVERY == 0:
                    visit.rebuild(keep_from=idx - 1)
            else:
                stop.reason = "max_scrolls"
            # whatever is left once scrolling has stopped
            if not stop.reason or stop.reason in ("max_scrolls", "end_of_timeline"):
                self._drain(cap, visit, res.scrolls + 1, debug, "timeline")
                rest = [s for s in visit.col.toplevel_stories() if s not in visit.processed]
                self._process(visit, rest, url, known, page_ids, now, stop, res)
            self._refresh(visit, url, page_ids, res)
            res.stop_reason = stop.reason
            self.store.commit()
            cap.close()

            if cfg.comments == "permalink":
                self._permalinks(page, url, page_ids, res, debug)

        if cfg.media != "off":
            res.media_downloaded += download_pending(self.store, self.session.fetch,
                                                     self.paths.media, page_url=url)
        if cfg.media == "all":
            res.media_downloaded += download_videos(
                self.store, self.session.current_cookies(), self.paths.videos, self.session.fetch,
                page_url=url, max_mb=cfg.video_max_mb)
        self.store.commit()
        logger.info("%s: %d posts seen, %d new, %d changed, %d comments, %d files (%s)",
                    url, res.posts_seen, res.posts_new, res.posts_changed, res.comments_new,
                    res.media_downloaded, res.stop_reason)

    def _process(self, visit: _Visit, sids: list[str], url: str, known: dict, page_ids: set[str],
                 now: float, stop: _StopState, res: PageResult) -> int:
        """Store the given top-level stories (in page order) and update the stop
        state. Returns how many were stored."""
        cfg = self.cfg
        stored = 0
        for sid in sids:
            if sid in visit.processed:
                continue
            visit.processed[sid] = visit.col.story_updated.get(sid, 0)
            story = X.extract_story(visit.col, sid)
            if not X.is_substantive(story):
                continue
            key = story["post_key"]
            created = story.get("created_ts") or known.get(key)
            if cfg.since and created and created < cfg.since.timestamp():
                stop.older_streak += 1
                if stop.older_streak >= 2:          # 1 may be an old pinned post
                    stop.reason = "since"
                    break
                continue
            stop.older_streak = 0
            status = self.store.upsert_post(url, story, X.raw_fragments(visit.col, sid),
                                            source="timeline", page_ids=page_ids)
            res.posts_seen += 1
            stored += 1
            if status in ("new", "changed"):
                visit.fresh.add(sid)
            if status == "new":
                res.posts_new += 1
            elif status == "changed":
                res.posts_changed += 1
                logger.info("%s: post %s was edited (new version)", url, key)
            if cfg.comments in ("feed", "permalink"):
                res.comments_new += self._save_comments(visit.col, key, sid, page_ids)
            # --- stop decisions ---
            if key in known:
                if created and created < now - cfg.refresh_window_s:
                    stop.consecutive_known += 1
            else:
                stop.consecutive_known = 0
            stop.stored += 1
            if not cfg.backfill and known and stop.consecutive_known >= cfg.stop_after_known:
                stop.reason = "caught_up"
                break
            if stop.stored >= cfg.max_posts:
                stop.reason = "max_posts"
                break
        self.store.commit()
        return stored

    def _refresh(self, visit: _Visit, url: str, page_ids: set[str], res: PageResult) -> None:
        """Re-store posts whose late-arriving fragments made them more complete
        (no effect on the stop logic; an enriched sighting is not a new version)."""
        for sid in visit.updated_since_stored():
            visit.processed[sid] = visit.col.story_updated.get(sid, 0)
            story = X.extract_story(visit.col, sid)
            if not X.is_substantive(story):
                continue
            # the raw copy is worth keeping again only for a post first stored in
            # this visit (its first raw lacked these parts) — not on every re-sighting
            status = self.store.upsert_post(url, story, X.raw_fragments(visit.col, sid),
                                            source="timeline", page_ids=page_ids,
                                            force_raw=sid in visit.fresh)
            if status == "changed":
                visit.fresh.add(sid)
                res.posts_changed += 1
            if self.cfg.comments in ("feed", "permalink"):
                res.comments_new += self._save_comments(visit.col, story["post_key"], sid, page_ids)
        self.store.commit()

    def _save_comments(self, col: X.Collector, post_key: str, sid: str | None,
                       page_ids: set[str], *, permalink: bool = False) -> int:
        cids = sorted(col.comment_frags, key=lambda c: col.comment_order.get(c, 0))
        comments, raws = [], {}
        for cid in cids:
            owner = col.comment_story.get(cid)
            if owner != sid and not (permalink and owner is None):
                continue
            c = X.extract_comment(col, cid)
            if not (c.get("text") or c.get("author")):
                continue
            comments.append(c)
            raws[cid] = X.comment_raw(col, cid)
        if not comments:
            return 0
        return self.store.save_comments(post_key, comments, raws, page_ids=page_ids,
                                        top_n=self.cfg.top_comments,
                                        keep_names=self.cfg.commenter_names,
                                        author_replies=self.cfg.author_replies)

    def _permalinks(self, page, url: str, page_ids: set[str], res: PageResult,
                    debug: Path | None) -> None:
        cfg = self.cfg
        todo = self.store.posts_needing_comments(url, time.time(), cfg.comment_recheck_after_s,
                                                 cfg.max_permalinks)
        for row in todo:
            self.session.pause(cfg.permalink_delay, page)
            self._visit_permalink(page, url, row, page_ids, res, debug, comments=True)
            self.store.mark_comments_fetched(row["post_key"])
            self.store.commit()

    def _visit_permalink(self, page, url: str, row, page_ids: set[str], res: PageResult,
                         debug: Path | None, *, comments: bool) -> str:
        """Open one archived post's own page: refresh it (a fuller copy than the
        timeline's, stored raw on the first visit), read its comments, notice if it
        is gone. Returns ``ok`` / ``unavailable`` / ``failed``."""
        visit = _Visit()
        cap = Capture(page, is_payload)
        tag = f"post-{row['post_key']}"
        try:
            self._open(page, row["url"], cap, visit, debug, tag)
            for i in range(2 if comments else 0):       # let the comment list load
                scroll(page)
                self.session.pause(self.cfg.settle_delay, page)
                self._drain(cap, visit, i + 1, debug, tag)
        except (LoginRequired, TemporarilyBlocked):
            raise
        except Exception as e:                          # noqa: BLE001
            logger.warning("%s: permalink %s failed: %s", url, row["url"], e)
            return "failed"
        finally:
            cap.close()
        res.permalinks += 1
        sid = self._match_story(visit.col, row)
        if sid is None and page_unavailable(page):
            logger.info("%s: post %s is no longer available (deleted or hidden)",
                        url, row["post_key"])
            self.store.mark_post_availability(row["post_key"], available=False)
            return "unavailable"
        if sid:
            story = X.extract_story(visit.col, sid)
            if X.is_substantive(story):
                story["post_key"] = row["post_key"]       # keep the key it was archived under
                first = row["comments_fetch_count"] == 0
                status = self.store.upsert_post(url, story, X.raw_fragments(visit.col, sid),
                                                source="permalink", page_ids=page_ids,
                                                force_raw=first and comments)
                if status == "changed":
                    res.posts_changed += 1
                    logger.info("%s: post %s was edited (new version)", url, row["post_key"])
            self.store.mark_post_availability(row["post_key"], available=True)
        if comments:
            res.comments_new += self._save_comments(visit.col, row["post_key"], sid, page_ids,
                                                    permalink=True)
        if self.cfg.screenshots:
            shot = self.paths.screenshots / row["post_key"]
            shot.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(shot / (datetime.now(timezone.utc)
                                             .strftime("%Y%m%dT%H%M%SZ") + ".png")))
        return "ok"

    def verify_page(self, page_row, *, days: float, limit: int, run_id: int | None = None) -> PageResult:
        """Re-open recent archived posts one by one to notice deletions and silent
        edits the timeline crawl would miss (an edited post the timeline no longer
        reaches, a post taken down). Sets ``posts.unavailable_at`` / clears it."""
        url = page_row["page_url"]
        res = PageResult(stop_reason="verify")
        crawl_id = self.store.start_crawl(run_id, url)
        page_ids = {i for i in (page_row["fb_id"], page_row["delegate_page_id"]) if i}
        rows = self.store.posts_to_verify(url, since_ts=time.time() - days * 86400, limit=limit)
        try:
            with tab(self.session) as page:
                for i, row in enumerate(rows):
                    if i:
                        self.session.pause(self.cfg.permalink_delay, page)
                    outcome = self._visit_permalink(page, url, row, page_ids, res, None,
                                                    comments=False)
                    if outcome != "failed":
                        self.store.mark_verified(row["post_key"])
                    if outcome == "unavailable":
                        res.posts_changed += 1
                    res.posts_seen += 1
                    self.store.commit()
        except (LoginRequired, TemporarilyBlocked) as e:
            res.status, res.error = "blocked", f"{type(e).__name__}: {e}"
            self._finish(crawl_id, res)
            raise
        self._finish(crawl_id, res)
        return res

    @staticmethod
    def _match_story(col: X.Collector, row) -> str | None:
        """The permalink page's story for the archived post."""
        for sid in col.toplevel_stories():
            if sid == row["story_id"]:
                return sid
        for sid in col.toplevel_stories():
            s = X.extract_story(col, sid)
            if s.get("post_id") and s["post_id"] == row["post_id"]:
                return sid
        tops = col.toplevel_stories()
        return tops[0] if len(tops) == 1 else None


def result_dict(res: PageResult) -> dict:
    return asdict(res)


def result_json(res: PageResult) -> str:
    return json.dumps(asdict(res), ensure_ascii=False)
