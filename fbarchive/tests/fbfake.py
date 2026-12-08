"""Synthetic facebook.com payloads, shaped like the Comet/Relay documents the
web app receives (story fragments repeated at several depths under one id,
``comet_sections``, deferred feedback, streamed timeline edges, ``Comment``
nodes, the profile header). Used by the unit tests and by the mock server the
integration test drives a real browser against."""

from __future__ import annotations

import base64
import json
from urllib.parse import quote

PAGE_ID = "100064000000001"
DELEGATE_ID = "112233445566"
PAGE_NAME = "Teszt Képviselő"
VANITY = "tesztkepviselo"
# a second representative, co-author of a collaborative post with the first
PAGE_ID2 = "100064000000002"
PAGE_NAME2 = "Második Képviselő"
VANITY2 = "masodikkepviselo"


def b64(s: str) -> str:
    return base64.b64encode(s.encode()).decode()


def story_id(post_id: str, actor: str = PAGE_ID) -> str:
    return b64(f"S:_I{actor}:{post_id}:{post_id}")


def comment_node_id(post_id: str, cid: str) -> str:
    return b64(f"comment:{post_id}_{cid}")


def actor(base: str, id_: str = PAGE_ID, name: str = PAGE_NAME, vanity: str = VANITY) -> dict:
    return {"__typename": "User", "id": id_, "name": name, "url": f"{base}/{vanity}",
            "profile_picture": {"uri": f"{base}/img/avatar-{id_}.jpg"}}


def photo(base: str, pid: str, w: int = 960, h: int = 720, alt: str | None = None) -> dict:
    return {"__typename": "Photo", "id": pid,
            "image": {"uri": f"{base}/img/{pid}-small.jpg?sig=abc", "width": w // 4, "height": h // 4},
            "viewer_image": {"uri": f"{base}/img/{pid}.jpg?stp=dst&oh=sig1", "width": w, "height": h},
            "accessibility_caption": alt or f"Lehet, hogy kép erről: {pid}",
            "url": f"{base}/photo/?fbid={pid}"}


def comment(base: str, post_id: str, cid: str, text: str, author: dict, ts: int, *,
            op: bool = False, replies: list | None = None, reactions: int = 3,
            depth: int = 0) -> dict:
    node = {
        "__typename": "Comment", "id": comment_node_id(post_id, cid), "legacy_fbid": cid,
        "body": {"text": text, "ranges": []},
        "author": author, "created_time": ts, "depth": depth,
        "is_author_original_poster": op,
        "url": f"{base}/{VANITY}/posts/pfbid0{post_id}?comment_id={cid}",
        "feedback": {"id": b64(f"feedback:{post_id}_{cid}"),
                     "reactors": {"count_reduced": str(reactions)}},
    }
    if replies:
        node["feedback"]["replies_connection"] = {"edges": [{"node": r} for r in replies]}
    return node


def story(base: str, post_id: str, text: str | None, ts: int, *, photos: list | None = None,
          link: dict | None = None, shared: dict | None = None, comments: list | None = None,
          reactions: int = 120, shares: int = 7, comment_count: int = 15,
          mention: dict | None = None, defer_feedback: bool = False,
          video: dict | None = None, actors: list | None = None,
          owner: str = PAGE_ID, vanity: str = VANITY) -> dict:
    """``actors``: several for a collaborative post (Facebook lists every
    co-author, and titles it "A and 2 others"). ``owner``: whose timeline it is
    seen on — the story id differs per timeline, the post id does not."""
    sid = story_id(post_id, owner)
    url = f"{base}/{vanity}/posts/pfbid0{post_id}"
    acts = actors or [actor(base)]
    a = acts[0]
    attachments = []
    if photos and len(photos) == 1:
        attachments.append({"styles": {"__typename": "StoryAttachmentPhotoStyleRenderer",
                                       "attachment": {"media": photos[0]}}})
    elif photos:
        attachments.append({"styles": {"__typename": "StoryAttachmentAlbumStyleRenderer",
                                       "attachment": {"all_subattachments": {
                                           "count": len(photos) + 3,
                                           "nodes": [{"media": p} for p in photos]}}}})
    if link:
        wrapped = "https://l.facebook.com/l.php?u=" + quote(link["url"], safe="") + "&h=AT0xyz"
        attachments.append({
            "styles": {"__typename": "StoryAttachmentShareStyleRenderer", "attachment": {
                "title_with_entities": {"text": link["title"]},
                "description": {"text": link.get("description", "")},
                "source": {"text": link.get("source", "example.hu")},
                "media": {"__typename": "GenericAttachmentMedia",
                          "large_share_image": {"uri": f"{base}/img/linkimg-{post_id}.jpg",
                                                "width": 1200, "height": 630}},
                "story_attachment_link_renderer": {"attachment": {"web_link": {
                    "__typename": "ExternalWebLink", "url": wrapped}}}}},
            "target": {"__typename": "ExternalUrl", "external_url": link["url"]},
        })
    if video:
        attachments.append({"styles": {"__typename": "StoryAttachmentVideoStyleRenderer",
                                       "attachment": {"media": video}}})
    ranges = []
    if mention and text:
        # offsets in UTF-16 code units, as JavaScript counts them
        prefix = text[: text.index(mention["text"])]
        off = len(prefix.encode("utf-16-le")) // 2
        ranges.append({"offset": off, "length": len(mention["text"].encode("utf-16-le")) // 2,
                       "entity": {"__typename": "User", "id": mention["id"],
                                  "url": f"{base}/{mention['vanity']}"}})
    content_story = {
        "id": sid, "wwwURL": url, "actors": acts,
        "comet_sections": {"message": {
            "__typename": "CometFeedStoryDefaultMessageRenderingStrategy",
            "story": {"id": sid, "message": {"text": text, "ranges": ranges} if text is not None else None}}},
        "attachments": attachments,
    }
    if shared:
        content_story["attached_story"] = shared
    feedback = {
        "story": {"id": sid, "story_ufi_container": {"story": {"feedback_context": {
            "feedback_target_with_context": {"ufi_renderer": {"feedback": {
                "id": b64(f"feedback:{post_id}"),
                "comet_ufi_summary_and_actions_renderer": {"feedback": {
                    "reaction_count": {"count": reactions},
                    "i18n_reaction_count": str(reactions),
                    "top_reactions": {"edges": [
                        {"reaction_count": reactions - 20, "node": {"id": "1635855486666999",
                                                                    "localized_name": "Tetszik"}},
                        {"reaction_count": 20, "node": {"id": "444813342392137",
                                                        "localized_name": "Grrr"}}]},
                    "share_count": {"count": shares}, "i18n_share_count": str(shares),
                    "comments_count_summary_renderer": {"feedback": {"comment_rendering_instance": {
                        "comments": {"total_count": comment_count}}}},
                }}}}},
            "interesting_top_level_comments": [{"comment": c} for c in comments or []],
        }}}}
    }
    node = {
        "__typename": "Story", "id": sid, "post_id": post_id, "cache_id": f"-{post_id}",
        "feedback": {"id": b64(f"feedback:{post_id}")},
        "comet_sections": {
            "content": {"__typename": "CometFeedStoryDefaultContentStrategy", "story": content_story},
            "context_layout": {"story": {"id": sid, "comet_sections": {
                "metadata": [
                    {"__typename": "CometFeedStoryMinimizedTimestampStrategy",
                     "story": {"id": sid, "creation_time": ts, "url": url}},
                    {"__typename": "CometFeedStoryAudienceStrategy",
                     "story": {"id": sid, "privacy_scope": {"description": "Nyilvános"}}}],
                "title": {"story": {"id": sid, "actors": acts, **({"title": {
                    "text": f"{a['name']} and {len(acts) - 1} other{'s' if len(acts) > 2 else ''}",
                    "aggregated_ranges": [{"offset": len(a["name"]) + 5, "length": 7,
                                           "count": len(acts) - 1}]}} if len(acts) > 1 else {})}}}}},
        },
    }
    if not defer_feedback:
        node["comet_sections"]["feedback"] = feedback
    return node


def shared_story(base: str, post_id: str, text: str, ts: int) -> dict:
    other = actor(base, "100000000000777", "Másik Oldal", "masikoldal")
    sid = story_id(post_id, other["id"])
    return {"__typename": "Story", "id": sid, "post_id": post_id,
            "comet_sections": {"message": {"story": {"id": sid, "message": {"text": text}}}},
            "actors": [other], "creation_time": ts,
            "wwwURL": f"{base}/masikoldal/posts/pfbid0{post_id}"}


def deferred_feedback(base: str, post_id: str, reactions: int, shares: int, comments: int) -> dict:
    """The ``feedback`` section of a story, as a separate @defer patch."""
    sid = story_id(post_id)
    full = story(base, post_id, "x", 0, reactions=reactions, shares=shares, comment_count=comments)
    fb = full["comet_sections"]["feedback"]
    fb["story"]["id"] = sid
    return fb


def header_payload(base: str, followers_text: str = "12 E követő", *, page_id: str = PAGE_ID,
                   name: str = PAGE_NAME, vanity: str = VANITY,
                   delegate: str = DELEGATE_ID) -> dict:
    user = {
        "__typename": "User", "id": page_id, "name": name, "is_verified": True,
        "url": f"{base}/{vanity}",
        "profilePicLarge": {"uri": f"{base}/img/profile-large.jpg"},
        "cover_photo": {"photo": {"id": "999", "image": {"uri": f"{base}/img/cover.jpg",
                                                         "width": 1640, "height": 624}}},
        "profile_social_context": {"content": [{"text": {"text": followers_text}},
                                               {"text": {"text": "8,1 E kedvelés"}}]},
        "delegate_page": {"id": delegate, "category_name": "Politikus"},
        "category_name": "Politikus",
    }
    return {"require": [["ScheduledServerJS", "handle", None, [{"__bbox": {"require": [[
        "RelayPrefetchedStreamCache", "next", [], ["adp_ProfileCometHeaderQueryRelayPreloader_1", {
            "__bbox": {"complete": True, "result": {"data": {
                "user": {"__typename": "User", "id": page_id,
                         "profile_header_renderer": {"user": user}},
                "profile_owner": {"id": page_id}}}}}]]]}}]]]}


def timeline_html_payload(stories: list[dict], page_id: str = PAGE_ID) -> dict:
    return {"require": [["ScheduledServerJS", "handle", None, [{"__bbox": {"require": [[
        "RelayPrefetchedStreamCache", "next", [], ["adp_ProfileCometTimelineFeedQueryRelayPreloader_2", {
            "__bbox": {"complete": False, "result": {"data": {"node": {
                "__typename": "User", "id": page_id,
                "timeline_list_feed_units": {
                    "edges": [{"node": s, "cursor": f"c{i}"} for i, s in enumerate(stories)],
                    "page_info": {"has_next_page": True, "end_cursor": "cur0"}}}},
                "extensions": {"is_final": True}}}}]]]}}]]]}


def timeline_graphql_body(stories: list[dict], *, deferred: list[tuple[int, dict]] | None = None,
                          has_next: bool = True, page_id: str = PAGE_ID,
                          end_cursor: str | None = None) -> str:
    """ndjson: first edge in the main result, the rest streamed, then the
    deferred patches (``(edge index, feedback)``), and last the connection's
    ``page_info`` as a patch of its own — the order facebook.com sends them in."""
    lines = []
    first = stories[:1]
    lines.append({"data": {"node": {"__typename": "User", "id": page_id,
                                    "timeline_list_feed_units": {
                                        "edges": [{"node": s, "cursor": "x0"} for s in first]}}},
                  "extensions": {"is_final": False}})
    for i, s in enumerate(stories[1:], start=1):
        lines.append({"label": "ProfileCometTimelineFeed_user$stream$ProfileCometTimelineFeed_user_timeline_list_feed_units",
                      "path": ["node", "timeline_list_feed_units", "edges", i],
                      "data": {"node": s, "cursor": f"x{i}"}})
    for idx, fb in deferred or []:
        lines.append({"label": "CometFeedStoryFeedbackSection$defer",
                      "path": ["node", "timeline_list_feed_units", "edges", idx, "node",
                               "comet_sections", "feedback"],
                      "data": fb})
    lines.append({"label": "ProfileCometTimelineFeed_user$defer$ProfileCometTimelineFeed_user_timeline_list_feed_units$page_info",
                  "path": ["node", "timeline_list_feed_units"],
                  "data": {"page_info": {"has_next_page": has_next,
                                         "end_cursor": end_cursor if has_next else None}},
                  "extensions": {"is_final": True}})
    return "\n".join(json.dumps(l, ensure_ascii=False) for l in lines)


def permalink_html_payloads(story_node: dict, comments: list[dict]) -> list[dict]:
    """A permalink page: the story, and its comment list as a separate node."""
    post_id = story_node["post_id"]
    return [
        {"require": [["RelayPrefetchedStreamCache", "next", [], ["adp_CometSinglePostContentQuery", {
            "__bbox": {"complete": True, "result": {"data": {"node": story_node}}}}]]]},
        {"require": [["RelayPrefetchedStreamCache", "next", [], ["adp_CommentListComponentsRootQuery", {
            "__bbox": {"complete": True, "result": {"data": {"node": {
                "__typename": "Feedback", "id": b64(f"feedback:{post_id}"),
                "comment_rendering_instance_for_feed_location": {"comments": {
                    "edges": [{"node": c} for c in comments]}}}}}}}]]]},
    ]


def html_page(payloads: list[dict], body: str = "", script: str = "") -> str:
    blocks = "\n".join(
        f'<script type="application/json" data-content-len="1" data-sjs>{json.dumps(p, ensure_ascii=False)}</script>'
        for p in payloads)
    return (f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>Facebook</title></head>"
            f"<body style='min-height:4000px'>{body}{blocks}<script>{script}</script></body></html>")


def plugin_feed_item(href: str, ts: int, *, name: str = PAGE_NAME, page_href: str = "",
                     shared: tuple[str, int] | None = None, like_dom: str | None = None,
                     text: str = "Szöveg\nmásodik sor", photo: str | None = None,
                     photo_src: str = "/img/feedphoto.jpg", card: tuple[str, str] | None = None,
                     likes: int | None = 82, comments: int | None = 6,
                     shares: int | None = None) -> str:
    """One post of the Page Plugin's timeline, in the plugin's "classic" markup
    as Facebook sends it (2026-12-08): a photo attachment above the header, the
    header (the page's picture link, its name, the post's time — ``data-utime``
    — inside its permalink), the text (``userContent``; the part behind
    "Továbbiak" hidden but present), a shared post or link preview in an
    attachment below it, and the like / comment / share footer, the like
    button's DOM id (``like_dom``) being what the response's ``jsmods`` tie the
    numeric post id to (:func:`plugin_renderer_body`). A shared post carries the
    original's link and time deeper inside the same post."""
    above = ""
    if photo:
        above = (f'<div class="_3x-2 _2p_a" data-ft="x"><div class="mtm"><div class="_2l7q">'
                 f'<a href="https://www.facebook.com/photo.php?fbid={photo}&amp;set=a.1&amp;type=3">'
                 f'<img class="_1p6f img" src="{photo_src}" alt=""></a></div></div></div>')
    blocks = ["<p>" + para.replace("\n", "<br />") + "</p>" for para in text.split("\n\n")]
    paras = "".join(blocks)
    if len(blocks) > 1 and len(text) > 40:
        # folded after the first paragraph: the rest is in the markup, hidden
        paras = (f'<div class="text_exposed_root">{blocks[0]}<span class="text_exposed_hide">...'
                 f'</span><div class="text_exposed_show">{"".join(blocks[1:])}</div>'
                 f'<span class="text_exposed_hide"><span class="text_exposed_link">'
                 f'<a class="see_more_link" href="{href}"><span class="see_more_link_inner">'
                 f'Továbbiak</span></a></span></span></div>')
    below = ""
    if shared:
        below = (f'<div class="_3x-2" data-ft="x"><div class="_5r69"><div class="mtm _5pcm">'
                 f'<span class="fwb"><a href="https://www.facebook.com/masikoldal">Másik Oldal</a>'
                 f'</span><span class="fcg"><a class="_5pcq" href="{shared[0]}">'
                 f'<abbr data-utime="{shared[1]}" class="_5ptz">régebben</abbr></a></span>'
                 f'<div class="mtm _5pco"><p>Megosztott eredeti</p></div></div></div></div>')
    elif card:
        target = "https://l.facebook.com/l.php?u=" + card[0].replace(":", "%3A").replace("/", "%2F")
        below = (f'<div class="_3x-2" data-ft="x"><div class="mtm"><div class="_6m2 _1zpr clearfix">'
                 f'<a href="{target}&amp;h=AT1" aria-label="{card[1]}"><div class="_6l-">'
                 f'<img class="scaledImageFitWidth img" src="/img/card.jpg" alt=""></div></a>'
                 f'<div class="_6m3"><div class="_6lz _6mb">pelda.hu</div><div class="_3n1k">'
                 f'<div class="mbs _6m6"><a href="{target}">{card[1]}</a></div>'
                 f'<div class="_6m7">Leírás</div></div></div></div></div></div>')
    num = lambda n: "" if n is None else str(n)          # noqa: E731 — 0 shows no number
    like_id = f' id="{like_dom}"' if like_dom else ""
    return (f'<div class="_4-u2 mbm _4mrt _5jmm _5pat" data-ft="&#123;&quot;fbfeed_location&quot;:50&#125;">'
            f'<div class="_3ccb"><div class="_5pcr userContentWrapper"><div class="_1dwg">{above}'
            f'<div><div class="clearfix"><a class="_5pb8 _29h" title="{name}" href="{page_href}?ref=embed_page">'
            f'<img src="/img/avatar.jpg" alt=""></a><div class="_6a"><div class="_2_79">{name}</div>'
            f'<span class="_39g5"><a href="{href}" target="_blank">'
            f'<abbr data-utime="{ts}" class="timestamp"><span>3 órája</span></abbr></a></span></div>'
            f'</div></div><div class="_5pbx userContent" data-testid="post_message">{paras}</div>{below}'
            f'</div><div class="_2162"><table class="uiGrid"><tbody><tr>'
            f'<td><span role="button" class="embeddedLikeButton"{like_id}><div title="Tetszik">'
            f'<i></i>{num(likes) if likes else ""}</div></span></td>'
            f'<td><a class="_29bd" href="{href}"><div title="Hozzászólás"><i></i>{num(comments) if comments else ""}</div></a></td>'
            f'<td><a class="_29bd" href="/sharer/sharer.php?u=x"><div title="Megosztás"><i></i>{num(shares) if shares else ""}</div></a></td>'
            f'</tr></tbody></table></div></div></div></div>')


def plugin_renderer_body(items: list[str], *, cursor: str | None = None, no_more: bool = False,
                         module: str = "PluginTabLoadMore",
                         likes: list[tuple[str, str, str]] | None = None,
                         hashed: bool = False) -> str:
    """``/platform/plugin/tab/renderer/``'s answer: ``for (;;);`` + JSON holding the
    feed's markup, and the cursor of the next page (or "no more") as a jsmods call.
    Facebook names the module with a ``@<hash>`` suffix on later pages. ``likes``:
    ``(like button DOM id, page id, post id)`` of the posts, set up as Facebook
    does (an element handle in ``elements``, ``PluginFeedLikeButton`` with
    ``"S:_I<page id>:<post id>:<post id>"``). ``hashed``: the element names in
    ``elements`` and the like button's module carry an ``@<hash>`` suffix too, the
    references to them do not (some answers since 2026-12-08)."""
    markup = ('<div class="_2ph-"><div class="_10b6"><div class="_5pcb" data-testid="newsFeedStream">'
              '<div role="feed">' + "".join(items) + '</div></div></div></div>')
    require = []
    if cursor:
        require.append([module, "setCursor", [], [cursor]])
    if no_more:
        require.append([module, "noMoreContent", [], []])
    require.append(["FeedTrackingAsync", "init", [], []])
    elements = []
    for i, (dom, page_id, post_id) in enumerate(likes or []):
        handle = f"__elem_de92090e_1_{i}_xx"
        elements.append([handle + ("@e8d21bd439ddabd8a7c8895cbb2230be" if hashed else ""), dom, 1])
        require.append(["PluginFeedLikeButton" + ("@878e2816bec5" if hashed else ""),
                        "loggedOutLikeButton", [handle],
                        [f"S:_I{page_id}:{post_id}:{post_id}", 23, {"__m": handle}]])
    body = {"__ar": 1, "rid": "x", "payload": {"content": {"context": {}, "markup": {"__html": markup}}},
            "jsmods": {"require": require, "elements": elements}}
    return "for (;;);" + json.dumps(body, ensure_ascii=False).replace("<", "\\u003C")
