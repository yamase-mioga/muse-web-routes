#!/usr/bin/env python3
"""Envelope + compact display for FxTwitter results.

The core wrappers stay lossless; this module is only the handoff layer:
it slices an already-fetched list to the requested count/offset, builds
the envelope that declares totals/drops/completeness, renders the slim
compact text form, and provides the short-lived buffer that lets offset
paging avoid refetching. Scripts import the cores, not this display.
"""
import hashlib
import json
import os
import re
import tempfile
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

JST = timezone(timedelta(hours=9))
BUFFER_TTL_SECONDS = 900  # ~15 minutes: paging + repeat-avoidance only
BODY_LIMIT = 140
_URL_RE = re.compile(r"https?://[^\s<>\")\]]+")
# Post text is untrusted input: strip C0 controls (except tab/newline)
# and DEL so ANSI escapes cannot corrupt terminal/agent handoffs.
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_text(text):
    return _CTRL_RE.sub("", str(text or "")).replace("\r\n", "\n").replace("\r", "\n")


def now_jst():
    return datetime.now(JST)


def iso_jst(dt=None):
    return (dt or now_jst()).astimezone(JST).isoformat(timespec="seconds")


def parse_dt(value, timestamp=None):
    if timestamp:
        try:
            return datetime.fromtimestamp(float(timestamp), JST)
        except Exception:
            pass
    if isinstance(value, (int, float)) and value:
        try:
            return datetime.fromtimestamp(float(value), JST)
        except Exception:
            pass
    if not value or not isinstance(value, str):
        return None
    s = value.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S%z",
                "%a %b %d %H:%M:%S %z %Y"):
        try:
            return datetime.strptime(s.replace("Z", "+0000"), fmt).astimezone(JST)
        except Exception:
            pass
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(JST)
    except Exception:
        pass
    try:
        return parsedate_to_datetime(s).astimezone(JST)
    except Exception:
        return None


def format_when(dt, now=None):
    """Today HH:MM / earlier same year M/D HH:MM / earlier year full."""
    if dt is None:
        return "時刻不明"
    now = (now or now_jst()).astimezone(JST)
    dt = dt.astimezone(JST)
    if dt.date() == now.date():
        return dt.strftime("%H:%M")
    if dt.year == now.year:
        return dt.strftime("%-m/%-d %H:%M")
    return dt.strftime("%Y/%-m/%-d %H:%M")


def format_count(n):
    """123 / 5.6k / 78k / 980k / 1.2m; one decimal only for 1-digit mantissa."""
    if n is None:
        return None
    try:
        n = float(n)
    except Exception:
        return None
    sign = "-" if n < 0 else ""
    n = abs(n)
    if n < 1000:
        return f"{sign}{int(round(n))}"
    for div, suffix in ((1_000_000, "m"), (1000, "k")):
        if n >= div:
            v = n / div
            if v < 9.95:
                text = f"{v:.1f}"
                if text.endswith(".0") and v >= 9.95:
                    text = "10"
                return f"{sign}{text}{suffix}"
            return f"{sign}{int(round(v))}{suffix}"
    return f"{sign}{int(round(n))}"


def trim_url(url):
    u = clean_text(url or "").strip()
    u = re.sub(r"^https?://", "", u)
    u = re.sub(r"^www\.", "", u)
    return u


def _body_text(post):
    article = post.get("article") or {}
    if isinstance(article, dict) and (article.get("title") or article.get("text")):
        parts = [p for p in [(article.get("title") or "").strip(),
                             (article.get("text") or article.get("preview_text") or "").strip()] if p]
        return clean_text("[記事] " + " / ".join(parts)), True
    return clean_text(post.get("text") or post.get("title") or post.get("desc") or ""), False


def _replace_urls(text, post):
    """Replace URLs in body with expanded destinations; return (text, shown).

    Short t.co URLs are replaced in order by the expanded urls list;
    full URLs already in the body are trimmed of scheme/www. ``shown``
    collects expanded URLs represented in the body so link lines only
    carry URLs not already present.
    """
    urls = [u for u in (post.get("urls") or []) if u]
    replacements = post.get("url_replacements") or {}
    shown = set()
    queue = list(urls)

    def repl(m):
        raw = m.group(0).rstrip(".,;:!?、。")
        tail = m.group(0)[len(raw):]
        dest = replacements.get(raw)
        if dest is None and "t.co/" in raw and queue:
            dest = queue.pop(0)
        if dest is None:
            # Match an expanded URL already written in full.
            for u in urls:
                if raw == u or trim_url(raw) == trim_url(u):
                    dest = u
                    break
        if dest:
            shown.add(dest)
            if dest in queue:
                queue.remove(dest)
            return trim_url(dest) + tail
        shown.add(raw)
        return trim_url(raw) + tail

    return _URL_RE.sub(repl, text or ""), shown


def _truncate(text, limit=BODY_LIMIT):
    text = text or ""
    if len(text) <= limit:
        return text
    return text[:limit] + f"…（全文{len(text)}字）"


def _media_lines(post):
    media = post.get("media") or {}
    lines = []
    if isinstance(media, list):
        media = {"photos": [m for m in media if (m or {}).get("type") in (None, "photo")],
                 "videos": [m for m in media if (m or {}).get("type") in ("video", "gif", "animated_gif")]}
    photos = media.get("photos") or []
    videos = media.get("videos") or []
    gifs = [v for v in videos if (v or {}).get("type") in ("gif", "animated_gif")]
    vids = [v for v in videos if v not in gifs]
    for label, group in (("画像", photos), ("動画", vids), ("GIF", gifs)):
        if not group:
            continue
        mark = f"[{label}{len(group) if len(group) > 1 else ''}]"
        alts = [(g or {}).get("alt_text") or (g or {}).get("altText")
                for g in group]
        alts = [a for a in alts if a]
        if alts:
            mark += " " + " / ".join(_truncate(a, 140) for a in alts)
        lines.append(mark)
    external = media.get("external")
    if isinstance(external, dict) and external.get("url") \
            and not post.get("urls"):
        lines.append("[外部メディア] " + trim_url(external["url"]))
    return lines


def _author_label(post):
    name = clean_text(post.get("author_name") or (post.get("author") or {}).get("name") or "不明")
    handle = post.get("screen_name") or (post.get("author") or {}).get("screen_name")
    return f"{name} (@{handle})" if handle else str(name)


def render_post(post, now=None):
    now = now or now_jst()
    if post.get("kind") == "notification":
        return _render_notification(post, now)
    if post.get("kind") == "feed":
        return _render_feed(post, now)
    dt = parse_dt(post.get("created_at"), post.get("created_timestamp"))
    counts = post.get("counts") or {}
    head = [format_when(dt, now), _author_label(post)]
    if post.get("id"):
        head.append(f"id={post['id']}")
    likes = format_count(counts.get("likes"))
    reposts = format_count(counts.get("reposts", counts.get("retweets")))
    if likes is not None:
        head.append(f"likes={likes}")
    if reposts is not None:
        head.append(f"reposts={reposts}")
    rb = post.get("reposted_by") or {}
    if rb:
        who = rb.get("name") or rb.get("screen_name") or "不明"
        head.append(f"repost:{who}")
    reply = post.get("replying_to") or {}
    if reply:
        target = reply.get("screen_name") or reply.get("display_name") or "不明"
        head.append(f"返信先:@{target}" if not str(target).startswith("@")
                    else f"返信先:{target}")
    if post.get("possibly_sensitive") is True:
        head.append("[NSFW?]")
    lines = ["--- " + " ".join(str(h) for h in head)]
    body, _is_article = _body_text(post)
    body, shown = _replace_urls(body, post)
    if len(body) > BODY_LIMIT:
        shown = set()  # truncated away: link lines must still carry them
    if body.strip():
        for line in _truncate(body).splitlines() or [""]:
            lines.append(" " + line)
    for ml in _media_lines(post):
        lines.append(" " + ml)
    quote = post.get("quote")
    if isinstance(quote, dict) and quote and not quote.get("tombstone"):
        qdt = parse_dt(quote.get("created_at"), quote.get("created_timestamp"))
        qbody, _ = _body_text(quote)
        qbody, qshown = _replace_urls(qbody, quote)
        if len(qbody) > BODY_LIMIT:
            qshown = set()
        qtext = " ".join(_truncate(qbody).splitlines())
        lines.append(f" 引用 {format_when(qdt, now)} {_author_label(quote)}: {qtext}")
        for ml in _media_lines(quote):
            lines.append(" 引用" + ml)
        for u in quote.get("urls") or []:
            if u not in qshown:
                lines.append(" リンク " + trim_url(u))
    for u in post.get("urls") or []:
        if u not in shown:
            lines.append(" リンク " + trim_url(u))
    return lines


def _render_notification(item, now):
    dt = parse_dt(item.get("created_at"), item.get("created_timestamp"))
    head = [format_when(dt, now), "通知", item.get("event") or item.get("type") or "不明"]
    actor = item.get("actor") or {}
    if actor:
        head.append(_author_label({"author_name": actor.get("name"),
                                   "screen_name": actor.get("screen_name")}))
    if item.get("id"):
        head.append(f"id={item['id']}")
    if item.get("target_id"):
        head.append(f"対象id={item['target_id']}")
    lines = ["--- " + " ".join(str(h) for h in head if h)]
    text = clean_text(item.get("text") or item.get("message") or "")
    if text:
        for line in _truncate(text).splitlines():
            lines.append(" " + line)
    target = item.get("target_post")
    if isinstance(target, dict) and target:
        tbody, _ = _body_text(target)
        tbody, _shown = _replace_urls(tbody, target)
        lines.append(f" 対象 {_author_label(target)}: " +
                     " ".join(_truncate(tbody).splitlines()))
    return lines


def _render_feed(item, now):
    dt = parse_dt(item.get("created_at"), item.get("created_timestamp"))
    head = [format_when(dt, now), "フィード"]
    if item.get("id"):
        head.append(f"id={item['id']}")
    head.append("[項目欠け: カウント・引用・メディア・NSFW判定不明]")
    lines = ["--- " + " ".join(head)]
    title = clean_text(item.get("title") or "")
    if title:
        for line in _truncate(title).splitlines():
            lines.append(" " + line)
    desc = clean_text(item.get("desc") or "")
    if desc and desc != title:
        for line in _truncate(desc).splitlines():
            lines.append(" " + line)
    if item.get("link") or item.get("url"):
        lines.append(" リンク " + trim_url(item.get("link") or item.get("url")))
    return lines


def make_envelope(source, total_fetched, returned, offset=0, dropped=None,
                  complete=True, complete_reason=None, continuation=None,
                  notes=None, fetched_at=None, target=None, error=None):
    env = {
        "source": source,
        "fetched_at": fetched_at or iso_jst(),
        "total_fetched": total_fetched,
        "returned": returned,
        "offset": offset,
        "dropped": dropped or {},
        "complete": bool(complete),
        "complete_reason": complete_reason,
        "continuation": continuation,
        "notes": notes or [],
    }
    if target:
        env["target"] = target
    if error:
        env["error"] = error
    return env


def slice_result(source, items, count=5, offset=0, exclude_ids=None,
                 complete=True, complete_reason=None, notes=None,
                 fetched_at=None, target=None, error=None,
                 total_fetched=None, dropped_extra=None):
    """Apply exclude/dedupe, then cut at the handoff boundary."""
    exclude = {str(x) for x in (exclude_ids or set())}
    seen = set()
    kept = []
    dropped = dict(dropped_extra or {})
    for item in items or []:
        pid = str(item.get("id")) if isinstance(item, dict) and item.get("id") else None
        if pid and pid in seen:
            dropped["duplicate"] = dropped.get("duplicate", 0) + 1
            continue
        if pid:
            seen.add(pid)
        if pid and pid in exclude:
            dropped["excluded"] = dropped.get("excluded", 0) + 1
            continue
        kept.append(item)
    page = kept[offset:offset + count] if count is not None else kept[offset:]
    continuation = None
    if offset + len(page) < len(kept):
        continuation = f"--offset {offset + len(page)}"
    env = make_envelope(
        source, total_fetched if total_fetched is not None else len(items or []),
        len(page), offset=offset, dropped=dropped, complete=complete,
        complete_reason=complete_reason, continuation=continuation,
        notes=notes, fetched_at=fetched_at, target=target, error=error)
    return {"envelope": env, "items": page}


def render_envelope(env):
    parts = ["#", str(env.get("source") or "?")]
    if env.get("target"):
        parts.append(str(env["target"]))
    parts.append(f"取得{env.get('fetched_at') or '?'}")
    parts.append(f"total={env.get('total_fetched')}")
    parts.append(f"returned={env.get('returned')}")
    if env.get("offset"):
        parts.append(f"offset={env['offset']}")
    dropped = env.get("dropped") or {}
    if dropped:
        parts.append("dropped=" + ",".join(f"{k}:{v}" for k, v in dropped.items()))
    if env.get("complete"):
        parts.append("完全性=取り切り")
    else:
        parts.append("完全性=" + (env.get("complete_reason") or "不完全"))
    if env.get("continuation"):
        parts.append(f"続き={env['continuation']}")
    for note in env.get("notes") or []:
        parts.append(str(note))
    return " ".join(parts)


def render_result(result, now=None):
    env = result.get("envelope") or {}
    lines = [render_envelope(env)]
    for item in result.get("items") or []:
        lines.extend(render_post(item, now=now))
    if env.get("error"):
        lines.append("# エラー: " + str(env["error"]))
    return "\n".join(lines)


_COUNT_KEYS = ("likes", "reposts", "quotes", "replies", "views",
               "bookmarks")


def _post_counts(post):
    counts = post.get("counts")
    if isinstance(counts, dict):
        return {k: counts.get(k) for k in _COUNT_KEYS}
    out = {k: None for k in _COUNT_KEYS}
    if isinstance(post.get("favorite_count"), int):
        out["likes"] = post["favorite_count"]
    return out


def _post_body(post):
    """(kind, title, body, body_format) for one normalized post.

    Accepts FxTwitter normalized posts and x_thread post shapes.
    Article bodies are markdown-lite; everything else is plain text,
    declared in body_format rather than silently mixed.
    """
    article = post.get("article")
    if isinstance(article, dict) and (article.get("title")
                                      or article.get("text")):
        return ("article", article.get("title") or None,
                article.get("text") or article.get("preview_text") or "",
                article.get("text_format") or "markdown-lite")
    if post.get("is_article"):
        return ("article", post.get("article_title"),
                post.get("text") or "", "markdown-lite")
    if post.get("is_note_tweet") or post.get("is_note"):
        return ("note", None, post.get("text") or "", "plain")
    return ("post", None, post.get("text") or "", "plain")


def _iso_or_none(post):
    dt = parse_dt(post.get("created_at"), post.get("created_timestamp"))
    return iso_jst(dt) if dt else None


def project_post(post):
    """Common readable projection of one post (post/note/article).

    Core schemas stay as they are; this is the handoff view where
    reading, summarizing and sorting need no per-kind branching.
    Meaning differences are declared in tags (body_format,
    counts_basis), not hidden in field names.
    """
    kind, title, body, body_format = _post_body(post)
    when = _iso_or_none(post)
    author = post.get("screen_name") or post.get("author")
    if isinstance(author, dict):
        author = author.get("screen_name")
    return {
        "kind": kind,
        "id": post.get("id"),
        "author": author,
        "title": title,
        "body": body,
        "body_format": body_format,
        "start_at": when,
        "last_at": when,
        "url": post.get("url"),
        "counts": _post_counts(post),
        "counts_basis": "single_post",
    }


def project_thread(thread):
    """Common readable projection of a thread (a composite of posts).

    Accepts an x_thread JSON dict or a list of normalized posts in
    author-chain order. start_at is the root post, last_at the final
    author post (for update discovery); counts are the per-metric
    maximum across the chain, declared by counts_basis. replies is
    null: a thread-level reply count has no comparable meaning.
    """
    if isinstance(thread, dict):
        posts = thread.get("posts") or []
        root_id = thread.get("root_id")
        author = thread.get("author")
    else:
        posts = list(thread or [])
        root_id = posts[0].get("id") if posts else None
        author = None
    projected = [project_post(p) for p in posts]
    if author is None and projected:
        author = projected[0].get("author")
    bodies = [p["body"] for p in projected if p["body"]]
    body_format = ("markdown-lite"
                   if any(p["body_format"] == "markdown-lite"
                          for p in projected) else "plain")
    counts = {}
    for key in _COUNT_KEYS:
        if key == "replies":
            counts[key] = None
            continue
        values = [p["counts"].get(key) for p in projected
                  if isinstance(p["counts"].get(key), (int, float))]
        counts[key] = max(values) if values else None
    times = [p["start_at"] for p in projected if p["start_at"]]
    url = projected[0].get("url") if projected else None
    return {
        "kind": "thread",
        "id": root_id,
        "author": author,
        "title": None,
        "body": "\n\n---\n\n".join(bodies),
        "body_format": body_format,
        "start_at": times[0] if times else None,
        "last_at": max(times) if times else None,
        "url": url,
        "counts": counts,
        "counts_basis": "thread_max",
        "post_count": len(posts),
    }


def project_readable(item):
    """Dispatch: thread dict/list -> project_thread, else project_post."""
    if isinstance(item, list):
        return project_thread(item)
    if isinstance(item, dict) and isinstance(item.get("posts"), list):
        return project_thread(item)
    return project_post(item)


class Buffer:
    """Short-lived JSON buffer: offset paging without refetching.

    Entries expire after BUFFER_TTL_SECONDS and are pruned on access.
    This is not long-term storage and never a deliverable.
    """

    def __init__(self, path, ttl=BUFFER_TTL_SECONDS, clock=time.time):
        self.path = path
        self.ttl = ttl
        self.clock = clock

    @staticmethod
    def key(*parts):
        raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()[:24]

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save(self, data):
        # Best-effort: a cache write failure must not fail the fetch.
        try:
            d = os.path.dirname(os.path.abspath(self.path))
            os.makedirs(d, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".buffer-", dir=d)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False)
                os.replace(tmp, self.path)
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except Exception:
            pass

    def get(self, key, max_age=None):
        data = self._load()
        entry = data.get(key)
        if not entry:
            return None
        age = self.clock() - float(entry.get("stored_at") or 0)
        limit = self.ttl if max_age is None else min(self.ttl, float(max_age))
        if age > limit:
            data.pop(key, None)
            self._save(data)
            return None
        return entry

    def put(self, key, payload):
        data = self._load()
        now = self.clock()
        data = {k: v for k, v in data.items()
                if now - float(v.get("stored_at") or 0) <= self.ttl}
        entry = dict(payload)
        entry["stored_at"] = now
        data[key] = entry
        self._save(data)
        return entry
