#!/usr/bin/env python3
"""
Argus tool gateway for claude_cli mode — a local MCP server (stdio) that gives Claude Code the typed, validated
Argus tools instead of raw file/shell access to Argus's own state.

The tools themselves live in tools/*.py and are shared with the custom harness (see toolkit.py). This file is
only the MCP protocol shim. It exposes the "mcp" surface: modules marked SURFACE = "harness" (bash, files, web,
skills, connectors) are never loaded here, because Claude Code has its own sandboxed equivalents and exposing
ours over MCP would bypass them.

Protocol: MCP over stdio, newline-delimited JSON-RPC 2.0 (no SDK dependency).
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import settings  # noqa: E402
import toolkit  # noqa: E402
from tool_api import Ctx  # noqa: E402

PROTOCOL_VERSION = "2025-06-18"
TOOLS = toolkit.load_tools("mcp", log=lambda m: print(m, file=sys.stderr))
CTX = Ctx(settings.load(), "mcp")


def _result(req_id, result):
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _error(req_id, code, message):
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle(msg):
    method, req_id = msg.get("method"), msg.get("id")
    if req_id is None:  # notification (e.g. notifications/initialized): no reply
        return None
    if method == "initialize":
        client_version = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL_VERSION
        return _result(req_id, {"protocolVersion": client_version, "capabilities": {"tools": {}},
                                "serverInfo": {"name": "argus", "version": "2.0"}})
    if method == "ping":
        return _result(req_id, {})
    if method == "tools/list":
        return _result(req_id, {"tools": [{"name": n, "description": d, "inputSchema": sch}
                                          for n, (_, d, sch) in TOOLS.items()]})
    if method == "tools/call":
        params = msg.get("params") or {}
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in TOOLS:
            return _error(req_id, -32602, f"unknown tool {name!r}")
        if not isinstance(args, dict):
            return _error(req_id, -32602, "arguments must be an object")
        text, is_err = toolkit.run_tool(name, args, CTX, TOOLS)
        return _result(req_id, {"content": [{"type": "text", "text": text}], "isError": is_err})
    return _error(req_id, -32601, f"method not found: {method}")


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            print(json.dumps(_error(None, -32700, "parse error")), flush=True)
            continue
        reply = handle(msg) if isinstance(msg, dict) else _error(None, -32600, "invalid request")
        if reply is not None:
            print(json.dumps(reply, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
