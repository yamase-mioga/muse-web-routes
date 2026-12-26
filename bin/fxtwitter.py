#!/usr/bin/env python3
"""FxTwitter (FxEmbed) wrapper: read public X posts without an account.

Design principle: ラッパーは太く、受け渡しは細く
(the handoff design note in references/x.md). This module is the single place that
knows FxTwitter hosts, routes, user agent, retries and error classes.
It returns a normalized post dict that does not drop the fields callers
use (text, author, urls, quote, media, possibly_sensitive, article,
replying_to, counts, ...). The upstream object is attached as ``raw``
only when the caller explicitly asks for it (raw=True), so routine
handoffs to an agent stay slim while no caller needs to bypass this
wrapper to reach a missing field.

Library use:
    import sys; sys.path.insert(0, "bin")
    import fxtwitter
    post = fxtwitter.get_post("https://x.com/<user>/status/<id>")
    posts = fxtwitter.get_statuses("Example_User", count=40, stop_ids=seen)
    items = fxtwitter.get_feed("example_feed", count=30)

CLI use is bin/fxtwitter_cli.py, a thin shell over this module for
agent and shell use; scripts import this module directly.
"""
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

JST = timezone(timedelta(hours=9))
API = "https://api.fxtwitter.com"
FEED = "https://fxtwitter.com"

# Transient statuses worth a short retry: the statuses/feed routes flap
# with isolated 404s that recover within seconds (measured 2026-11-30),
# and 5xx blips behave the same. Challenge/403/429 are never retried:
# the caller decides cooldown or fallback.
_RETRY_STATUSES = {404, 500, 502, 503, 504}
_ATTEMPTS = 3
_RETRY_SLEEP = 2

# Seams for offline tests.
_urlopen = urllib.request.urlopen
_sleep = time.sleep


class FxTwitterError(Exception):
    """Base class for FxTwitter wrapper errors."""


class FxChallengeError(FxTwitterError):
    """Cloudflare challenge from FxTwitter; wait or switch route."""


class FxHTTPError(FxTwitterError):
    def __init__(self, status, url):
        self.status = status
        self.url = url
        super().__init__(f"HTTP Error {status}: {url}")


class FxNotFoundError(FxTwitterError):
    """The route answered but carried no such post."""


def _fetch(url, attempts=_ATTEMPTS):
    """GET url as text, retrying transient failures a few times.

    Default urllib user agent on purpose: a browser user agent triggered
    Cloudflare challenges in testing (2026-11-14).
    """
    last_err = None
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(url)
            with _urlopen(req, timeout=30) as r:
                body = r.read()
            text = body.decode("utf-8", "replace")
            if "Just a moment" in text[:2000]:
                raise FxChallengeError(
                    "Cloudflare challenge from FxTwitter. "
                    "Wait and retry, or use the feed route.")
            return text
        except FxChallengeError:
            raise
        except urllib.error.HTTPError as e:
            last_err = FxHTTPError(e.code, url)
            if e.code not in _RETRY_STATUSES:
                raise last_err from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last_err = FxTwitterError(f"transport error: {e}")
        if attempt < attempts - 1:
            _sleep(_RETRY_SLEEP)
    raise last_err


def _fetch_json(url, attempts=_ATTEMPTS):
    text = _fetch(url, attempts=attempts)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise FxTwitterError(f"invalid JSON from {url}: {e}") from e
    if not isinstance(data, dict):
        raise FxTwitterError(
            f"unexpected JSON shape from {url}: {type(data).__name__}")
    return data


# --- normalization --------------------------------------------------------

def _parse_dt(s):
    if not s:
        return None
    try:
        return parsedate_to_datetime(s)
    except Exception:
        pass
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def _as_jst(dt):
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(JST)


def _iso_jst(dt):
    """Machine-readable created_at: ISO 8601 in JST, seconds precision."""
    if dt is None:
        return ""
    return _as_jst(dt).isoformat(timespec="seconds")


def _jst_display(dt):
    """Human display form, only for display_line; never stored as data."""
    if dt is None:
        return ""
    return _as_jst(dt).strftime("%m/%d %a %H:%M JST")


def extract_url_replacements(status):
    """Map short URLs written in text to expanded destinations, if known."""
    out = {}
    raw = status.get("raw_text") or {}
    for facet in raw.get("facets") or []:
        if facet.get("type") != "url" or not facet.get("replacement"):
            continue
        for key in ("url", "display_url", "expanded_url", "text"):
            value = facet.get(key)
            if value and value != facet["replacement"]:
                out[value] = facet["replacement"]
    return out


def extract_urls(status):
    """Expanded URLs from raw_text facets, plus any URLs already in text."""
    urls = []
    raw = status.get("raw_text") or {}
    for facet in raw.get("facets") or []:
        if facet.get("type") == "url" and facet.get("replacement"):
            if facet["replacement"] not in urls:
                urls.append(facet["replacement"])
    for u in re.findall(r"https?://[^\s]+", status.get("text") or ""):
        if "t.co/" in u and urls:
            continue  # expanded destination already collected from facets
        if u not in urls:
            urls.append(u)
    return urls


def _author(a):
    a = a or {}
    return {
        "id": a.get("id"),
        "name": a.get("name"),
        "screen_name": a.get("screen_name"),
        "avatar_url": a.get("avatar_url"),
        "url": a.get("url"),
    }


def _media(m):
    m = m or {}
    photos = [{
        "id": p.get("id"), "type": p.get("type") or "photo",
        "url": p.get("url"), "width": p.get("width"),
        "height": p.get("height"), "alt_text": p.get("altText"),
    } for p in m.get("photos") or []]
    videos = [{
        "id": v.get("id"), "type": v.get("type") or "video",
        "url": v.get("url"), "width": v.get("width"),
        "height": v.get("height"),
        "thumbnail_url": v.get("thumbnail_url"),
        "duration": v.get("duration"),
    } for v in m.get("videos") or []]
    external = m.get("external")
    return {
        "photos": photos,
        "videos": videos,
        "external": ({
            "type": external.get("type"), "url": external.get("url"),
            "thumbnail_url": external.get("thumbnail_url"),
        } if isinstance(external, dict) else None),
    }


def _entity_map(content):
    """entityMap as {key: {type, data}}; upstream sends a list of
    {key, value} entries, but tolerate a plain mapping too."""
    raw = (content or {}).get("entityMap") or []
    out = {}
    if isinstance(raw, dict):
        items = raw.items()
    else:
        items = ((e.get("key"), e.get("value") or e)
                 for e in raw if isinstance(e, dict))
    for key, value in items:
        if isinstance(value, dict):
            out[str(key)] = value
    return out


def _inline_markdown(block, entities):
    """Block text with link/bold/italic/code ranges as markdown-lite."""
    text = block.get("text") or ""
    marks = []  # (start, end, open, close)
    for r in block.get("entityRanges") or []:
        ent = entities.get(str(r.get("key"))) or {}
        if ent.get("type") == "LINK":
            url = (ent.get("data") or {}).get("url")
            if url:
                marks.append((r.get("offset") or 0,
                              (r.get("offset") or 0) + (r.get("length") or 0),
                              "[", f"]({url})"))
    style_marks = {"Bold": "**", "Italic": "*", "Strikethrough": "~~",
                   "Code": "`"}
    for r in block.get("inlineStyleRanges") or []:
        mark = style_marks.get(r.get("style"))
        if mark:
            marks.append((r.get("offset") or 0,
                          (r.get("offset") or 0) + (r.get("length") or 0),
                          mark, mark))
    marks = [m for m in marks if 0 <= m[0] < m[1] <= len(text)]
    if not marks:
        return text
    points = sorted({0, len(text)} | {m[0] for m in marks}
                    | {m[1] for m in marks})
    out = []
    for start, end in zip(points, points[1:]):
        seg = text[start:end]
        if not seg:
            continue
        active = [m for m in marks if m[0] <= start and end <= m[1]]
        # Links outermost, then styles; close in reverse order.
        active.sort(key=lambda m: (0 if m[2] == "[" else 1, m[0]))
        out.append("".join(m[2] for m in active) + seg
                   + "".join(m[3] for m in reversed(active)))
    return "".join(out)


def _atomic_markdown(block, entities, media_by_id):
    for r in block.get("entityRanges") or []:
        ent = entities.get(str(r.get("key"))) or {}
        data = ent.get("data") or {}
        etype = ent.get("type")
        if etype == "MARKDOWN":
            md = (data.get("markdown") or "").strip()
            if md:
                return md
        if etype == "DIVIDER":
            return "---"
        if etype == "MEDIA":
            urls = []
            for item in data.get("mediaItems") or []:
                url = media_by_id.get(str(item.get("mediaId")))
                if url:
                    urls.append(f"![画像]({url})")
            return "\n\n".join(urls) if urls else "[画像]"
        if etype == "LINK" and data.get("url"):
            return data["url"]
    return "[埋め込み]"


def _article_markdown(blocks, entities, media_by_id):
    """Article blocks -> markdown-lite text (headings, lists, quotes,
    code fences, images, links survive; unknown types stay paragraphs)."""
    parts = []
    ordered = 0
    for b in blocks:
        if not isinstance(b, dict):
            continue
        btype = b.get("type") or "unstyled"
        if btype != "ordered-list-item":
            ordered = 0
        if btype == "atomic":
            part = _atomic_markdown(b, entities, media_by_id)
            if part:
                parts.append(part)
            continue
        text = _inline_markdown(b, entities).strip()
        if not text:
            continue
        if btype == "header-one":
            parts.append(f"## {text}")
        elif btype == "header-two":
            parts.append(f"### {text}")
        elif btype.startswith("header"):
            parts.append(f"#### {text}")
        elif btype == "unordered-list-item":
            parts.append(f"- {text}")
        elif btype == "ordered-list-item":
            ordered += 1
            parts.append(f"{ordered}. {text}")
        elif btype == "blockquote":
            parts.append("\n".join(f"> {line}" if line else ">"
                                   for line in text.splitlines()))
        elif btype == "code-block":
            parts.append(f"```\n{text}\n```")
        else:
            parts.append(text)
    return "\n\n".join(parts)


def _article(a):
    if not isinstance(a, dict) or not a:
        return None
    content = a.get("content") or {}
    blocks = content.get("blocks") or []
    media_by_id = {}
    for m in a.get("media_entities") or []:
        if isinstance(m, dict):
            url = (m.get("media_info") or {}).get("original_img_url")
            if url and m.get("media_id") is not None:
                media_by_id[str(m["media_id"])] = url
    text = _article_markdown(blocks, _entity_map(content), media_by_id)
    cover = None
    info = ((a.get("cover_media") or {}).get("media_info")) or {}
    if isinstance(info, dict):
        cover = info.get("original_img_url")
    created = _parse_dt(a.get("created_at") or "")
    modified = _parse_dt(a.get("modified_at") or "")
    return {
        "id": a.get("id"),
        "title": (a.get("title") or "").strip(),
        "preview_text": a.get("preview_text") or "",
        "text": text,
        "text_format": "markdown-lite",
        "cover_url": cover,
        "created_at": _iso_jst(created) if created else None,
        "modified_at": _iso_jst(modified) if modified else None,
    }


def _replying_to(s):
    r = s.get("replying_to")
    if isinstance(r, dict) and r:
        return {
            "screen_name": r.get("screen_name"),
            "status_id": str(r["status"]) if r.get("status") else None,
            "url": r.get("url"),
            "display_name": r.get("display_name"),
        }
    # v1 shape: replying_to is a handle string, replying_to_status the id.
    if s.get("replying_to_status") or isinstance(r, str):
        return {
            "screen_name": r if isinstance(r, str) else None,
            "status_id": (str(s["replying_to_status"])
                          if s.get("replying_to_status") else None),
            "url": None,
            "display_name": None,
        }
    return None


def _reposted_by(rb):
    if isinstance(rb, dict) and rb:
        return {
            "id": rb.get("id"), "name": rb.get("name"),
            "screen_name": rb.get("screen_name"), "url": rb.get("url"),
        }
    if rb:
        return {"id": None, "name": rb, "screen_name": None, "url": None}
    return None


def normalize_post(s, raw=False, _depth=0):
    """Normalize one upstream status object (v2 or v1 shape).

    Display names are passed through exactly as the API returns them;
    never guess a display name from a handle.
    """
    if not isinstance(s, dict) or not s:
        return None
    if s.get("type") == "tombstone" or (
            "reason" in s and not s.get("text") and not s.get("author")):
        out = {
            "id": str(s["id"]) if s.get("id") else None,
            "url": s.get("url"), "tombstone": True,
            "reason": s.get("reason"), "message": s.get("message"),
        }
        if raw:
            out["raw"] = s
        return out
    author = _author(s.get("author"))
    dt = _parse_dt(s.get("created_at") or "")
    quote = s.get("quote")
    out = {
        "id": str(s["id"]) if s.get("id") is not None else None,
        "url": s.get("url"),
        "text": s.get("text") or "",
        "created_at": _iso_jst(dt) if dt else (s.get("created_at") or ""),
        "created_timestamp": (s.get("created_timestamp")
                              if s.get("created_timestamp") is not None
                              else int(dt.timestamp()) if dt else None),
        "author": author,
        # Flat copies kept for compatibility with the old slim shape.
        "author_name": author["name"],
        "screen_name": author["screen_name"],
        "lang": s.get("lang") or "",
        "possibly_sensitive": s.get("possibly_sensitive"),
        "is_note_tweet": s.get("is_note_tweet"),
        "counts": {
            "likes": s.get("likes"),
            "reposts": s.get("reposts", s.get("retweets")),
            "quotes": s.get("quotes"),
            "replies": s.get("replies"),
            "views": s.get("views"),
            "bookmarks": s.get("bookmarks"),
        },
        "urls": extract_urls(s),
        "url_replacements": extract_url_replacements(s),
        "conversation_id": (str(s["conversation_id"])
                            if s.get("conversation_id") is not None else
                            (str(s["conversationId"])
                             if s.get("conversationId") is not None else None)),
        "media": _media(s.get("media")),
        "article": _article(s.get("article")),
        "quote": (normalize_post(quote, raw=raw, _depth=_depth + 1)
                  if isinstance(quote, dict) and quote and _depth < 1
                  else None),
        "replying_to": _replying_to(s),
        "reposted_by": _reposted_by(s.get("reposted_by")),
        "poll": s.get("poll"),
        "card": s.get("card"),
    }
    if raw:
        out["raw"] = s
    return out


def display_line(post):
    """One-line human/agent display row, derived from a normalized post."""
    text = " ".join((post.get("text") or "").split())
    ts = post.get("created_timestamp")
    dt = (datetime.fromtimestamp(ts, JST) if ts
          else _parse_dt(post.get("created_at") or ""))
    when = _jst_display(dt) if dt else (post.get("created_at") or "?")
    return (f"{when} | "
            f"{post.get('author_name') or '?'} "
            f"(@{post.get('screen_name') or '?'}) | {text} | "
            f"{post.get('url') or ''}")


# --- routes ---------------------------------------------------------------

_STATUS_URL = re.compile(
    r"(?:x\.com|twitter\.com|fxtwitter\.com|vxtwitter\.com)"
    r"/([^/]+)/status(?:es)?/(\d+)")


def parse_status_ref(ref):
    """Accept a bare post ID or a status URL; return the post ID."""
    ref = str(ref).strip()
    if re.fullmatch(r"\d+", ref):
        return ref
    m = _STATUS_URL.search(ref)
    if m:
        return m.group(2)
    raise FxTwitterError(f"not a post ID or status URL: {ref}")


def get_post(ref, raw=False):
    """Read one public post by ID or URL. Returns a normalized post."""
    pid = parse_status_ref(ref)
    try:
        d = _fetch_json(f"{API}/2/status/{pid}")
    except FxHTTPError as e:
        if e.status == 404:
            raise FxNotFoundError(f"post not found: {pid}") from e
        raise
    s = d.get("status") or d.get("tweet")
    post = normalize_post(s, raw=raw)
    if post is None:
        raise FxNotFoundError(f"no status in response for {pid}")
    return post


def get_statuses_partial(handle, count=100, stop_ids=None, raw=False):
    """Like get_statuses but returns (posts, error_or_None).

    A failure after at least one page yields the posts already fetched
    plus the typed error, so CLI handoffs can declare partial results.
    Library callers that want the old all-or-nothing behaviour should
    keep using get_statuses.
    """
    try:
        return _get_statuses_impl(handle, count=count, stop_ids=stop_ids,
                                  raw=raw, partial=True)
    except FxTwitterError as e:
        return [], e


def get_statuses(handle, count=100, stop_ids=None, raw=False):
    """Recent posts of a public account, newest first.

    Pages with the response cursor (20 per page) until ``count`` posts
    are collected, the timeline ends, or a page consists only of posts
    whose IDs are in ``stop_ids`` (already-known posts). Pass the handle
    in its registered case (Example_User, not example_user).
    """
    posts, error = _get_statuses_impl(handle, count=count,
                                      stop_ids=stop_ids, raw=raw,
                                      partial=False)
    if error is not None:
        raise error
    return posts


def _get_statuses_impl(handle, count=100, stop_ids=None, raw=False,
                       partial=False):
    stop_ids = {str(x) for x in (stop_ids or set())}
    posts = []
    new_count = 0
    seen_post_ids = set()
    cursor = None
    seen_cursors = set()
    while new_count < count:
        url = f"{API}/2/profile/{handle}/statuses"
        if cursor:
            url += "?cursor=" + urllib.parse.quote(cursor)
        try:
            d = _fetch_json(url)
        except FxTwitterError as e:
            if partial and posts:
                return posts, e
            raise
        results = [r for r in d.get("results", [])
                   if r.get("type") == "status"]
        if not results:
            break
        for r in results:
            if new_count >= count:
                break
            rid = str(r.get("id"))
            if rid in seen_post_ids:
                continue
            seen_post_ids.add(rid)
            posts.append(normalize_post(r, raw=raw))
            if rid not in stop_ids:
                new_count += 1
        if stop_ids and all(str(r.get("id")) in stop_ids for r in results):
            break
        cur = (d.get("cursor") or {}).get("bottom")
        if not cur or cur in seen_cursors:
            break
        seen_cursors.add(cur)
        cursor = cur
    return posts, None


def get_feed(handle, count=10, own=False, raw=False):
    """Recent posts from the account RSS feed (lossy fallback route).

    Items carry id (status ID when the link has one, else the link),
    link, title, desc and created_at. With own=True, reposts/quotes of
    other accounts are dropped. Expect up to about 90 items per feed.
    """
    text = _fetch(f"{FEED}/{handle}/feed.xml")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise FxTwitterError(f"invalid feed XML for {handle}: {e}") from e
    chan = root.find("channel")
    items = []
    for it in chan.findall("item") if chan is not None else []:
        link = it.findtext("link") or ""
        if own and f"x.com/{handle.lower()}/" not in link.lower():
            continue
        dt = _parse_dt(it.findtext("pubDate") or "")
        m = _STATUS_URL.search(link)
        item = {
            "id": m.group(2) if m else link,
            "link": link,
            "url": link,
            "title": " ".join((it.findtext("title") or "").split()),
            "desc": (it.findtext("description") or "").strip(),
            "created_at": _iso_jst(dt),
            "created_timestamp": int(dt.timestamp()) if dt else None,
            "kind": "feed",
        }
        if raw:
            item["raw"] = {child.tag: child.text for child in it}
        items.append(item)
        if len(items) >= count:
            break
    return items


def load_stop_ids(paths, errors=None):
    """Known post IDs from stop files: {"seen_ids": [...]} or [{id: ...}].

    Read failures are appended to ``errors`` when given, so callers can
    declare them instead of silently losing the known-post stop.
    """
    ids = set()
    for path in paths or []:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            if errors is not None:
                errors.append(f"stop-file読込失敗 {path}: {e}")
            continue
        if isinstance(data, dict):
            for x in data.get("seen_ids", []):
                ids.add(str(x))
        elif isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("id"):
                    ids.add(str(item["id"]))
    return ids
