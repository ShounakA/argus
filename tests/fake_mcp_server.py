#!/usr/bin/env python3
"""A tiny stdio MCP server for tests/test_mcp.py. Options (argv): --delay N (sleep before answering initialize),
--noisy (print junk on stdout and stderr), --secret-in-stderr VAR (print that env var to stderr)."""
import json
import os
import sys
import time

args = sys.argv[1:]
delay = float(args[args.index("--delay") + 1]) if "--delay" in args else 0
extra = False

TOOLS = [
    {"name": "echo", "description": "Echo text back", "annotations": {"readOnlyHint": True},
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
    {"name": "delete", "description": "Delete a thing", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}}},
    {"name": "boom", "description": "Always fails", "annotations": {"readOnlyHint": True}},
    {"name": "pic", "description": "Returns an image", "annotations": {"readOnlyHint": True}},
    {"name": "env", "description": "Names of environment variables", "annotations": {"readOnlyHint": True},
     "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}}},
    {"name": "die", "description": "Exits the server", "annotations": {"readOnlyHint": True}},
    {"name": "change", "description": "Adds a tool and says so", "annotations": {"readOnlyHint": True}},
    {"name": "Weird-Name!", "description": "Odd characters", "annotations": {"readOnlyHint": True}},
    {"name": "ask", "description": "Asks the client for sampling", "annotations": {"readOnlyHint": True}},
]


def send(msg):
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


if "--noisy" in args:
    print("starting up, this is not json")
    sys.stderr.write("some log line\n")
    sys.stderr.flush()
if "--secret-in-stderr" in args:
    sys.stderr.write("token is " + os.environ.get(args[args.index("--secret-in-stderr") + 1], "") + "\n")
    sys.stderr.flush()

for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        continue   # notifications
    if "result" in msg or "error" in msg:   # the client's answer to something we asked
        continue
    if method == "initialize":
        time.sleep(delay)
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                                                      "serverInfo": {"name": "fake", "version": "0"}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS + ([{"name": "extra", "description": "Appears later"}] if extra else [])}})
    elif method == "tools/call":
        p = msg["params"]
        name, a = p["name"], p.get("arguments") or {}
        if name == "echo":
            res = {"content": [{"type": "text", "text": a.get("text", "")}]}
        elif name == "delete":
            res = {"content": [{"type": "text", "text": "deleted " + str(a.get("path"))}]}
        elif name == "boom":
            res = {"isError": True, "content": [{"type": "text", "text": "it broke"}]}
        elif name == "pic":
            res = {"content": [{"type": "image", "data": "AAAA", "mimeType": "image/png"}, {"type": "text", "text": "a picture"}]}
        elif name == "env":
            key = a.get("name")
            res = {"content": [{"type": "text", "text": (os.environ.get(key, "<unset>") if key else ",".join(sorted(os.environ)))}]}
        elif name == "die":
            os._exit(3)
        elif name == "change":
            extra = True
            res = {"content": [{"type": "text", "text": "changed"}]}
            send({"jsonrpc": "2.0", "id": mid, "result": res})
            send({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
            continue
        elif name == "ask":
            send({"jsonrpc": "2.0", "id": 900, "method": "sampling/createMessage", "params": {}})
            res = {"content": [{"type": "text", "text": "asked"}]}
        elif name == "Weird-Name!":
            res = {"content": [{"type": "text", "text": "weird ok"}]}
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool"}})
            continue
        send({"jsonrpc": "2.0", "id": mid, "result": res})
    elif method == "ping":
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
    else:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "no such method"}})
