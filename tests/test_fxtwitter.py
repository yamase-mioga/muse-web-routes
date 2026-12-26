#!/usr/bin/env python3
"""Offline tests for the FxTwitter wrapper (fixtures, no network).

Run: python3 tests/test_fxtwitter.py
"""
import io
import json
import os
import sys
import unittest
import urllib.error
from contextlib import redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin"))
import fxtwitter
import fxtwitter_cli as fx
import x_display


def status_obj(**over):
    s = {
        "type": "status",
        "id": "1001",
        "url": "https://x.com/Example_User/status/1001",
        "text": "22:00〜はこちら https://t.co/abc",
        "created_at": "Mon Dec 15 12:00:00 +0000 2026",
        "created_timestamp": 1797336000,
        "likes": 10, "reposts": 2, "quotes": 1, "replies": 3,
        "views": 1000, "bookmarks": 4,
        "author": {"id": "9", "name": "Example User", "screen_name": "Example_User",
                   "avatar_url": "https://example.com/a.jpg"},
        "lang": "ja",
        "possibly_sensitive": False,
        "raw_text": {"text": "x", "facets": [
            {"type": "url", "replacement": "https://youtube.com/live/xyz"}]},
        "media": {"photos": [{"id": "p1", "type": "photo",
                              "url": "https://pbs.twimg.com/media/p1.jpg",
                              "width": 800, "height": 600, "altText": "告知画像"}]},
        "quote": {
            "type": "status", "id": "900",
            "url": "https://x.com/nijisanji_app/status/900",
            "text": "公式告知", "created_at": "Mon Dec 15 11:00:00 +0000 2026",
            "author": {"name": "にじさんじ公式", "screen_name": "nijisanji_app"},
            "raw_text": {"facets": [
                {"type": "url", "replacement": "https://example.com/event"}]},
        },
        "replying_to": {"screen_name": "Example_User", "status": "999",
                        "url": "https://x.com/Example_User/status/999"},
        "reposted_by": {"id": "8", "name": "Other User", "screen_name": "Other_User"},
    }
    s.update(over)
    return s


class FakeResp:
    def __init__(self, body):
        self._body = body.encode() if isinstance(body, str) else body
    def read(self):
        return self._body
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False


class WrapperTest(unittest.TestCase):
    def setUp(self):
        self._urlopen = fxtwitter._urlopen
        self._sleep = fxtwitter._sleep
        fxtwitter._sleep = lambda s: None

    def tearDown(self):
        fxtwitter._urlopen = self._urlopen
        fxtwitter._sleep = self._sleep

    def serve(self, handler):
        fxtwitter._urlopen = lambda req, timeout=30: handler(req.full_url)

    def test_normalize_keeps_decision_fields(self):
        p = fxtwitter.normalize_post(status_obj())
        self.assertEqual(p["id"], "1001")
        self.assertEqual(p["author_name"], "Example User")
        self.assertEqual(p["screen_name"], "Example_User")
        self.assertIn("https://youtube.com/live/xyz", p["urls"])
        self.assertEqual(p["quote"]["author_name"], "にじさんじ公式")
        self.assertIn("https://example.com/event", p["quote"]["urls"])
        self.assertEqual(p["media"]["photos"][0]["alt_text"], "告知画像")
        self.assertFalse(p["possibly_sensitive"])
        self.assertEqual(p["counts"]["likes"], 10)
        self.assertEqual(p["replying_to"]["status_id"], "999")
        self.assertEqual(p["reposted_by"]["screen_name"], "Other_User")
        self.assertNotIn("raw", p)  # raw is opt-in
        # created_at is machine-readable ISO 8601 JST, not a display
        # string; display formatting belongs to x_display/display_line.
        self.assertEqual(p["created_at"], "2026-12-15T21:00:00+09:00")
        self.assertEqual(p["created_timestamp"], 1797336000)
        # Quote fixture has no created_timestamp upstream: derived.
        self.assertEqual(p["quote"]["created_at"],
                         "2026-12-15T20:00:00+09:00")
        self.assertEqual(p["quote"]["created_timestamp"], 1797332400)
        self.assertIn("12/15 Tue 21:00 JST", fxtwitter.display_line(p))

    def test_created_at_iso_renders_without_timestamp(self):
        # Regression (fx#6): even if created_timestamp is lost, the
        # compact display must read the ISO created_at, not 時刻不明.
        p = fxtwitter.normalize_post(status_obj())
        p["created_timestamp"] = None
        text = "\n".join(x_display.render_post(p))
        self.assertNotIn("時刻不明", text)
        self.assertIn("12/15 21:00", text)

    def test_raw_opt_in_and_sensitive(self):
        s = status_obj(possibly_sensitive=True)
        p = fxtwitter.normalize_post(s, raw=True)
        self.assertTrue(p["possibly_sensitive"])
        self.assertIs(p["raw"], s)

    def test_article_blocks(self):
        s = status_obj(article={
            "id": "a1", "title": "記事題", "preview_text": "予告",
            "content": {"blocks": [{"text": "一段落"}, {"text": ""},
                                   {"text": "二段落"}]},
            "cover_media": {"media_info": {
                "original_img_url": "https://example.com/cover.jpg"}},
        })
        p = fxtwitter.normalize_post(s)
        self.assertEqual(p["article"]["title"], "記事題")
        self.assertEqual(p["article"]["text"], "一段落\n\n二段落")
        self.assertEqual(p["article"]["text_format"], "markdown-lite")
        self.assertEqual(p["article"]["cover_url"], "https://example.com/cover.jpg")

    def test_article_markdown_lite(self):
        # Headings/lists/quotes/code/images/links keep their context.
        s = status_obj(article={
            "id": "a1", "title": "記事題", "preview_text": "予告",
            "created_at": "2026-12-02T07:19:48.000Z",
            "modified_at": "2026-12-03T07:19:48.000Z",
            "content": {
                "blocks": [
                    {"type": "header-two", "text": "見出し"},
                    {"type": "unstyled", "text": "本文リンク",
                     "entityRanges": [{"key": 0, "offset": 2, "length": 3}],
                     "inlineStyleRanges": [{"offset": 0, "length": 2,
                                            "style": "Bold"}]},
                    {"type": "unordered-list-item", "text": "項目A"},
                    {"type": "ordered-list-item", "text": "手順1"},
                    {"type": "ordered-list-item", "text": "手順2"},
                    {"type": "blockquote", "text": "引用文"},
                    {"type": "atomic", "text": " ",
                     "entityRanges": [{"key": 1, "offset": 0, "length": 1}]},
                    {"type": "atomic", "text": " ",
                     "entityRanges": [{"key": 2, "offset": 0, "length": 1}]},
                    {"type": "atomic", "text": " ",
                     "entityRanges": [{"key": 3, "offset": 0, "length": 1}]},
                ],
                "entityMap": [
                    {"key": 0, "value": {"type": "LINK", "data": {
                        "url": "https://example.com/"}}},
                    {"key": 1, "value": {"type": "MARKDOWN", "data": {
                        "markdown": "```\ncode()\n```"}}},
                    {"key": 2, "value": {"type": "MEDIA", "data": {
                        "mediaItems": [{"mediaId": "42"}]}}},
                    {"key": 3, "value": {"type": "DIVIDER", "data": {}}},
                ],
            },
            "media_entities": [{"media_id": "42", "media_info": {
                "original_img_url": "https://example.com/img.jpg"}}],
        })
        a = fxtwitter.normalize_post(s)["article"]
        self.assertEqual(a["created_at"], "2026-12-02T16:19:48+09:00")
        self.assertEqual(a["modified_at"], "2026-12-03T16:19:48+09:00")
        for frag in ["### 見出し", "**本文**[リンク](https://example.com/)",
                     "- 項目A", "1. 手順1", "2. 手順2", "> 引用文",
                     "```\ncode()\n```",
                     "![画像](https://example.com/img.jpg)", "---"]:
            self.assertIn(frag, a["text"])

    def test_project_readable_post_and_thread(self):
        post = fxtwitter.normalize_post(status_obj())
        proj = x_display.project_readable(post)
        self.assertEqual(proj["kind"], "post")
        self.assertEqual(proj["body_format"], "plain")
        self.assertEqual(proj["start_at"], proj["last_at"])
        self.assertEqual(proj["counts_basis"], "single_post")
        self.assertEqual(proj["counts"]["likes"], 10)

        older = fxtwitter.normalize_post(status_obj(
            id="1", created_at="Mon Dec 15 10:00:00 +0000 2026",
            created_timestamp=1797328800, likes=3, views=100))
        newer = fxtwitter.normalize_post(status_obj(
            id="2", created_at="Mon Dec 15 12:00:00 +0000 2026",
            created_timestamp=1797336000, likes=50, views=80))
        thread = x_display.project_readable([older, newer])
        self.assertEqual(thread["kind"], "thread")
        self.assertEqual(thread["counts_basis"], "thread_max")
        # Per-metric maximum, replies null by design.
        self.assertEqual(thread["counts"]["likes"], 50)
        self.assertEqual(thread["counts"]["views"], 100)
        self.assertIsNone(thread["counts"]["replies"])
        self.assertLess(thread["start_at"], thread["last_at"])
        self.assertEqual(thread["post_count"], 2)

    def test_v1_replying_shape(self):
        s = status_obj(replying_to="Example_User", replying_to_status="998")
        p = fxtwitter.normalize_post(s)
        self.assertEqual(p["replying_to"]["screen_name"], "Example_User")
        self.assertEqual(p["replying_to"]["status_id"], "998")

    def test_get_post_by_url(self):
        self.serve(lambda url: FakeResp(json.dumps({"status": status_obj()})))
        p = fxtwitter.get_post("https://x.com/Example_User/status/1001")
        self.assertEqual(p["id"], "1001")

    def test_statuses_pagination_and_stop(self):
        page1 = {"results": [status_obj(id="3"), status_obj(id="2")],
                 "cursor": {"bottom": "c1"}}
        page2 = {"results": [status_obj(id="1")], "cursor": {"bottom": "c2"}}
        self.serve(lambda url: FakeResp(json.dumps(
            page2 if "cursor=c1" in url else page1)))
        posts = fxtwitter.get_statuses("Example_User", count=100)
        self.assertEqual([p["id"] for p in posts], ["3", "2", "1"])
        # All-known first page stops pagination.
        posts = fxtwitter.get_statuses("Example_User", count=100,
                                       stop_ids={"3", "2"})
        self.assertEqual([p["id"] for p in posts], ["3", "2"])

    def test_stop_ids_do_not_consume_count(self):
        # Known posts mixed into page 1 must not eat the count quota:
        # pagination continues to page 2 for the remaining new posts.
        page1 = {"results": [status_obj(id="5"), status_obj(id="4"),
                             status_obj(id="3")],
                 "cursor": {"bottom": "c1"}}
        page2 = {"results": [status_obj(id="2"), status_obj(id="1")],
                 "cursor": {"bottom": "c2"}}
        self.serve(lambda url: FakeResp(json.dumps(
            page2 if "cursor=c1" in url else page1)))
        posts = fxtwitter.get_statuses("Example_User", count=3,
                                       stop_ids={"4", "3"})
        self.assertEqual([p["id"] for p in posts],
                         ["5", "4", "3", "2", "1"])

    def test_invalid_json_is_typed_error(self):
        self.serve(lambda url: FakeResp("not json"))
        with self.assertRaises(fxtwitter.FxTwitterError):
            fxtwitter.get_post("1001")

    def test_control_chars_stripped(self):
        import x_display
        lines = x_display.render_post(
            {"id": "1", "author_name": "a\x1b[31m",
             "text": "hi\x1b[2J\x07bye", "counts": {}})
        joined = "\n".join(lines)
        self.assertNotIn("\x1b", joined)
        self.assertNotIn("\x07", joined)

    def test_feed_own_filter(self):
        xml = """<rss><channel>
        <item><title>本人</title><link>https://x.com/example_feed/status/11</link>
        <description>desc1</description><pubDate>Mon, 15 Dec 2026 12:00:00 GMT</pubDate></item>
        <item><title>他人RP</title><link>https://x.com/other/status/12</link>
        <description>desc2</description><pubDate>Mon, 15 Dec 2026 11:00:00 GMT</pubDate></item>
        </channel></rss>"""
        self.serve(lambda url: FakeResp(xml))
        items = fxtwitter.get_feed("example_feed", count=10, own=True)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], "11")
        self.assertEqual(items[0]["desc"], "desc1")
        self.assertEqual(items[0]["created_at"],
                         "2026-12-15T21:00:00+09:00")

    def test_retry_transient_404_then_success(self):
        calls = {"n": 0}
        def handler(url):
            calls["n"] += 1
            if calls["n"] == 1:
                raise urllib.error.HTTPError(url, 404, "nf", {}, None)
            return FakeResp(json.dumps({"status": status_obj()}))
        self.serve(handler)
        self.assertEqual(fxtwitter.get_post("1001")["id"], "1001")
        self.assertEqual(calls["n"], 2)

    def test_challenge_fails_fast_and_429_not_retried(self):
        self.serve(lambda url: FakeResp("<title>Just a moment...</title>"))
        with self.assertRaises(fxtwitter.FxChallengeError):
            fxtwitter.get_post("1001")
        calls = {"n": 0}
        def handler(url):
            calls["n"] += 1
            raise urllib.error.HTTPError(url, 429, "slow", {}, None)
        self.serve(handler)
        with self.assertRaises(fxtwitter.FxHTTPError) as cm:
            fxtwitter.get_post("1001")
        self.assertEqual(cm.exception.status, 429)
        self.assertEqual(calls["n"], 1)

    def test_cli_detail_envelope_json(self):
        self.serve(lambda url: FakeResp(json.dumps({"status": status_obj()})))
        out = io.StringIO()
        with redirect_stdout(out):
            rc = fx.cmd_detail(type("A", (), {"id": "1001", "raw": False,
                                              "json": True})())
        self.assertEqual(rc, 0)
        d = json.loads(out.getvalue())
        self.assertEqual(d["envelope"]["source"], "fxtwitter status")
        self.assertEqual(d["envelope"]["returned"], 1)
        post = d["items"][0]
        for k in ["id", "url", "author_name", "screen_name", "text", "urls",
                  "created_at", "quote", "reposted_by", "conversation_id"]:
            self.assertIn(k, post)
        self.assertNotIn("raw", post)

    def test_statuses_buffer_no_refetch_past_timeline_end(self):
        # Timeline has 2 posts; paging past the end must not refetch
        # the same window, neither within one call nor from buffer.
        import tempfile
        calls = {"n": 0}
        def handler(url):
            calls["n"] += 1
            return FakeResp(json.dumps(
                {"results": [status_obj(id="2"), status_obj(id="1")]}))
        self.serve(handler)
        old_buffer = fx._BUFFER
        with tempfile.TemporaryDirectory() as d:
            fx._BUFFER = x_display.Buffer(os.path.join(d, "buffer.json"))
            try:
                def args(offset, count):
                    return type("A", (), {
                        "handle": "Example_User", "raw": False,
                        "json": True, "stop_file": None, "exclude_id": None,
                        "offset": offset, "count": count,
                        "force_refresh": False, "max_age": None})()
                for offset, count in [(10, 5), (10, 5), (0, 5)]:
                    out = io.StringIO()
                    with redirect_stdout(out):
                        self.assertEqual(fx.cmd_statuses(args(offset, count)), 0)
                # One fetch total: later calls reuse the buffered window.
                self.assertEqual(calls["n"], 1)
                # Asking for a wider window does refetch, once.
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(fx.cmd_statuses(args(30, 5)), 0)
                self.assertEqual(calls["n"], 2)
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(fx.cmd_statuses(args(30, 5)), 0)
                self.assertEqual(calls["n"], 2)
            finally:
                fx._BUFFER = old_buffer

    def test_conversation_id_when_upstream_supplies(self):
        p = fxtwitter.normalize_post(status_obj(conversation_id="555"))
        self.assertEqual(p["conversation_id"], "555")
        p2 = fxtwitter.normalize_post(status_obj())
        self.assertIsNone(p2["conversation_id"])

    def test_compact_display_rules(self):
        post = fxtwitter.normalize_post(status_obj(
            possibly_sensitive=True, likes=5600, reposts=78_000))
        result = x_display.slice_result("fxtwitter statuses", [post], count=5)
        text = x_display.render_result(result)
        self.assertIn("likes=5.6k", text)
        self.assertIn("reposts=78k", text)
        self.assertIn("[NSFW?]", text)
        self.assertIn("repost:Other User", text)
        self.assertIn("返信先:@Example_User", text)
        self.assertIn("youtube.com/live/xyz", text)  # t.co replaced
        self.assertNotIn("t.co/abc", text)
        self.assertIn("引用", text)
        self.assertIn("[画像] 告知画像", text)
        self.assertNotIn("x.com/Example_User/status/1001", text)

    def test_format_count_and_when(self):
        self.assertEqual(x_display.format_count(123), "123")
        self.assertEqual(x_display.format_count(5600), "5.6k")
        self.assertEqual(x_display.format_count(78_000), "78k")
        self.assertEqual(x_display.format_count(980_000), "980k")
        self.assertEqual(x_display.format_count(1_200_000), "1.2m")
        from datetime import datetime
        now = datetime(2026, 12, 16, 15, 0, tzinfo=x_display.JST)
        self.assertEqual(x_display.format_when(
            datetime(2026, 12, 16, 7, 1, tzinfo=x_display.JST), now), "07:01")
        self.assertEqual(x_display.format_when(
            datetime(2026, 12, 15, 23, 40, tzinfo=x_display.JST), now),
            "12/15 23:40")
        self.assertEqual(x_display.format_when(
            datetime(2025, 12, 15, 23, 40, tzinfo=x_display.JST), now),
            "2025/12/15 23:40")

    def test_article_title_body_140(self):
        post = fxtwitter.normalize_post(status_obj(article={
            "id": "a1", "title": "題" * 50,
            "content": {"blocks": [{"text": "文" * 300}]}}))
        text = "\n".join(x_display.render_post(post))
        body_line = [l for l in text.splitlines() if "[記事]" in l][0]
        self.assertLessEqual(len(body_line.strip().split("…")[0]), 141)
        self.assertIn("全文", body_line)

    def test_slice_dropped_and_continuation(self):
        items = [{"id": str(i)} for i in range(7)] + [{"id": "3"}]
        r = x_display.slice_result("example search", items, count=5,
                                   exclude_ids={"1"})
        self.assertEqual(r["envelope"]["dropped"],
                         {"duplicate": 1, "excluded": 1})
        self.assertEqual(r["envelope"]["returned"], 5)
        self.assertEqual(r["envelope"]["continuation"], "--offset 5")


if __name__ == "__main__":
    unittest.main(verbosity=2)
