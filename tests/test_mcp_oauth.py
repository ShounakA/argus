#!/usr/bin/env python3
"""OAuth for MCP servers (bin/mcp_oauth.py + the HTTP transport): discovery from the 401, dynamic registration, PKCE,
`resource` on both requests, tokens only in the (stubbed) Keychain, refresh, a 401 mid-session, the 403 "not approved"
message, and what a failed sign-in looks like. One local server plays the MCP server and the authorization server.
No network beyond 127.0.0.1. Run: python3 -I tests/test_mcp_oauth.py"""
import base64
import hashlib
import json
import os
import socket
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
import argus_vault  # noqa: E402
import mcp_client  # noqa: E402
import mcp_oauth  # noqa: E402
import toolkit  # noqa: E402
from tool_api import Ctx, Paths  # noqa: E402

n = 0


def check(cond, what):
    global n
    assert cond, what
    n += 1


# --- the Keychain, stubbed ---
kc = {}
argus_vault.keychain_put = lambda name, secret: kc.__setitem__(name, secret)
argus_vault.keychain_delete = lambda name: kc.pop(name, None)


def _get(name):
    if name not in kc:
        raise argus_vault.VaultError("secret not found in Keychain")
    return kc[name]


argus_vault.keychain_get = _get

# --- the fake servers ---
S = {"approved": True, "registrations": 0, "tokens": {}, "refresh_tokens": {}, "codes": {}, "seq": 0, "log": [],
     "expires_in": 3600, "refresh_fails": False, "mcp_calls": 0}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, status, body, ctype="application/json", extra=()):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        for k, v in extra:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    @property
    def base(self):
        return f"http://127.0.0.1:{self.server.server_port}"

    def do_GET(self):
        p = urllib.parse.urlsplit(self.path).path
        if p == "/.well-known/oauth-protected-resource/mcp":
            self.reply(200, {"resource": self.base + "/mcp", "authorization_servers": [self.base], "scopes_supported": ["profile"]})
        elif p == "/.well-known/oauth-authorization-server":
            self.reply(200, {"issuer": self.base, "authorization_endpoint": self.base + "/authorize", "token_endpoint": self.base + "/token",
                             "registration_endpoint": self.base + "/register", "code_challenge_methods_supported": ["S256"],
                             "scopes_supported": ["profile", "offline_access"], "client_id_metadata_document_supported": True})
        else:
            self.reply(404, {})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        p = self.path
        if p == "/register":
            S["registrations"] += 1
            body = json.loads(raw)
            S["last_registration"] = body
            self.reply(201, {"client_id": f"dcr-client-{S['registrations']}"})
        elif p == "/token":
            f = dict(urllib.parse.parse_qsl(raw))
            S["log"].append(("token", f.get("grant_type"), f.get("resource")))
            if f.get("resource") != self.base + "/mcp":
                return self.reply(400, {"error": "invalid_target"})
            if f["grant_type"] == "authorization_code":
                c = S["codes"].pop(f.get("code"), None)
                challenge = base64.urlsafe_b64encode(hashlib.sha256(f.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
                if not c or c["challenge"] != challenge or c["redirect_uri"] != f.get("redirect_uri") or c["client_id"] != f.get("client_id"):
                    return self.reply(400, {"error": "invalid_grant"})
            else:
                if S["refresh_fails"] or f.get("refresh_token") not in S["refresh_tokens"]:
                    return self.reply(400, {"error": "invalid_grant", "error_description": "refresh token revoked"})
                del S["refresh_tokens"][f["refresh_token"]]
            S["seq"] += 1
            at, rt = f"access-token-{S['seq']}", f"refresh-token-{S['seq']}"
            S["tokens"][at] = True
            S["refresh_tokens"][rt] = True
            self.reply(200, {"access_token": at, "refresh_token": rt, "expires_in": S["expires_in"], "scope": "profile offline_access"})
        elif p == "/mcp":
            auth = self.headers.get("Authorization", "")
            msg = json.loads(raw)
            S["mcp_calls"] += 1
            if not auth.startswith("Bearer ") or auth[7:] not in S["tokens"]:
                return self.reply(401, {"error": "Unauthorized"}, extra=[(
                    "WWW-Authenticate", f'Bearer resource_metadata="{self.base}/.well-known/oauth-protected-resource/mcp", scope="profile"')])
            if not S["approved"]:
                return self.reply(403, {"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message":
                                  "OAuth client 'dcr-client-1' is not approved. The owner can approve it with:\nnpm run agent -- link-client 'dcr-client-1' <agent>"}})
            if "id" not in msg:
                return self.reply(202, b"", "text/plain")
            m = msg["method"]
            res = ({"protocolVersion": "2025-06-18", "capabilities": {}} if m == "initialize" else
                   {"tools": [{"name": "list_boards", "description": "Boards", "annotations": {"readOnlyHint": True}}]} if m == "tools/list" else
                   {"content": [{"type": "text", "text": "agents (ping check scratch board)"}]})
            self.reply(200, {"jsonrpc": "2.0", "id": msg["id"], "result": res})
        else:
            self.reply(404, {})


httpd = HTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{httpd.server_port}"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


root = tempfile.mkdtemp(prefix="argus-oauth-")
paths = Paths(root)
os.makedirs(os.path.dirname(paths.config))
PORT = free_port()
CFG = {"url": BASE + "/mcp", "auth": "oauth", "oauth": {"callback_port": PORT}}
json.dump({"mcp": {"servers": {"mem": CFG}}}, open(paths.config, "w"))
reg = toolkit.ToolRegistry(paths)
logs = []

# --- config validation ---
for cfg, why in (({**CFG, "vault_handle": "h1"}, "oauth and a vault login together are refused"),
                 ({**CFG, "oauth": {"callback_port": 80}}, "a privileged callback port is refused"),
                 ({**CFG, "oauth": {"scope": 5}}, "a bad scope is refused")):
    try:
        mcp_client.validate("mem", cfg)
        check(False, why)
    except ValueError:
        check(True, why)
check(mcp_client.validate("mem", CFG)["auth"] == "oauth", "auth: oauth is accepted")

# --- before sign-in ---
tools = reg.load_tools("harness", log=logs.append)
check(not [t for t in tools if t.startswith("mcp_mem_")], "no tools before signing in")
st = {r["server"]: r for r in mcp_client.status(paths)}
check("not signed in" in st["mem"]["error"] and "login mem" in st["mem"]["error"], f"status tells the owner to sign in: {st['mem']}")
mcp_client.manager(paths).close()


# --- signing in ---
def browser(url):
    """What a person's browser does: follow the authorize URL, approve, and come back to the redirect with a code."""
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    browser.seen = q
    code = f"code-{len(S['codes']) + 1}"
    S["codes"][code] = {"challenge": q["code_challenge"], "redirect_uri": q["redirect_uri"], "client_id": q["client_id"]}
    state = browser.force_state or q["state"]
    urllib.request.urlopen(f"{q['redirect_uri']}?code={code}&state={state}&iss={urllib.parse.quote(BASE)}", timeout=10).read()


browser.force_state = None
info = mcp_oauth.login(paths, "mem", CFG["url"], CFG["oauth"], say=lambda m: None, open_url=browser, timeout=20)
q = browser.seen
check(info["registered_via"] == "dcr" and info["client_id"] == "dcr-client-1", f"registered by DCR: {info}")
check(q["code_challenge_method"] == "S256" and q["response_type"] == "code" and q["resource"] == BASE + "/mcp",
      "authorize request: PKCE S256 and resource")
check(("token", "authorization_code", BASE + "/mcp") in S["log"], "token request carries the resource too")
check(q["scope"] == "profile offline_access" and info["offline_access_requested"] and info["refresh_token"],
      "scope is the server's hint plus offline_access, and a refresh token came back")
check(S["last_registration"]["token_endpoint_auth_method"] == "none" and S["last_registration"]["redirect_uris"] == [f"http://127.0.0.1:{PORT}/callback"],
      "registered as a public client with the loopback redirect")
meta_file = os.path.join(paths.data, "mcp", "oauth", "mem.json")
text = open(meta_file).read()
check(oct(os.stat(meta_file).st_mode & 0o777) == "0o600", "the metadata file is private")
check("access-token" not in text and "refresh-token" not in text, "no token in the metadata file")
check(kc["mcp-oauth-mem-at"].startswith("access-token-") and kc["mcp-oauth-mem-rt"].startswith("refresh-token-"), "tokens are in the Keychain")

# --- using it ---
tools = reg.load_tools("harness", log=logs.append)
check("mcp_mem_list_boards" in tools, "tools appear once signed in")
out = toolkit.call_tool("mcp_mem_list_boards", "{}", Ctx({}, "t", paths=paths), tools)
check(out.endswith("agents (ping check scratch board)"), "a call works with the token")
check("access-token" not in " ".join(logs) + out, "no token in logs or output")

# expired token: refreshed first
meta = json.load(open(meta_file))
meta["expires_at"] = 1
json.dump(meta, open(meta_file, "w"))
before = len([x for x in S["log"] if x[1] == "refresh_token"])
out = toolkit.call_tool("mcp_mem_list_boards", "{}", Ctx({}, "t", paths=paths), tools)
check(out.endswith("(ping check scratch board)") and len([x for x in S["log"] if x[1] == "refresh_token"]) == before + 1,
      "an expired token is refreshed before the call")
check(("token", "refresh_token", BASE + "/mcp") in S["log"], "the refresh request carries the resource")
check(kc["mcp-oauth-mem-rt"] != "refresh-token-1", "a rotated refresh token replaces the old one")

# a token the server no longer accepts (revoked): one refresh and one retry
S["tokens"].clear()
S["tokens"][None] = True
kc["mcp-oauth-mem-at"] = "revoked"
out = toolkit.call_tool("mcp_mem_list_boards", "{}", Ctx({}, "t", paths=paths), tools)
check(out.endswith("(ping check scratch board)"), "a 401 mid-session refreshes once and retries")

# refresh fails: the owner is told what to do, and no secret is echoed
S["refresh_fails"] = True
meta = json.load(open(meta_file))
meta["expires_at"] = 1
json.dump(meta, open(meta_file, "w"))
out = toolkit.call_tool("mcp_mem_list_boards", "{}", Ctx({}, "t", paths=paths), tools)
check(out.startswith("error:") and "login mem" in out and "refresh-token" not in out, f"a failed refresh says to sign in again: {out}")
S["refresh_fails"] = False
mcp_client.manager(paths).close()

# --- a 403 for a client that is not approved yet ---
S["approved"] = False
info = mcp_oauth.login(paths, "mem", CFG["url"], CFG["oauth"], say=lambda m: None, open_url=browser, timeout=20)
check(info["client_id"] == "dcr-client-1" and S["registrations"] == 1, "signing in again reuses the registered client")
calls = S["mcp_calls"]
tools = reg.load_tools("harness", log=logs.append)
st = {r["server"]: r for r in mcp_client.status(paths)}
check("not approved" in st["mem"]["error"] and "dcr-client-1" in st["mem"]["error"] and "link-client" in st["mem"]["error"],
      f"a 403 shows the server's message, with the client id: {st['mem']['error'][:120]}")
check(S["mcp_calls"] - calls <= 2, "and the 403 was not retried")
S["approved"] = True
mcp_client.manager(paths).close()

# --- bad sign-ins ---
browser.force_state = "not-the-state"
try:
    mcp_oauth.login(paths, "mem", CFG["url"], CFG["oauth"], say=lambda m: None, open_url=browser, timeout=20)
    check(False, "a wrong state is refused")
except mcp_oauth.OAuthError as exc:
    check("state" in str(exc), "a wrong state is refused")
browser.force_state = None
try:
    mcp_oauth.login(paths, "mem", BASE + "/nope", CFG["oauth"], say=lambda m: None, open_url=browser, timeout=5)
    check(False, "a URL that doesn't ask for sign-in is reported")
except mcp_oauth.OAuthError as exc:
    check("401" in str(exc) or "HTTP" in str(exc), "a URL that doesn't ask for sign-in is reported")
try:
    mcp_oauth._check_url("http://evil.example/token", "x")
    check(False, "plain http to a non-local host is refused")
except mcp_oauth.OAuthError:
    check(True, "plain http to a non-local host is refused")

# --- sign out ---
mcp_oauth.logout(paths, "mem")
check(not kc and not os.path.exists(meta_file), "logout removes the tokens and the metadata")
httpd.shutdown()
print(f"ALL OK ({n} checks)")
