"""Turn the JSON Facebook's web app receives into posts, comments and page facts.

There is no official API for reading public page timelines (the Graph API's
"Page Public Content Access" needs an app review nobody gets for this), so the
archiver reads what facebook.com's own front end (Comet/Relay) is sent:

* the page's **HTML**, whose ``<script type="application/json">`` blocks carry
  the first stories of the timeline, the profile header, and so on;
* every ``/api/graphql/`` **response** triggered by scrolling — newline-
  delimited JSON whose first object is the query result and whose later objects
  are ``@defer``/``@stream`` patches (``{"path": [...], "data": {...}}``) to be
  merged into it.

Facebook reshapes these documents constantly, so nothing here hard-codes a path
like ``data.node.timeline_list_feed_units.edges[0].node.comet_sections…``.
Instead it works the way Relay itself does, by *node identity*:

* every dict whose ``id`` is a story id (base64 of ``S:_I…`` → ``"UzpfS…"``) or
  whose ``__typename`` is ``Story`` is a *fragment* of that story, wherever it
  sits; all fragments of one id are read together;
* likewise comments (``"Y29tbWVudDo…"`` = base64 ``comment:…``) and the page's
  own ``User``/``Page`` node;
* fields are then looked up by *key* within the story's fragments, never
  descending into a different story (a shared post) or into a comment.

A story found inside no other story is a timeline post; one found inside another
story is what that post shares. Whatever the field extraction misses is not
lost: the raw fragments are stored with every content version, and
``fbarchive reparse`` re-runs this module over them.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import itertools
import json
import logging
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator
from urllib.parse import parse_qs, unquote, urlparse

logger = logging.getLogger(__name__)

STORY_ID_PREFIX = "UzpfS"           # base64("S:_I")
COMMENT_ID_PREFIX = "Y29tbWVudDo"   # base64("comment:")

# The stable ids of Facebook's reaction types.
REACTIONS = {
    "1635855486666999": "like",
    "1678524932434102": "love",
    "613557422527858": "care",
    "115940658764963": "haha",
    "478547315650144": "wow",
    "908563459236466": "sad",
    "444813342392137": "angry",
}

MEDIA_TYPES = {"Photo", "Video", "GenericAttachmentMedia", "Sticker",
               "ExternalPhoto", "AnimatedImageVideo"}
IMAGE_KEYS = ("photo_image", "viewer_image", "massive_image", "image",
              "large_share_image", "image_high_res", "preferred_thumbnail",
              "thumbnailImage", "thumbnail_image", "previewImage", "photo")
VIDEO_URL_KEYS = ("browser_native_hd_url", "playable_url_quality_hd",
                  "browser_native_sd_url", "playable_url", "hd_src", "sd_src")
INTERNAL_HOSTS = ("facebook.com", "fbcdn.net", "fb.com", "fbsbx.com",
                  "messenger.com", "facebook.net")

_SCRIPT_RE = re.compile(
    r"<script\b[^>]*\btype=\"application/json\"[^>]*>(.*?)</script>", re.S | re.I)
_HASHTAG_RE = re.compile(r"(?<![\w&#])#(\w[\w-]*)", re.UNICODE)
_URL_RE = re.compile(r"https?://[^\s<>\"'“”‘’)\]]+", re.I)


# --- payload parsing --------------------------------------------------------

def parse_html_payloads(html: str) -> list:
    """The JSON blocks embedded in a facebook.com HTML document."""
    out = []
    for m in _SCRIPT_RE.finditer(html or ""):
        body = m.group(1).strip()
        if not body or body[0] not in "[{":
            continue
        try:
            out.append(json.loads(body))
        except json.JSONDecodeError:
            continue
    return out


def parse_graphql_body(text: str) -> list:
    """An ``/api/graphql/`` response body → its JSON objects, with the
    ``@defer``/``@stream`` patches merged into the main result where they fit."""
    text = (text or "").lstrip()
    if text.startswith("for (;;);"):
        text = text[len("for (;;);"):]
    objs = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line[0] not in "[{":
            continue
        try:
            objs.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    if not objs:
        try:
            objs = [json.loads(text)]
        except json.JSONDecodeError:
            return []
    return assemble_incremental(objs)


def assemble_incremental(objs: list) -> list:
    base = None
    out = []
    for o in objs:
        if isinstance(o, dict) and "path" in o and "data" in o and base is not None:
            if not _apply_patch(base.get("data"), o["path"], o["data"]):
                out.append(o)          # still walked on its own
            continue
        if base is None and isinstance(o, dict) and isinstance(o.get("data"), dict):
            base = o
        out.append(o)
    return out


def _apply_patch(root, path, data) -> bool:
    if not isinstance(path, list) or not path or root is None:
        return False
    node = root
    for step in path[:-1]:
        if isinstance(node, dict) and isinstance(step, str) and step in node:
            node = node[step]
        elif isinstance(node, list) and isinstance(step, int) and 0 <= step < len(node):
            node = node[step]
        else:
            return False
    last = path[-1]
    if isinstance(node, list) and isinstance(last, int) and last >= 0:
        while len(node) <= last:
            node.append(None)
        if isinstance(node[last], dict) and isinstance(data, dict):
            deep_merge(node[last], data)
        else:
            node[last] = data
        return True
    if isinstance(node, dict) and isinstance(last, str):
        if isinstance(node.get(last), dict) and isinstance(data, dict):
            deep_merge(node[last], data)
        else:
            node[last] = data
        return True
    return False


def deep_merge(dst: dict, src: dict) -> dict:
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            deep_merge(dst[k], v)
        elif v is not None or k not in dst:
            dst[k] = v
    return dst


def graphql_errors(objs: Iterable) -> list[str]:
    """Error messages in GraphQL responses (rate limits show up here)."""
    msgs = []
    for o in objs:
        if isinstance(o, dict):
            errs = o.get("errors")
            if isinstance(o.get("error"), (int, str)) and o.get("errorSummary"):
                msgs.append(f"{o.get('errorSummary')}: {o.get('errorDescription', '')}")
            if isinstance(errs, list):
                for e in errs:
                    if isinstance(e, dict):
                        msgs.append(str(e.get("message") or e.get("summary") or e))
    return msgs


def timeline_page_info(objs: Iterable) -> tuple[bool, str | None]:
    """``(has_next_page, end_cursor)`` of the timeline connection in a timeline
    query's response. Facebook sends it last, as a ``$defer`` patch onto
    ``node.timeline_list_feed_units``; only that connection is read, never the
    comment lists inside the stories (which have a ``page_info`` of their own)."""
    found: dict | None = None

    def walk(o: Any, depth: int) -> None:
        nonlocal found
        if depth > 8 or not isinstance(o, dict):
            return
        conn = o.get("timeline_list_feed_units")
        if isinstance(conn, dict) and isinstance(conn.get("page_info"), dict):
            found = conn["page_info"]
        path, data = o.get("path"), o.get("data")
        if (isinstance(path, list) and path and path[-1] == "timeline_list_feed_units"
                and isinstance(data, dict) and isinstance(data.get("page_info"), dict)):
            found = data["page_info"]
        for k, v in o.items():
            if k not in ("edges", "timeline_list_feed_units"):
                walk(v, depth + 1)

    for o in objs:
        walk(o, 0)
    if not found:
        return False, None
    cursor = found.get("end_cursor")
    return bool(found.get("has_next_page")) and bool(cursor), cursor or None


# --- node identity ----------------------------------------------------------

def is_story(d: Any) -> bool:
    if not isinstance(d, dict):
        return False
    i = d.get("id")
    if not isinstance(i, str):
        return False
    return i.startswith(STORY_ID_PREFIX) or d.get("__typename") == "Story"


def is_comment(d: Any) -> bool:
    if not isinstance(d, dict):
        return False
    i = d.get("id")
    if not isinstance(i, str):
        return False
    return i.startswith(COMMENT_ID_PREFIX) or d.get("__typename") == "Comment"


def _b64(s: str) -> str | None:
    try:
        return base64.b64decode(s + "=" * (-len(s) % 4)).decode("utf-8", "replace")
    except (ValueError, UnicodeDecodeError):
        return None


def post_id_from_story_id(story_id: str) -> str | None:
    """``"UzpfSTEwMDA…"`` = base64(``S:_I<actor>:<post>[:<more>]``) → ``<post>``."""
    decoded = _b64(story_id or "")
    if not decoded or not decoded.startswith("S:"):
        return None
    parts = [p for p in decoded.split(":") if p.isdigit()]
    return parts[1] if len(parts) >= 2 else (parts[0] if parts else None)


def comment_post_id(comment_id: str) -> str | None:
    """``"Y29tbWVudDo…"`` = base64(``comment:<post>_<comment>``) → ``<post>``."""
    decoded = _b64(comment_id or "")
    if not decoded or not decoded.startswith("comment:") or "_" not in decoded:
        return None
    return decoded[len("comment:"):].split("_")[0] or None


def comment_fbid_from_id(comment_id: str) -> str | None:
    """``"Y29tbWVudDo…"`` = base64(``comment:<post>_<comment>``) → ``<comment>``."""
    decoded = _b64(comment_id or "")
    if not decoded or not decoded.startswith("comment:"):
        return None
    tail = decoded[len("comment:"):]
    return tail.split("_")[-1] or None


# --- the collector -----------------------------------------------------------

@dataclass
class Collector:
    """Indexes every story / comment / profile node in a set of payloads."""
    story_frags: dict = field(default_factory=lambda: defaultdict(list))
    story_order: dict = field(default_factory=dict)
    story_nested_in: dict = field(default_factory=lambda: defaultdict(set))
    story_toplevel: set = field(default_factory=set)
    comment_frags: dict = field(default_factory=lambda: defaultdict(list))
    comment_order: dict = field(default_factory=dict)
    comment_story: dict = field(default_factory=dict)
    comment_parent: dict = field(default_factory=dict)
    node_frags: dict = field(default_factory=lambda: defaultdict(list))
    owner_hints: Counter = field(default_factory=Counter)
    texts: list = field(default_factory=list)
    story_updated: dict = field(default_factory=dict)   # sid -> seq of its latest fragment
    seq: Any = None                                    # itertools.count, shareable
    _n: int = 0

    def __post_init__(self):
        if self.seq is None:
            self.seq = itertools.count(1)

    def add(self, obj: Any) -> None:
        stack: list[tuple[Any, str | None, str | None]] = [(obj, None, None)]
        while stack:
            o, story, comment = stack.pop()
            if isinstance(o, dict):
                if is_story(o):
                    sid = o["id"]
                    if story != sid:          # outermost fragment of this story here
                        self.story_frags[sid].append(o)
                        self.story_updated[sid] = next(self.seq)
                        if sid not in self.story_order:
                            self._n += 1
                            self.story_order[sid] = self._n
                        if story is None and comment is None:
                            self.story_toplevel.add(sid)
                        elif story is not None:
                            self.story_nested_in[sid].add(story)
                    story = sid
                elif is_comment(o):
                    cid = o["id"]
                    if comment != cid:
                        self.comment_frags[cid].append(o)
                        if cid not in self.comment_order:
                            self._n += 1
                            self.comment_order[cid] = self._n
                        if story is not None:
                            self.comment_story.setdefault(cid, story)
                        if comment is not None:
                            self.comment_parent.setdefault(cid, comment)
                    comment = cid
                else:
                    typename = o.get("__typename")
                    nid = o.get("id")
                    if isinstance(nid, str) and typename in ("User", "Page"):
                        self.node_frags[nid].append(o)
                    for key in ("profile_owner", "owning_profile"):
                        v = o.get(key)
                        if isinstance(v, dict) and isinstance(v.get("id"), str):
                            self.owner_hints[v["id"]] += 1
                    pc = o.get("profile_social_context")
                    if isinstance(pc, dict):
                        self.texts.extend(_texts_in(pc))
                for v in reversed(list(o.values())):
                    if isinstance(v, (dict, list)):
                        stack.append((v, story, comment))
            elif isinstance(o, list):
                for v in reversed(o):
                    if isinstance(v, (dict, list)):
                        stack.append((v, story, comment))

    def add_all(self, objs: Iterable) -> None:
        for o in objs:
            self.add(o)

    def toplevel_stories(self) -> list[str]:
        """Story ids that appeared outside every other story, in page order."""
        return sorted(self.story_toplevel, key=lambda s: self.story_order.get(s, 0))


def _texts_in(obj: Any) -> list[str]:
    out = []
    stack = [obj]
    while stack:
        o = stack.pop()
        if isinstance(o, dict):
            t = o.get("text")
            if isinstance(t, str):
                out.append(t)
            stack.extend(v for v in o.values() if isinstance(v, (dict, list)))
        elif isinstance(o, list):
            stack.extend(v for v in o if isinstance(v, (dict, list)))
    return out


def _walk_scoped(frags: list, own_id: str, *, nested: list | None = None,
                 stop_comments: bool = True, stop_stories: bool = True) -> Iterator[dict]:
    """Every dict inside ``frags`` (pre-order), not descending into another story
    or a comment. Ids of skipped stories are appended to ``nested`` together with
    the key they hung under."""
    seen: set[int] = set()
    stack: list[tuple[Any, str]] = [(f, "") for f in reversed(frags)]
    while stack:
        o, key = stack.pop()
        if id(o) in seen:
            continue
        seen.add(id(o))
        if isinstance(o, dict):
            yield o
            children = [(v, k) for k, v in o.items() if isinstance(v, (dict, list))]
        else:
            children = [(v, key) for v in o if isinstance(v, (dict, list))]
        for v, k in reversed(children):
            if isinstance(v, dict):
                if stop_stories and is_story(v) and v["id"] != own_id:
                    if nested is not None:
                        nested.append((k, v["id"]))
                    continue
                if stop_comments and is_comment(v) and v["id"] != own_id:
                    continue
            stack.append((v, k))


class _Scope:
    """Field lookup within one node's fragments, own-id dicts first."""

    def __init__(self, frags: list, own_id: str, **kw):
        self.nested: list[tuple[str, str]] = []
        self.dicts = list(_walk_scoped(frags, own_id, nested=self.nested, **kw))
        self.own = [d for d in self.dicts if d.get("id") == own_id]

    def first(self, key: str, pred=lambda v: v is not None, own_first: bool = True,
              own_only: bool = False):
        if own_first or own_only:
            for d in self.own:
                v = d.get(key)
                if key in d and pred(v):
                    return v
        if own_only:
            return None
        for d in self.dicts:
            v = d.get(key)
            if key in d and pred(v):
                return v
        return None

    def all(self, key: str, pred=lambda v: v is not None) -> list:
        return [d[key] for d in self.dicts if key in d and pred(d[key])]


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _count(v) -> int | None:
    """``123`` / ``{"count": 123}`` / ``"1,2K"``-ish → int."""
    if _is_int(v):
        return v
    if isinstance(v, dict):
        for k in ("count", "total_count"):
            if _is_int(v.get(k)):
                return v[k]
        if isinstance(v.get("count_reduced"), str):
            return parse_count(v["count_reduced"])
    if isinstance(v, str):
        return parse_count(v)
    return None


_SUFFIX = {"k": 1e3, "e": 1e3, "ezer": 1e3, "m": 1e6, "millió": 1e6, "mio": 1e6,
           "b": 1e9, "mrd": 1e9}


def parse_count(text: str | None) -> int | None:
    """``"1,2 E"`` / ``"12K"`` / ``"3.4M"`` / ``"1 234"`` / ``"12 345 követő"`` → int."""
    if not text:
        return None
    m = re.search(r"(\d[\d\s  .,]*)\s*([A-Za-zÀ-ž]+)?", text)
    if not m:
        return None
    num, suffix = m.group(1).strip(), (m.group(2) or "").lower()
    mult = _SUFFIX.get(suffix, 1)
    num = re.sub(r"[\s  ]", "", num)
    if mult > 1:
        num = num.replace(",", ".")
        try:
            return int(round(float(num) * mult))
        except ValueError:
            return None
    # no multiplier: separators are thousands separators
    digits = re.sub(r"[.,]", "", num)
    return int(digits) if digits.isdigit() else None


def _text(v) -> str | None:
    if isinstance(v, str):
        return v
    if isinstance(v, dict) and isinstance(v.get("text"), str):
        return v["text"]
    return None


def decode_fb_link(url: str) -> str:
    """Unwrap ``l.facebook.com/l.php?u=…`` redirects; drop the ``fbclid`` tag."""
    try:
        u = urlparse(url)
    except ValueError:
        return url
    host = (u.hostname or "").lower()
    if host.endswith("facebook.com") and u.path.startswith(("/l.php", "/flx/warn")):
        target = parse_qs(u.query).get("u")
        if target:
            return decode_fb_link(unquote(target[0]))
    if "fbclid=" in (u.query or ""):
        q = "&".join(p for p in u.query.split("&") if not p.startswith("fbclid="))
        url = u._replace(query=q).geturl()
    return url


def is_external(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    return not any(host == h or host.endswith("." + h) for h in INTERNAL_HOSTS)


def utf16_slice(text: str, offset: int, length: int) -> str:
    """Facebook's entity ranges count UTF-16 code units (JavaScript strings)."""
    b = text.encode("utf-16-le")
    return b[offset * 2:(offset + length) * 2].decode("utf-16-le", "replace")


def _actor(d: dict) -> dict:
    return {k: d.get(k) for k in ("id", "name", "url", "__typename")
            if d.get(k) is not None}


# --- media ---------------------------------------------------------------------

def _image_candidates(d: dict) -> list[dict]:
    out = []
    for key in IMAGE_KEYS:
        v = d.get(key)
        if isinstance(v, dict):
            if isinstance(v.get("image"), dict):      # preferred_thumbnail.image
                v = v["image"]
            uri = v.get("uri") or v.get("url")
            if isinstance(uri, str) and uri.startswith("http"):
                out.append({"uri": uri, "width": v.get("width"), "height": v.get("height"),
                            "key": key})
    return out


def is_media(d: dict) -> bool:
    if d.get("__typename") in MEDIA_TYPES:
        return True
    return any(k in d for k in ("photo_image", "playable_url", "browser_native_sd_url",
                                "viewer_image"))


def normalize_media(d: dict) -> dict:
    typename = d.get("__typename") or ""
    is_video = typename in ("Video", "AnimatedImageVideo") or any(
        d.get(k) for k in VIDEO_URL_KEYS)
    imgs = _image_candidates(d)
    best = max(imgs, key=lambda i: (i["width"] or 0) * (i["height"] or 0), default=None)
    m: dict[str, Any] = {
        "kind": "video" if is_video else {"Photo": "photo", "": "photo", "Sticker": "sticker",
                                           "GenericAttachmentMedia": "link_image",
                                           "ExternalPhoto": "link_image"}.get(typename, typename.lower()),
        "fb_id": str(d["id"]) if d.get("id") is not None else None,
        "typename": typename or None,
        "image_url": best["uri"] if best else None,
        "width": (best or {}).get("width") or d.get("width") or d.get("original_width"),
        "height": (best or {}).get("height") or d.get("height") or d.get("original_height"),
        "alt_text": _text(d.get("accessibility_caption")) or _text(d.get("alt_text")),
        "page_url": d.get("url") or d.get("permalink_url"),
    }
    if is_video:
        for key in VIDEO_URL_KEYS:
            if isinstance(d.get(key), str) and d[key].startswith("http"):
                m["video_url"] = d[key]
                break
        dur = d.get("length_in_second")
        if dur is None and _is_int(d.get("playable_duration_in_ms")):
            dur = d["playable_duration_in_ms"] / 1000
        m["duration_s"] = dur
        m["views"] = _count(d.get("video_view_count")) or _count(d.get("play_count"))
        m["title"] = _text(d.get("title")) or _text(d.get("name"))
        m["is_live"] = bool(d.get("is_live_streaming") or d.get("broadcast_status") == "LIVE")
        m["has_dash"] = bool(d.get("dash_manifest") or d.get("dash_manifest_url")
                             or d.get("videoDeliveryLegacyFields"))
    return {k: v for k, v in m.items() if v is not None}


def _media_key(m: dict) -> str:
    if m.get("fb_id"):
        return m["fb_id"]
    url = m.get("image_url") or m.get("video_url") or ""
    path = urlparse(url).path
    return "u" + hashlib.sha1(path.encode()).hexdigest()[:16]


# --- stories --------------------------------------------------------------------

def _message(scope: _Scope) -> dict | None:
    # own-id fragments first (comet_sections.content.story.message and friends),
    # then anywhere in the story that is not a nested story or a comment
    return scope.first("message", lambda v: isinstance(v, dict) and isinstance(v.get("text"), str))


def _ranges(msg: dict | None) -> tuple[list, list, list]:
    """(mentions, hashtags, links) out of a message's entity ranges."""
    mentions, tags, links = [], [], []
    if not msg:
        return mentions, tags, links
    text = msg.get("text") or ""
    for r in msg.get("ranges") or []:
        if not isinstance(r, dict):
            continue
        ent = r.get("entity") or {}
        tn = ent.get("__typename") or ""
        off, ln = r.get("offset"), r.get("length")
        span = utf16_slice(text, off, ln) if _is_int(off) and _is_int(ln) else None
        url = ent.get("external_url") or ent.get("url")
        profile_like = tn in ("User", "Page", "Group", "Event")
        if tn == "Hashtag":
            tags.append((span or ent.get("name") or "").lstrip("#"))
        elif not profile_like and url and (tn == "ExternalUrl" or is_external(decode_fb_link(url))):
            links.append(decode_fb_link(url))
        elif profile_like or ent.get("id"):
            mentions.append({"id": ent.get("id"), "name": ent.get("name") or span,
                             "url": ent.get("url"), "type": tn or None, "text": span})
    return mentions, [t for t in tags if t], links


def _feedback(scope: _Scope) -> dict:
    reactions = None
    for key in ("reaction_count", "reactors", "reactions"):
        reactions = scope.first(key, lambda v: _count(v) is not None, own_first=False)
        if reactions is not None:
            reactions = _count(reactions)
            break
    if reactions is None:
        reactions = parse_count(scope.first("i18n_reaction_count", lambda v: isinstance(v, str),
                                            own_first=False))
    breakdown: dict[str, int] = {}
    tr = scope.first("top_reactions", lambda v: isinstance(v, dict) and isinstance(v.get("edges"), list),
                     own_first=False)
    for edge in (tr or {}).get("edges", []):
        if not isinstance(edge, dict):
            continue
        node = edge.get("node") or {}
        rid = str(node.get("id") or node.get("reaction_type") or "")
        name = REACTIONS.get(rid) or (node.get("reaction_type") or node.get("localized_name") or rid).lower()
        cnt = _count(edge.get("reaction_count")) or _count(edge.get("i18n_reaction_count"))
        if name and cnt is not None:
            breakdown[name] = cnt
    comments = None
    for d in scope.dicts:
        for key in ("comment_rendering_instance", "comment_rendering_instance_for_feed_location"):
            v = d.get(key)
            if isinstance(v, dict) and isinstance(v.get("comments"), dict) and \
                    _is_int(v["comments"].get("total_count")):
                comments = v["comments"]["total_count"]
                break
        if comments is not None:
            break
        for key in ("total_comment_count", "comment_count"):
            if key in d and _count(d[key]) is not None:
                comments = _count(d[key])
                break
        if comments is not None:
            break
    if comments is None:
        comments = scope.first("comments", lambda v: isinstance(v, dict) and _is_int(v.get("total_count")),
                               own_first=False)
        comments = comments["total_count"] if comments else None
    shares = scope.first("share_count", lambda v: _count(v) is not None, own_first=False)
    shares = _count(shares) if shares is not None else parse_count(
        scope.first("i18n_share_count", lambda v: isinstance(v, str), own_first=False))
    views = None
    for key in ("video_view_count", "play_count", "post_view_count", "view_count"):
        v = scope.first(key, lambda x: _count(x) is not None, own_first=False)
        if v is not None:
            views = _count(v)
            break
    out = {"reactions": reactions, "reaction_breakdown": breakdown or None,
           "comments": comments, "shares": shares, "views": views}
    return out


def _attachments(scope: _Scope, story_id: str) -> tuple[list, list, list]:
    """(attachment summaries, media items, link cards)."""
    # The same attachments list appears in several fragments, each with a different
    # subset of fields (one has the style renderer, a lazily loaded one the link
    # target…): merge them position by position.
    lists = scope.all("attachments", lambda v: isinstance(v, list) and v)
    atts: list = []
    for lst in lists:
        for i, a in enumerate(lst):
            if not isinstance(a, dict):
                continue
            if i >= len(atts):
                atts.append({})
            deep_merge(atts[i], copy.deepcopy(a))
    summaries, media, cards = [], [], []
    seen_media: dict[str, dict] = {}

    def add_media(d: dict, position: int):
        m = normalize_media(d)
        if not (m.get("image_url") or m.get("video_url") or m.get("fb_id")):
            return
        key = _media_key(m)
        if key in seen_media:
            for k, v in m.items():
                seen_media[key].setdefault(k, v)
            return
        m["key"], m["position"] = key, position
        seen_media[key] = m
        media.append(m)

    for idx, att in enumerate(atts):
        if not isinstance(att, dict):
            continue
        sub = _Scope([att], story_id)
        styles = att.get("styles") or att.get("style_type_renderer") or {}
        style = styles.get("__typename") if isinstance(styles, dict) else None
        if not style and isinstance(att.get("style_list"), list) and att["style_list"]:
            style = att["style_list"][0]
        total = sub.first("all_subattachments", lambda v: isinstance(v, dict) and _is_int(v.get("count")))
        summary = {"style": style, "media_total": total["count"] if total else None}
        target = sub.first("target", lambda v: isinstance(v, dict) and v.get("__typename"))
        if target:
            t = {k: target.get(k) for k in ("__typename", "id", "name", "url", "external_url",
                                            "day_time_sentence", "is_canceled", "start_timestamp")
                 if target.get(k) not in (None, "")}
            if len(t) > 1:
                summary["target"] = t
        for d in sub.dicts:
            if is_media(d):
                add_media(d, len(media))
        url = None
        for d in sub.dicts:
            wl = d.get("web_link")
            if isinstance(wl, dict) and isinstance(wl.get("url"), str):
                url = wl["url"]
                break
            if isinstance(d.get("external_url"), str):
                url = d["external_url"]
                break
        if url is None:
            target = att.get("target") or {}
            if isinstance(target, dict) and isinstance(target.get("url"), str) and \
                    is_external(decode_fb_link(target["url"])):
                url = target["url"]
        if url:
            url = decode_fb_link(url)
        if url and not is_external(url):
            url = None                  # a photo/video page, not a link preview
        if url:
            card = {
                "url": url,
                "title": _text(sub.first("title_with_entities", lambda v: _text(v) is not None))
                or _text(sub.first("title", lambda v: _text(v) is not None)),
                "description": _text(sub.first("description", lambda v: _text(v) is not None)),
                "source": _text(sub.first("source", lambda v: _text(v) is not None)),
            }
            img = sub.first("media", lambda v: isinstance(v, dict) and bool(_image_candidates(v)))
            if img:
                card["image_url"] = max(_image_candidates(img),
                                        key=lambda i: (i["width"] or 0) * (i["height"] or 0))["uri"]
            cards.append({k: v for k, v in card.items() if v})
            summary["link"] = url
        summaries.append({k: v for k, v in summary.items() if v is not None})
    # media outside the attachments list (some video layouts)
    for d in scope.dicts:
        if is_media(d) and d.get("id") != story_id:
            add_media(d, len(media))
    return summaries, media, cards


def _links(scope: _Scope, text: str | None, extra: list[str]) -> list[str]:
    found: list[str] = list(extra)
    for u in _URL_RE.findall(text or ""):
        found.append(u.rstrip(".,;:!?"))
    for d in scope.dicts:
        for key in ("external_url", "link"):
            v = d.get(key)
            if isinstance(v, str) and v.startswith("http"):
                found.append(v)
        # a plain "url" is almost always facebook-internal (profiles, permalinks,
        # photo pages); only take it when it is an l.facebook.com redirect
        v = d.get("url")
        if isinstance(v, str) and v.startswith("http") and decode_fb_link(v) != v.split("&fbclid=")[0]:
            found.append(v)
        wl = d.get("web_link")
        if isinstance(wl, dict) and isinstance(wl.get("url"), str):
            found.append(decode_fb_link(wl["url"]))
    out, seen = [], set()
    for u in found:
        u = decode_fb_link(u)
        if is_external(u) and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def extract_story(col: Collector, sid: str, *, depth: int = 0) -> dict:
    """One story's fields, normalised. Missing fields are simply absent/None."""
    frags = col.story_frags.get(sid, [])
    scope = _Scope(frags, sid)
    post_id = scope.first("post_id", lambda v: isinstance(v, (str, int)) and str(v).isdigit())
    post_id = str(post_id) if post_id is not None else post_id_from_story_id(sid)
    created = scope.first("creation_time", _is_int) or scope.first("publish_time", _is_int)
    url = (scope.first("wwwURL", lambda v: isinstance(v, str))
           or scope.first("url", lambda v: isinstance(v, str) and "facebook.com" in v
                          and any(p in v for p in ("/posts/", "/videos/", "/photos/", "/reel/",
                                                   "permalink.php", "story.php", "/watch/",
                                                   "/photo", "/events/", "fbid=")))
           or scope.first("permalink_url", lambda v: isinstance(v, str)))
    msg = _message(scope)
    text = msg.get("text") if msg else None
    actors = scope.first("actors", lambda v: isinstance(v, list) and v and isinstance(v[0], dict))
    actors = [_actor(a) for a in (actors or []) if isinstance(a, dict)]
    mentions, tags, range_links = _ranges(msg)
    for t in _HASHTAG_RE.findall(text or ""):
        if t not in tags:
            tags.append(t)
    privacy = scope.first("privacy_scope", lambda v: isinstance(v, dict) and _text(v.get("description")))
    title = scope.first("title", lambda v: isinstance(v, dict) and _text(v) is not None,
                        own_only=True)
    place = scope.first("explicit_place", lambda v: isinstance(v, dict) and v.get("name")) or \
        scope.first("place", lambda v: isinstance(v, dict) and v.get("name"))
    with_tags = scope.first("with_tags", lambda v: isinstance(v, dict) and isinstance(v.get("nodes"), list))
    tagged = [_actor(n) for n in (with_tags or {}).get("nodes", []) if isinstance(n, dict)]
    edits = scope.first("edit_history", lambda v: isinstance(v, dict) and _is_int(v.get("count")))
    summaries, media, cards = _attachments(scope, sid)
    links = _links(scope, text, range_links + [c["url"] for c in cards])
    shared = None
    if depth == 0:
        for key, nid in scope.nested:
            if nid == sid or key not in ("attached_story", "shared_story", "original_story"):
                continue
            inner = extract_story(col, nid, depth=depth + 1)
            shared = {k: inner.get(k) for k in ("story_id", "post_id", "url", "created_ts",
                                                "text", "actors", "media", "link_cards")
                      if inner.get(k)}
            shared["via"] = key
            break
    story = {
        "story_id": sid,
        "post_id": post_id,
        "post_key": post_id or sid,
        "url": url,
        "created_ts": created,
        "text": text,
        "actors": actors,
        "title": _text(title),
        "privacy": _text(privacy.get("description")) if privacy else None,
        "mentions": mentions,
        "hashtags": tags,
        "links": links,
        "link_cards": cards,
        "attachments": summaries,
        "media": media,
        "place": {k: place.get(k) for k in ("id", "name", "url") if place.get(k)} if place else None,
        "tagged": tagged,
        "edit_count": edits["count"] if edits else None,
        "feedback_id": (scope.first("feedback", lambda v: isinstance(v, dict) and isinstance(v.get("id"), str))
                        or {}).get("id"),
        "shared": shared,
        "stats": _feedback(scope),
    }
    return story


def is_substantive(story: dict) -> bool:
    """Not a bare reference: it has a date, text, media or a link."""
    return bool(story.get("created_ts") or story.get("text") or story.get("media")
                or story.get("link_cards") or story.get("shared"))


def content_hash(story: dict) -> str:
    """What makes two sightings of a post the *same version*: the text, the
    media (by id — CDN URLs are re-signed all the time), the links and what it
    shares. Engagement counts and URLs are deliberately left out."""
    basis = {
        "text": (story.get("text") or "").strip(),
        "media": sorted(m.get("key") or "" for m in story.get("media") or []),
        "links": sorted(story.get("links") or []),
        "shared": (story.get("shared") or {}).get("post_id") or (story.get("shared") or {}).get("story_id"),
    }
    return hashlib.sha256(json.dumps(basis, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def raw_fragments(col: Collector, sid: str) -> list:
    """The outermost fragments of a story as received — what ``post_raw`` keeps."""
    return col.story_frags.get(sid, [])


# --- comments ---------------------------------------------------------------------

def extract_comment(col: Collector, cid: str) -> dict:
    frags = col.comment_frags.get(cid, [])
    scope = _Scope(frags, cid)
    body = scope.first("body", lambda v: _text(v) is not None) or \
        scope.first("preferred_body", lambda v: _text(v) is not None)
    text = _text(body)
    author = scope.first("author", lambda v: isinstance(v, dict) and v.get("id"))
    created = scope.first("created_time", _is_int)
    legacy = scope.first("legacy_fbid", lambda v: isinstance(v, (str, int)))
    parent = scope.first("comment_parent", lambda v: isinstance(v, dict) and v.get("id"))
    depth = scope.first("depth", _is_int)
    if parent:
        parent_id = parent["id"]
    elif depth == 0 or any("comment_parent" in d for d in scope.own):
        # Facebook says top-level (depth 0 / "comment_parent": null). Do not infer
        # from nesting: a reply embeds its parent as {"id": …} under comment_parent,
        # which would make the parent look like a child of its own reply.
        parent_id = None
    else:
        parent_id = col.comment_parent.get(cid)
    reactions = None
    for key in ("reactors", "reaction_count", "feedback"):
        for d in scope.dicts:
            v = d.get(key)
            if key == "feedback" and isinstance(v, dict):
                v = v.get("reactors") or v.get("reaction_count")
            c = _count(v) if v is not None else None
            if c is not None:
                reactions = c
                break
        if reactions is not None:
            break
    _, _, range_links = _ranges(body if isinstance(body, dict) else None)
    links = _links(scope, text, range_links)
    images = []
    for d in scope.dicts:
        if is_media(d):
            m = normalize_media(d)
            if m.get("image_url"):
                images.append(m["image_url"])
    is_op = scope.first("is_author_original_poster", lambda v: isinstance(v, bool))
    return {
        "comment_id": cid,
        "legacy_fbid": str(legacy) if legacy is not None else comment_fbid_from_id(cid),
        "parent_id": parent_id,
        "author": _actor(author) if author else None,
        "is_original_poster": is_op,
        "created_ts": created,
        "text": text,
        "links": links,
        "images": images,
        "reactions": reactions,
        "depth": depth if depth is not None else (1 if parent_id else 0),
        "url": scope.first("url", lambda v: isinstance(v, str) and "comment_id" in v),
        "story_id": col.comment_story.get(cid),
    }


def comment_raw(col: Collector, cid: str) -> dict:
    """The comment's own fields with replies and nested stories cut off — enough
    to re-parse it later without keeping whole comment threads."""
    merged: dict = {}
    for f in col.comment_frags.get(cid, []):
        for d in _walk_scoped([f], cid):
            if d.get("id") == cid:
                deep_merge(merged, _prune(d, cid))
    return merged


def _prune(d: dict, own_id: str, depth: int = 0) -> Any:
    if depth > 12:
        return None
    if isinstance(d, dict):
        if (is_comment(d) or is_story(d)) and d.get("id") != own_id:
            return {"id": d["id"]}
        return {k: _prune(v, own_id, depth + 1) for k, v in d.items()
                if k not in ("replies_connection", "replies_fields", "comment_rendering_instance")}
    if isinstance(d, list):
        return [_prune(v, own_id, depth + 1) for v in d]
    return d


# --- the page itself ------------------------------------------------------------------

_FOLLOWERS_RE = re.compile(
    r"(\d[\d\s  .,]*\s*(?:[KkMmEe]|ezer|millió|Mrd)?)\s+(?:followers|follower|követő|követője|követőt)",
    re.I)
_LIKES_RE = re.compile(
    r"(\d[\d\s  .,]*\s*(?:[KkMmEe]|ezer|millió|Mrd)?)\s+(?:likes|like|kedvelés|kedvelő|ember kedveli)",
    re.I)


def resolve_page_id(col: Collector, url: str, story_actor_ids: list[str] | None = None) -> str | None:
    """The numeric id of the page being archived."""
    q = parse_qs(urlparse(url).query)
    if q.get("id") and q["id"][0].isdigit():
        return q["id"][0]
    parts = [p for p in urlparse(url).path.split("/") if p]
    if len(parts) >= 3 and parts[0] == "people" and parts[2].isdigit():
        return parts[2]
    actors = Counter(story_actor_ids or [])
    for oid, _ in col.owner_hints.most_common():
        if not actors or oid in actors:
            return oid
    if actors:
        return actors.most_common(1)[0][0]
    return col.owner_hints.most_common(1)[0][0] if col.owner_hints else None


def extract_page(col: Collector, page_id: str | None) -> dict:
    info: dict[str, Any] = {"fb_id": page_id}
    frags = col.node_frags.get(page_id or "", [])
    if frags:
        scope = _Scope(frags, page_id or "")
        info["name"] = scope.first("name", lambda v: isinstance(v, str) and v)
        info["url"] = scope.first("url", lambda v: isinstance(v, str) and v.startswith("http"))
        info["verified"] = scope.first("is_verified", lambda v: isinstance(v, bool))
        if info["verified"] is None:
            info["verified"] = scope.first("is_verified_page", lambda v: isinstance(v, bool))
        for key in ("profilePicLarge", "profile_picture_for_sticky_bar", "profilePic160",
                    "profile_picture", "profilePicture", "profilePic"):
            v = scope.first(key, lambda x: isinstance(x, dict) and isinstance(x.get("uri"), str))
            if v:
                info["profile_pic_url"] = v["uri"]
                break
        cover = scope.first("cover_photo", lambda v: isinstance(v, dict))
        if cover:
            imgs = [c for d in _walk_scoped([cover], "") for c in _image_candidates(d)]
            if imgs:
                info["cover_photo_url"] = imgs[0]["uri"]
        fc = scope.first("follower_count", lambda v: _count(v) is not None, own_first=False)
        if fc is not None:
            info["followers"] = _count(fc)
        cat = scope.first("category_name", lambda v: isinstance(v, str)) or \
            scope.first("page_category_name", lambda v: isinstance(v, str))
        info["category"] = cat
        delegate = scope.first("delegate_page", lambda v: isinstance(v, dict) and v.get("id"))
        info["delegate_page_id"] = delegate["id"] if delegate else None
        info["raw"] = [_prune_page(f) for f in frags[:20]]
    for t in col.texts:
        m = _FOLLOWERS_RE.search(t)
        if m and not info.get("followers_text"):
            info["followers_text"] = t
            if info.get("followers") is None:
                info["followers"] = parse_count(m.group(1))
        m = _LIKES_RE.search(t)
        if m and not info.get("likes_text"):
            info["likes_text"] = t
            info["likes"] = parse_count(m.group(1))
    return {k: v for k, v in info.items() if v is not None}


def _prune_page(d: Any, depth: int = 0) -> Any:
    if depth > 8:
        return None
    if isinstance(d, dict):
        if is_story(d) or is_comment(d):
            return {"id": d["id"]}
        return {k: _prune_page(v, depth + 1) for k, v in d.items()
                if k not in ("timeline_list_feed_units", "timeline_feed_units")}
    if isinstance(d, list):
        return [_prune_page(v, depth + 1) for v in d[:50]]
    return d
