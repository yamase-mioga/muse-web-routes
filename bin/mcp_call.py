#!/usr/bin/env python3
"""Keyless MCP caller for DeepWiki and Parallel (read-only tools only).

Why curl: these servers answer with chunked SSE bodies that Python's
http.client can fail to read through some proxies (IncompleteRead on the
first large data line, measured 2026-11-27), while curl reads them
reliably. No redirects are followed and nothing is retried: on a rate
limit or error, stop and report instead of replaying the call.

Usage:
  mcp_call.py deepwiki list-tools
  mcp_call.py deepwiki call read_wiki_structure '{"repoName": "owner/repo"}'
  mcp_call.py parallel call web_search '{"objective": "...", "search_queries": ["..."]}'

Only the allowlisted read-only tools below can be called. Adding a tool
is a review decision, not a runtime option.
"""

import json
import subprocess
import sys

SERVERS = {
    "deepwiki": {
        "endpoint": "https://mcp.deepwiki.com/mcp",
        "tools": {"read_wiki_structure", "read_wiki_contents", "ask_wiki_question"},
    },
    "parallel": {
        "endpoint": (
            "https://mcp.parallel.ai/mcp?tools=web_search,web_fetch,"
            "web_decisions,image_search,find_verticals,search_vertical"
        ),
        "tools": {
            "web_search", "web_fetch", "web_decisions",
            "image_search", "find_verticals", "search_vertical",
        },
    },
}

PROTOCOL = "2025-06-18"


class McpError(RuntimeError):
    pass


def _post(endpoint, payload, session_id=None):
    """One POST via curl. Returns (session_id, parsed_json_or_None)."""
    args = [
        "curl", "-sS", "--max-redirs", "0", "--max-time", "60",
        "-D", "-", "-X", "POST", endpoint,
        "-H", "Content-Type: application/json",
        "-H", "Accept: application/json, text/event-stream",
        "-H", f"MCP-Protocol-Version: {PROTOCOL}",
    ]
    if session_id:
        args += ["-H", f"Mcp-Session-Id: {session_id}"]
    args += ["--data-binary", "@-"]
    proc = subprocess.run(
        args, input=json.dumps(payload).encode(),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=70,
    )
    if proc.returncode != 0:
        raise McpError(f"curl failed: {proc.stderr.decode(errors='replace').strip()}")
    raw = proc.stdout.decode(errors="replace")
    head, _, body = raw.partition("\r\n\r\n")
    if not body and "\n\n" in raw:
        head, _, body = raw.partition("\n\n")
    status = head.splitlines()[0] if head.splitlines() else ""
    new_session = session_id
    for line in head.splitlines()[1:]:
        if line.lower().startswith("mcp-session-id:"):
            new_session = line.split(":", 1)[1].strip()
    if " 200" not in status and " 202" not in status:
        raise McpError(f"{status}: {body[:300]}")
    return new_session, _parse_body(body)


def _parse_body(body):
    body = body.strip()
    if not body:
        return None
    if body.startswith("{"):
        return json.loads(body)
    result = None
    for line in body.splitlines():
        if line.startswith("data:"):
            data = line[5:].strip()
            if data and data != "[DONE]":
                result = json.loads(data)
    return result


def call(server, method, params=None):
    cfg = SERVERS[server]
    session, init = _post(cfg["endpoint"], {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {
            "protocolVersion": PROTOCOL,
            "capabilities": {},
            "clientInfo": {"name": "mcp_call", "version": "1.0"},
        },
    })
    if init and "error" in init:
        raise McpError(f"initialize: {init['error']}")
    _post(cfg["endpoint"], {
        "jsonrpc": "2.0", "method": "notifications/initialized",
    }, session)
    _, resp = _post(cfg["endpoint"], {
        "jsonrpc": "2.0", "id": 2, "method": method, "params": params or {},
    }, session)
    if resp is None:
        raise McpError("empty response")
    if "error" in resp:
        raise McpError(str(resp["error"]))
    return resp.get("result")


def main(argv):
    if len(argv) < 3 or argv[1] not in SERVERS:
        print(__doc__, file=sys.stderr)
        return 2
    server, command = argv[1], argv[2]
    try:
        if command == "list-tools":
            result = call(server, "tools/list")
            for tool in result.get("tools", []):
                print(tool["name"])
        elif command == "call" and len(argv) == 5:
            tool = argv[3]
            if tool not in SERVERS[server]["tools"]:
                print(f"tool not allowlisted: {tool}", file=sys.stderr)
                return 2
            result = call(server, "tools/call", {
                "name": tool, "arguments": json.loads(argv[4]),
            })
            print(json.dumps(result, ensure_ascii=False, indent=2))
            if isinstance(result, dict) and result.get("isError"):
                return 1
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except (McpError, json.JSONDecodeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
