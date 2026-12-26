#!/usr/bin/env python3
"""FxTwitter CLI: thin shell over bin/fxtwitter.py (the wrapper core).

For agent and shell use. Scripts import bin/fxtwitter.py
and use structured data with typed errors instead of this CLI.

Commands (all share the common envelope + compact display):
  feed HANDLE [--count 5] [--offset N] [--own] [--json] [--raw]
  status ID [--json] [--raw]
  detail ID [--json] [--raw]        (same form as status)
  statuses HANDLE [--count 5] [--offset N] [--json] [--stop-file PATH]
                  [--exclude-id ID] [--max-age SEC] [--purpose TEXT]

Default output is compact text: one envelope header line, then one
block per post. --json prints {"envelope": ..., "items": [...]}.
--raw additionally attaches upstream objects (explicit opt-in).
Offset paging reads a short-lived (~15 min) buffer, no refetch.
Search/list commands were removed 2026-12-15 (upstream unavailable);
keyword search and list timelines need a session route and are out of scope here.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fxtwitter
import x_display

_STATE_DIR = os.environ.get(
    "FXTWITTER_CLI_STATE_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "state"))
_BUFFER = x_display.Buffer(os.path.join(_STATE_DIR, "buffer.json"))


def _emit(result, args):
    if getattr(args, "json", False) or getattr(args, "raw", False):
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(x_display.render_result(result))
    return 0


def _fail(exc):
    print(f"# エラー: {exc}", file=sys.stderr)
    return 2


def _buffered(key, args, fetch):
    """Return (payload, from_buffer). payload: items/complete/reason/notes/error."""
    if not getattr(args, "force_refresh", False):
        entry = _BUFFER.get(key, max_age=getattr(args, "max_age", None))
        if entry is not None:
            return entry, True
    payload = fetch()
    _BUFFER.put(key, payload)
    return payload, False


def _result(source, payload, args, target, from_buffer):
    notes = list(payload.get("notes") or [])
    if from_buffer:
        notes.append("バッファから（再取得なし）")
    return x_display.slice_result(
        source, payload.get("items") or [], count=args.count,
        offset=args.offset, exclude_ids=getattr(args, "exclude_ids", None),
        complete=payload.get("complete", True),
        complete_reason=payload.get("complete_reason"), notes=notes,
        fetched_at=payload.get("fetched_at"), target=target,
        error=payload.get("error"),
        total_fetched=payload.get("total_fetched"))


def cmd_feed(args):
    key = _BUFFER.key("fxtwitter", "feed", args.handle, args.own, args.raw)
    def fetch():
        items = fxtwitter.get_feed(args.handle, count=90, own=args.own,
                                   raw=args.raw)
        return {"items": items, "fetched_at": x_display.iso_jst(),
                "complete": True,
                "notes": ["feedは痩せた項目（カウント・引用・メディア・NSFW判定不明）"]}
    try:
        payload, from_buffer = _buffered(key, args, fetch)
    except Exception as e:
        return _fail(e)
    return _emit(_result("fxtwitter feed", payload, args, args.handle,
                         from_buffer), args)


def _cmd_one(args):
    try:
        post = fxtwitter.get_post(args.id, raw=args.raw)
    except Exception as e:
        return _fail(e)
    notes = []
    if post.get("conversation_id") is None:
        notes.append("conversation_id不明（上流が返さない）")
    result = x_display.slice_result(
        "fxtwitter status", [post], count=1, offset=0, notes=notes,
        target=str(args.id))
    return _emit(result, args)


def cmd_status(args):
    return _cmd_one(args)


def cmd_detail(args):
    return _cmd_one(args)


def cmd_statuses(args):
    stop_errors = []
    stop_ids = fxtwitter.load_stop_ids(args.stop_file, errors=stop_errors)
    args.exclude_ids = set(args.exclude_id or []) | stop_ids
    key = _BUFFER.key("fxtwitter", "statuses", args.handle, args.raw,
                      sorted(stop_ids))
    def fetch():
        want = max(20, args.offset + args.count)
        posts, error = fxtwitter.get_statuses_partial(
            args.handle, count=want, stop_ids=stop_ids, raw=args.raw)
        if error is not None and not posts:
            raise error
        notes = list(stop_errors)
        if any(p.get("conversation_id") is None for p in posts):
            notes.append("conversation_id不明（上流が返さない）")
        return {"items": posts, "fetched_at": x_display.iso_jst(),
                "window": want,
                "complete": error is None,
                "complete_reason": (f"途中失敗: {error}" if error else None),
                "error": (str(error) if error else None), "notes": notes}
    try:
        payload, from_buffer = _buffered(key, args, fetch)
    except Exception as e:
        return _fail(e)
    # Refetch only when this call asks for a wider window than the one
    # already fetched. Fewer items than offset+count can also mean the
    # timeline ended (or a stop page ended it); refetching the same
    # window would just repeat that result. Old buffers without a
    # window fall back to their item count, so they refetch once and
    # then carry a window.
    want = max(20, args.offset + args.count)
    stored_window = payload.get("window")
    if stored_window is None:
        stored_window = len(payload.get("items") or [])
    if len(payload.get("items") or []) < args.offset + args.count \
            and stored_window < want \
            and payload.get("complete", True):
        args.force_refresh = True
        try:
            payload, from_buffer = _buffered(key, args, fetch)
        except Exception as e:
            return _fail(e)
    return _emit(_result("fxtwitter statuses", payload, args, args.handle,
                         from_buffer), args)


def _common(p, count_default=5):
    p.add_argument("--count", type=int, default=count_default)
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--json", action="store_true")
    p.add_argument("--raw", action="store_true")
    p.add_argument("--max-age", type=float, default=None,
                   help="buffer freshness requirement in seconds")
    p.add_argument("--purpose", default=None)
    p.add_argument("--force-refresh", action="store_true")


def main(argv=None):
    p = argparse.ArgumentParser(description="FxTwitter reader (no account needed)")
    sub = p.add_subparsers(required=True)
    f = sub.add_parser("feed"); f.add_argument("handle")
    f.add_argument("--own", action="store_true")
    _common(f); f.set_defaults(fn=cmd_feed)
    for name in ("status", "detail"):
        s = sub.add_parser(name); s.add_argument("id")
        s.add_argument("--json", action="store_true")
        s.add_argument("--raw", action="store_true")
        s.set_defaults(fn=cmd_status if name == "status" else cmd_detail)
    st = sub.add_parser("statuses"); st.add_argument("handle")
    st.add_argument("--stop-file", action="append", default=[])
    st.add_argument("--exclude-id", action="append", default=[])
    _common(st); st.set_defaults(fn=cmd_statuses)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
