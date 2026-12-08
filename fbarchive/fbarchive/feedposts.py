"""Posts read straight from the Page Plugin feed's markup: the backfill's way.

The daily crawl only *finds* posts in the plugin feed (:mod:`fbarchive.plugin`)
and opens each new one's own page for the full post and its first comments,
~1.2 loads a post. The backfill — reaching back months, ~100k posts — cannot
afford that, so it stores each post as the feed shows it: five posts a load.

The feed's classic HTML carries most of a post: its full text (the part behind
"Továbbiak" is in the markup, only hidden), photos (``photo.php?fbid=`` links:
the photo ids the full read keys media by too), link previews, a shared post
(its author, time, text and photos), a video's thumbnail, and the like, comment
and share counts. The numeric post id — the archive's ``post_key`` — is not in
the markup but in the response's ``jsmods``: each post's like button is set up
with ``"S:_I<page id>:<post id>:<post id>"`` and the DOM id of its element
(checked live 2026-12-08 against the archive: same ids, the page id is the
page's ``fb_id``, the like count is exactly the full read's ``like`` count).

What it lacks, against a post's own page: reactions by type (only likes — kept
as ``{"like": n}``, the total left unknown), the page's own comments, mentions'
ids, and the Relay JSON (the post's markup is kept raw instead, so
:mod:`fbarchive.reparse` can re-read it). Stored posts say ``"read_from":
"plugin_feed"`` in their normalised JSON; a later full read of one replaces
that reading instead of counting as an edit (:meth:`Store.upsert_post`).
"""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlparse

from . import extract as X
from .plugin import _absolute, _json
from .store import FEED_READ

READ_FROM = FEED_READ
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param",
         "source", "track", "wbr"}
_BLOCK = {"p", "div", "li", "ul", "ol", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6"}
_LIKE_ARG = re.compile(r"^S:_I(\d+):(\d+)")
_PHOTO_PATH = re.compile(r"/photos/(?:[^/]+/)*?(\d{6,})")
_VIDEO_PATH = re.compile(r"/(?:reel|videos|watch/\?v=)/?(?:[^/]+/)*?(\d{6,})")


class Node:
    __slots__ = ("tag", "attrs", "children", "parent", "start", "end")

    def __init__(self, tag: str, attrs: dict, parent: "Node | None", start: int):
        self.tag, self.attrs, self.parent, self.start = tag, attrs, parent, start
        self.children: list = []
        self.end = start

    @property
    def classes(self) -> set[str]:
        return set((self.attrs.get("class") or "").split())

    def has_class(self, *names: str) -> bool:
        c = self.classes
        return any(n in c for n in names)

    def iter(self):
        for ch in self.children:
            if isinstance(ch, Node):
                yield ch
                yield from ch.iter()

    def find(self, pred) -> "Node | None":
        return next((n for n in self.iter() if pred(n)), None)

    def find_all(self, pred) -> list["Node"]:
        return [n for n in self.iter() if pred(n)]

    def inside(self, other: "Node") -> bool:
        n = self.parent
        while n is not None:
            if n is other:
                return True
            n = n.parent
        return False

    def plain(self) -> str:
        out = []
        for ch in self.children:
            out.append(ch if isinstance(ch, str) else ch.plain())
        return "".join(out)


class _Tree(HTMLParser):
    """A small, forgiving DOM of the feed markup (end tags matched to the nearest
    open element of their name, as the feed parser in :mod:`fbarchive.plugin` does)."""

    def __init__(self, markup: str):
        super().__init__(convert_charrefs=True)
        self._lines = [0]
        for i, ch in enumerate(markup):
            if ch == "\n":
                self._lines.append(i + 1)
        self.root = Node("#root", {}, None, 0)
        self._open = [self.root]
        self.feed(markup)
        self.close()
        for n in self._open:
            n.end = len(markup)

    def _offset(self) -> int:
        line, col = self.getpos()
        return self._lines[line - 1] + col

    def handle_starttag(self, tag, attrs):
        node = Node(tag, {k: (v or "") for k, v in attrs}, self._open[-1], self._offset())
        self._open[-1].children.append(node)
        if tag in _VOID:
            node.end = node.start
        else:
            self._open.append(node)

    def handle_startendtag(self, tag, attrs):
        node = Node(tag, {k: (v or "") for k, v in attrs}, self._open[-1], self._offset())
        self._open[-1].children.append(node)

    def handle_endtag(self, tag):
        if tag in _VOID:
            return
        for i in range(len(self._open) - 1, 0, -1):
            if self._open[i].tag == tag:
                end = self._offset() + len(tag) + 3
                for n in self._open[i:]:
                    n.end = end
                del self._open[i:]
                break

    def handle_data(self, data):
        self._open[-1].children.append(data)


def _bare(name: str) -> str:
    """A jsmods module or element name without its ``@<hash>`` suffix."""
    return name.split("@", 1)[0]


def like_ids(j: dict) -> dict[str, tuple[str, str]]:
    """DOM id of each post's like button → ``(page id, post id)``, from the
    renderer response's ``jsmods``."""
    jsmods = j.get("jsmods") or {}
    elements = {}
    for e in jsmods.get("elements") or []:
        if isinstance(e, list) and len(e) >= 2 and isinstance(e[0], str) and isinstance(e[1], str):
            # an element's name can carry its resource's hash ("__elem_…_O/@e8d2…", seen
            # 2026-12-08), which the like button's reference to it does not
            elements[_bare(e[0])] = e[1]
    out = {}
    for req in jsmods.get("require") or []:
        if not (isinstance(req, list) and len(req) >= 4
                and _bare(str(req[0])) == "PluginFeedLikeButton"):
            continue
        args = req[3] if isinstance(req[3], list) else []
        m = _LIKE_ARG.match(str(args[0])) if args else None
        if not m:
            continue
        elem = None
        for a in args[1:]:
            if isinstance(a, dict) and isinstance(a.get("__m"), str):
                elem = a["__m"]
        if elem is None and isinstance(req[2], list) and req[2] and isinstance(req[2][0], str):
            elem = req[2][0]
        dom = elements.get(_bare(elem or ""))
        if dom:
            out[dom] = (m.group(1), m.group(2))
    return out


def _text(node: Node | None) -> str | None:
    """A text block as the author wrote it: paragraphs apart by a blank line,
    ``<br>`` a line break; the "..." / "Továbbiak" of a folded text left out
    (the folded part itself is in the markup, only hidden)."""
    if node is None:
        return None
    parts: list[str] = []

    def walk(n: Node) -> None:
        for ch in n.children:
            if isinstance(ch, str):
                parts.append(ch)
                continue
            if ch.has_class("text_exposed_hide", "see_more_link", "text_exposed_link"):
                continue
            if ch.tag == "br":
                parts.append("\n")
                continue
            block = ch.tag in _BLOCK
            if block:
                parts.append("\n\n")
            walk(ch)
            if block:
                parts.append("\n\n")

    walk(node)
    text = "".join(parts).replace("\xa0", " ")
    # the markup's own line breaks and indentation around <br>/<p> are not the author's
    text = re.sub(r"[ \t]*\n[ \t]*", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text or None


def _href(node: Node | None, base: str) -> str | None:
    h = node.attrs.get("href") if node is not None else None
    if not h or h.startswith(("#", "javascript:")):
        return None
    return urljoin(base, h)


def _enclosing_link(node: Node) -> Node | None:
    n = node.parent
    while n is not None and n.tag != "#root":
        if n.tag == "a" and n.attrs.get("href"):
            return n
        n = n.parent
    return None


def _profile(a: Node | None, base: str) -> dict | None:
    """``{"name", "url"}`` of a link to a page or profile (tracking query dropped,
    except a ``profile.php`` id)."""
    if a is None:
        return None
    url = _href(a, base)
    if not url:
        return None
    u = urlparse(url)
    q = parse_qs(u.query)
    url = u._replace(query=f"id={q['id'][0]}" if u.path.endswith("profile.php") and q.get("id")
                     else "", fragment="").geturl()
    name = (a.attrs.get("title") or a.plain() or "").strip() or None
    return {k: v for k, v in (("name", name), ("url", url)) if v}


def _photo(a: Node, base: str) -> dict | None:
    """A photo link (``photo.php?fbid=`` / ``/photos/…/<id>``) with its image."""
    url = _href(a, base)
    if not url:
        return None
    u = urlparse(url)
    fbid = (parse_qs(u.query).get("fbid") or [None])[0]
    if not fbid:
        m = _PHOTO_PATH.search(u.path)
        fbid = m.group(1) if m else None
    if not fbid:
        return None
    img = a.find(lambda n: n.tag == "img" and n.attrs.get("src"))
    if img is None:
        return None
    m = {"kind": "photo", "fb_id": fbid, "image_url": urljoin(base, img.attrs["src"]),
         "alt_text": img.attrs.get("aria-label") or img.attrs.get("alt") or None,
         "page_url": _absolute(url, base)}
    return {k: v for k, v in m.items() if v}


def _media(scope: Node, base: str, post_url: str | None, skip: Node | None = None) -> list[dict]:
    """The photos and video thumbnails under ``scope`` (outside ``skip``, the
    shared post's block), each once, keyed as the full read keys them."""
    out: list[dict] = []
    seen: set[str] = set()

    def add(m: dict | None) -> None:
        if not m:
            return
        key = m.get("fb_id") or X._media_key(m)
        if key in seen:
            return
        seen.add(key)
        out.append(dict(m, key=key, position=len(out)))

    for n in scope.iter():
        if skip is not None and (n is skip or n.inside(skip)):
            continue
        if n.tag == "a" and n.attrs.get("href"):
            add(_photo(n, base))
        elif n.tag == "video":
            box = n.parent
            img = box.find(lambda x: x.tag == "img" and x.attrs.get("src")) if box else None
            m = _VIDEO_PATH.search(urlparse(post_url or "").path + "/") if post_url else None
            v = {"kind": "video", "fb_id": m.group(1) if m else None,
                 "image_url": urljoin(base, img.attrs["src"]) if img is not None else None,
                 "page_url": post_url if m else None}
            add({k: val for k, val in v.items() if val})
    return out


def _cards(scope: Node, base: str, skip: Node | None = None) -> list[dict]:
    """Link previews: the attachment links that leave Facebook (``l.php?u=``)."""
    cards: list[dict] = []
    seen: set[str] = set()
    for a in scope.find_all(lambda n: n.tag == "a" and n.attrs.get("href")):
        if skip is not None and a.inside(skip):
            continue
        url = X.decode_fb_link(_href(a, base) or "")
        if not url or not X.is_external(url) or url in seen:
            continue
        box = a
        while box.parent is not None and not box.has_class("_6m2") and box.parent.tag != "#root":
            box = box.parent
        if not box.has_class("_6m2"):
            continue                    # a link in the text, not a preview
        seen.add(url)
        title = box.find(lambda n: n.has_class("_6m6"))
        desc = box.find(lambda n: n.has_class("_6m7"))
        source = box.find(lambda n: n.has_class("_6lz"))
        img = box.find(lambda n: n.tag == "img" and n.attrs.get("src"))
        card = {"url": url,
                "title": (title.plain().strip() if title is not None else None)
                or a.attrs.get("aria-label") or None,
                "description": desc.plain().strip() if desc is not None else None,
                "source": source.plain().strip() if source is not None else None,
                "image_url": urljoin(base, img.attrs["src"]) if img is not None else None}
        cards.append({k: v for k, v in card.items() if v})
    return cards


def _links(text_node: Node | None, text: str | None, cards: list[dict], base: str) -> list[str]:
    found = [c["url"] for c in cards]
    if text_node is not None:
        for a in text_node.find_all(lambda n: n.tag == "a" and n.attrs.get("href")):
            found.append(X.decode_fb_link(_href(a, base) or ""))
    for u in X._URL_RE.findall(text or ""):
        found.append(u.rstrip(".,;:!?"))
    out, seen = [], set()
    for u in found:
        if u and X.is_external(u) and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _mentions(text_node: Node | None, base: str) -> list[dict]:
    """Pages and profiles linked in the text (no ids: the markup has none)."""
    out = []
    for a in (text_node.find_all(lambda n: n.tag == "a" and n.attrs.get("href"))
              if text_node is not None else []):
        url = _href(a, base) or ""
        host = (urlparse(url).hostname or "").lower()
        path = urlparse(url).path
        if not (host == "facebook.com" or host.endswith(".facebook.com")):
            continue
        if path.startswith(("/hashtag/", "/l.php", "/photo", "/sharer")) or "/posts/" in path:
            continue
        p = _profile(a, base)
        if p and p.get("name"):
            out.append(p)
    return out


def _count(node: Node | None) -> int | None:
    """A footer count; the button without a number is a zero (Facebook leaves it out)."""
    if node is None:
        return None
    n = X.parse_count(node.plain())
    return 0 if n is None else n


def _stats(post: Node) -> dict:
    """The footer: like / comment / share counts (likes only — no other reaction)."""
    like = post.find(lambda n: n.has_class("embeddedLikeButton"))
    comment = share = None
    for a in post.find_all(lambda n: n.tag == "a" and n.has_class("_29bd")):
        if "/sharer" in (a.attrs.get("href") or ""):
            share = a
        elif comment is None:
            comment = a
    likes = _count(like)
    return {"reactions": None, "reaction_breakdown": {"like": likes} if likes is not None else None,
            "comments": _count(comment), "shares": _count(share), "views": None}


def _shared(block: Node, base: str) -> dict:
    """A post the post shares, from its block in the attachment."""
    abbr = block.find(lambda n: n.attrs.get("data-utime", "").isdigit())
    link = _enclosing_link(abbr) if abbr is not None else None
    url = _absolute(_href(link, base), base) if link is not None and _href(link, base) else None
    author = block.find(lambda n: n.has_class("fwb"))
    who = _profile(author.find(lambda n: n.tag == "a") if author is not None else None, base)
    text_node = block.find(lambda n: n.has_class("_5pco"))
    shared = {"url": url, "created_ts": int(abbr.attrs["data-utime"]) if abbr is not None else None,
              "text": _text(text_node), "actors": [who] if who else None,
              "media": _media(block, base, url) or None,
              "link_cards": _cards(block, base) or None, "via": "attached_story"}
    return {k: v for k, v in shared.items() if v}


def _post(node: Node, ids: dict[str, tuple[str, str]], base: str, markup: str) -> dict | None:
    abbr = node.find(lambda n: n.attrs.get("data-utime", "").isdigit())
    if abbr is None:
        return None
    link = _enclosing_link(abbr)
    url = _absolute(_href(link, base), base) if link is not None and _href(link, base) else None
    like = node.find(lambda n: n.has_class("embeddedLikeButton"))
    page_id, post_id = ids.get(like.attrs.get("id", "") if like is not None else "", (None, None))
    text_node = node.find(lambda n: n.has_class("userContent")
                          or n.attrs.get("data-testid") == "post_message")
    text = _text(text_node)
    # a shared post: an attachment block with a time of its own
    shared_block = None
    for att in node.find_all(lambda n: n.has_class("_3x-2")):
        inner = att.find(lambda n: n.attrs.get("data-utime", "").isdigit())
        if inner is not None and inner is not abbr:
            shared_block = att
            break
    shared = _shared(shared_block, base) if shared_block is not None else None
    media = _media(node, base, url, skip=shared_block)
    cards = _cards(node, base, skip=shared_block)
    pic = node.find(lambda n: n.tag == "a" and n.has_class("_5pb8"))
    name = node.find(lambda n: n.has_class("_2_79"))
    actor = _profile(pic, base) or {}
    if name is not None and name.plain().strip():
        actor["name"] = name.plain().strip()
    if page_id:
        actor = {"id": page_id, **actor}
    tags = []
    for t in X._HASHTAG_RE.findall(text or ""):
        if t not in tags:
            tags.append(t)
    return {
        "story_id": None,
        "post_id": post_id,
        "post_key": post_id,
        "url": url,
        "created_ts": int(abbr.attrs["data-utime"]),
        "text": text,
        "actors": [actor] if actor else [],
        "title": None,
        "privacy": None,
        "mentions": _mentions(text_node, base),
        "hashtags": tags,
        "links": _links(text_node, text, cards, base),
        "link_cards": cards,
        "attachments": [],
        "media": media,
        "place": None,
        "tagged": [],
        "edit_count": None,
        "feedback_id": None,
        "shared": shared,
        "stats": _stats(node),
        "read_from": READ_FROM,
        "_raw_html": markup[node.start:node.end],
    }


def parse_feed_posts(text: str, base: str = "https://www.facebook.com/") -> list[dict]:
    """The posts of one renderer response, newest first, as story dicts in the
    shape :func:`fbarchive.extract.extract_story` gives (see the module doc for
    what is missing). A post whose id the response does not give has
    ``post_key`` None (the caller opens its page instead). Each carries its own
    markup in ``_raw_html`` (for ``post_raw``; not part of the normalised post)."""
    j = _json(text)
    markup = ((((j.get("payload") or {}).get("content") or {}).get("markup") or {})
              .get("__html") or "")
    return posts_from_markup(markup, like_ids(j), base)


def posts_from_markup(markup: str, ids: dict[str, tuple[str, str]],
                      base: str = "https://www.facebook.com/") -> list[dict]:
    tree = _Tree(markup)
    feed = tree.root.find(lambda n: n.attrs.get("role") == "feed")
    if feed is None:
        return []
    out = []
    for ch in feed.children:
        if isinstance(ch, Node):
            p = _post(ch, ids, base, markup)
            if p is not None:
                out.append(p)
    return out


def raw_of(story: dict) -> dict:
    """What ``post_raw`` keeps of a post read from the feed: its markup and the
    ids the response's ``jsmods`` gave for it — enough to read it again."""
    actors = story.get("actors") or [{}]
    return {"plugin_feed": story.get("_raw_html") or "", "post_id": story.get("post_id"),
            "page_id": actors[0].get("id")}


def reparse_raw(raw: dict, base: str = "https://www.facebook.com/") -> dict | None:
    """A post read from the feed, read again from its kept markup."""
    html = raw.get("plugin_feed") if isinstance(raw, dict) else None
    if not html:
        return None
    wrapped = f'<div role="feed">{html}</div>'
    tree = _Tree(wrapped)
    like = tree.root.find(lambda n: n.has_class("embeddedLikeButton"))
    ids = {like.attrs.get("id", ""): (raw.get("page_id"), raw.get("post_id"))} if like is not None else {}
    posts = posts_from_markup(wrapped, ids, base)
    if not posts:
        return None
    story = posts[0]
    story["post_key"] = story["post_id"] = story["post_id"] or raw.get("post_id")
    return story


def story_for_store(story: dict) -> dict:
    """The story without its raw markup (which goes to ``post_raw``)."""
    return {k: v for k, v in story.items() if k != "_raw_html"}


def dumps(story: dict) -> str:                      # pragma: no cover — debugging aid
    return json.dumps(story_for_store(story), ensure_ascii=False, indent=2)
