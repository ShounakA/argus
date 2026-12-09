#!/usr/bin/env python3
"""
Gus A2A listener — receives messages from other agents over the A2A protocol (JSON-RPC 2.0 over HTTP).

  GET  /.well-known/agent-card.json   public agent card (nothing sensitive in it)
  POST /                              message/send, tasks/get, tasks/cancel  (Authorization: Bearer <peer token>)

It does no thinking: it authenticates the peer, validates and rate-limits the message, queues it in the task store
(a2a_store.py) and returns a Task. The daemon picks tasks up (Daemon.poll_a2a), runs the model with a read-only
toolset and records the reply, which the peer fetches with tasks/get (or receives directly with blocking=true).

Binds 127.0.0.1 only. To reach it from other devices, front it with `tailscale serve` (see README): tailnet-only
and TLS, with no extra interface exposed by this process.
"""
import hashlib
import hmac
import json
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import a2a_store  # noqa: E402
from a2a_store import A2AStore  # noqa: E402
import settings  # noqa: E402

MAX_BODY = 64 * 1024
MAX_TEXT = 4000
HOPS_KEY = "gus.hops"


def log(msg):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} [a2a] {msg}", flush=True)


def load_config():
    return settings.load().get("a2a") or {}


def authenticate(header, peers):
    """Bearer token -> peer name, or None. Tokens are stored only as SHA-256 hashes; compared in constant time."""
    if not header or not header.startswith("Bearer "):
        return None
    digest = hashlib.sha256(header[7:].strip().encode()).hexdigest()
    found = None
    for name, p in (peers or {}).items():  # no early exit: timing doesn't reveal which peer matched
        if hmac.compare_digest(digest, str(p.get("token_sha256", ""))):
            found = name
    return found


def agent_card(cfg):
    base = (cfg.get("public_url") or f"http://127.0.0.1:{cfg.get('port', 7891)}").rstrip("/")
    return {
        "protocolVersion": "0.3.0", "name": "Gus", "version": "1.0.0",
        "description": "A personal assistant agent. Answers questions with read-only tools (time, web search, "
                       "notes, task list). It does not take actions for other agents.",
        "url": base + "/", "preferredTransport": "JSONRPC",
        "capabilities": {"streaming": False, "pushNotifications": False, "stateTransitionHistory": False},
        "defaultInputModes": ["text/plain"], "defaultOutputModes": ["text/plain"],
        "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}, "security": [{"bearer": []}],
        "skills": [{"id": "assist", "name": "Ask Gus", "tags": ["assistant", "research"],
                    "description": "Ask a question or request a lookup; get a text answer."}],
    }


def task_json(t):
    """Store record -> A2A Task object."""
    state = t["state"]
    task = {"kind": "task", "id": t["id"], "contextId": t["context_id"],
            "status": {"state": state, "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t["updated"]))}}
    if t.get("reply") is not None:
        part = {"kind": "text", "text": t["reply"]}
        if state == "completed":
            task["artifacts"] = [{"artifactId": t["id"] + "-reply", "name": "reply", "parts": [part]}]
        elif state == "failed":
            task["status"]["message"] = {"kind": "message", "role": "agent", "messageId": t["id"] + "-err",
                                         "parts": [part]}
    return task


class RpcError(Exception):
    def __init__(self, code, message, http=200):
        super().__init__(message)
        self.code, self.http = code, http


def _sanitize_id(v):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", v)[:64] if isinstance(v, str) and v.strip() else None


def handle_send(peer, params, cfg, store):
    msg = params.get("message")
    if not isinstance(msg, dict) or msg.get("role") != "user":
        raise RpcError(-32602, "params.message must be an object with role 'user'")
    parts = msg.get("parts")
    if not isinstance(parts, list):
        raise RpcError(-32602, "message.parts must be a list")
    texts = [p["text"] for p in parts if isinstance(p, dict) and p.get("kind", "text") == "text"
             and isinstance(p.get("text"), str)]
    text = "\n".join(texts).strip()
    if not text:
        raise RpcError(-32602, "message needs at least one text part (other part types are not supported)")
    if len(text) > MAX_TEXT:
        raise RpcError(-32602, f"message too long (max {MAX_TEXT} characters)")
    meta = msg.get("metadata") if isinstance(msg.get("metadata"), dict) else {}
    hops = meta.get(HOPS_KEY, meta.get("argus.hops", 0))   # the old key, still sent by older peers
    hops = hops if isinstance(hops, int) and not isinstance(hops, bool) and hops >= 0 else 0
    if hops > int(cfg.get("max_hops", 3)):
        raise RpcError(-32010, "hop limit reached: this message has been relayed too many times")
    try:
        task, created = store.create(
            peer, text, context_id=_sanitize_id(msg.get("contextId")), message_id=_sanitize_id(msg.get("messageId")),
            hops=hops, rate_per_min=int(cfg.get("rate_per_min", 10)), max_pending=int(cfg.get("max_pending", 10)))
    except a2a_store.Refused as exc:
        raise RpcError(-32029, str(exc), http=429)
    if created:
        log(f"task {task['id'][:8]} from {peer}: {len(text)} chars, hops={hops}")
    blocking = (params.get("configuration") or {}).get("blocking") is True
    if blocking:
        deadline = time.time() + float(cfg.get("blocking_wait_sec", 25))
        while task["state"] not in a2a_store.TERMINAL and time.time() < deadline:
            time.sleep(0.5)
            task = store.get(task["id"], peer) or task
    return task_json(task)


def handle_rpc(peer, body, cfg, store):
    """JSON-RPC request dict -> response dict. Raises RpcError."""
    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or not isinstance(body.get("method"), str):
        raise RpcError(-32600, "not a JSON-RPC 2.0 request")
    params = body.get("params") if isinstance(body.get("params"), dict) else {}
    method = body["method"]
    if method == "message/send":
        result = handle_send(peer, params, cfg, store)
    elif method in ("tasks/get", "tasks/cancel"):
        tid = params.get("id")
        t = (store.get(tid, peer) if method == "tasks/get" else store.cancel(tid, peer)) \
            if isinstance(tid, str) else None
        if t is None:
            raise RpcError(-32001, "task not found")
        result = task_json(t)
    elif method in ("message/stream", "tasks/resubscribe", "tasks/pushNotificationConfig/set"):
        raise RpcError(-32004, "not supported: this agent does not stream or push; poll with tasks/get")
    else:
        raise RpcError(-32601, "method not found")
    return {"jsonrpc": "2.0", "id": body.get("id"), "result": result}


class Handler(BaseHTTPRequestHandler):
    server_version = "Gus-A2A"
    timeout = 15  # a stalled client can't hold a thread forever

    def log_message(self, fmt, *args):
        log(f"{self.address_string()} {fmt % args}")

    def _send(self, code, obj, headers=()):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        cfg = load_config()
        if cfg.get("enabled") and self.path.split("?")[0] in ("/.well-known/agent-card.json",
                                                              "/.well-known/agent.json"):
            return self._send(200, agent_card(cfg))
        self._send(404, {"error": "not found"})

    def do_POST(self):
        cfg = load_config()
        if not cfg.get("enabled") or self.path.split("?")[0] not in ("/", ""):
            return self._send(404, {"error": "not found"})
        peer = authenticate(self.headers.get("Authorization"), cfg.get("peers"))
        if not peer:
            log(f"rejected request from {self.address_string()}: bad or missing token")
            return self._send(401, {"error": "unauthorized"}, [("WWW-Authenticate", "Bearer")])
        try:
            length = int(self.headers.get("Content-Length") or -1)
        except ValueError:
            length = -1
        if length < 0:
            return self._send(411, {"error": "Content-Length required"})
        if length > MAX_BODY:
            return self._send(413, {"error": "request too large"})
        req_id = None
        try:
            try:
                body = json.loads(self.rfile.read(length) or b"null")
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise RpcError(-32700, "parse error")
            req_id = body.get("id") if isinstance(body, dict) else None
            self._send(200, handle_rpc(peer, body, cfg, self.store))
        except RpcError as exc:
            self._send(exc.http, {"jsonrpc": "2.0", "id": req_id, "error": {"code": exc.code, "message": str(exc)}})
        except Exception as exc:  # never leak internals to a peer
            log(f"internal error: {exc!r}")
            self._send(500, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": "internal error"}})


def make_server(port, host="127.0.0.1", store=None):
    """The listener. `store` is where tasks are queued (the real data/ by default; a test passes its own)."""
    handler = type("BoundHandler", (Handler,), {"store": store or A2AStore()})
    srv = ThreadingHTTPServer((host, port), handler)
    srv.daemon_threads = True
    return srv


def main():
    port = int(load_config().get("port", 7891))
    srv = make_server(port)
    log(f"listening on 127.0.0.1:{port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
