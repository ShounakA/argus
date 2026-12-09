"""
OAuth sign-in for remote MCP servers: authorization code + PKCE (S256), the way the MCP authorization spec describes it.

    discover   the server answers 401 with WWW-Authenticate: Bearer resource_metadata="..."; that document (RFC 9728)
               names the authorization server, whose metadata (RFC 8414) gives the endpoints.
    register   CIMD if config gives `oauth.client_id_url` and the server supports it; otherwise dynamic client
               registration (RFC 7591) as a public client with a loopback redirect. The client id is kept, so a restart
               never registers again.
    login      you run `python3 bin/mcp_client.py login <server>` in Terminal: it prints a URL, you sign in in your
               browser, and the redirect to http://127.0.0.1:<port>/callback hands back the code. `resource` (RFC 8707)
               goes on both the authorize and the token request, or the token has the wrong audience.
    use        mcp_client asks for a token on every request; one close to expiry is refreshed first.

Where things live: the access and refresh tokens are in the macOS Keychain (service argus-vault, names
mcp-oauth-<server>-at / -rt). Everything that is not secret (client id, endpoints, expiry, scope) is in
data/mcp/oauth/<server>.json. The model never sees either. Only an owner at a terminal can sign in.

config.json:  "<server>": {"url": "https://.../mcp", "auth": "oauth",
                           "oauth": {"scope": "profile offline_access", "callback_port": 7893, "client_id_url": "https://..."}}
All of `oauth` is optional. Without `scope`, the server's own hint is used, plus offline_access when it is offered
(that is what gets a refresh token).
"""
import base64
import hashlib
import json
import os
import re
import secrets
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

import argus_vault
from tool_api import ToolError

DEFAULT_PORT = 7893
LOCAL = ("localhost", "127.0.0.1", "::1")
SKEW = 60   # refresh this many seconds before the token expires
_lock = threading.Lock()


class OAuthError(ToolError):
    """A sign-in problem. Messages are ours (or the authorization server's short error code), never a token."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _check_url(url, what):
    u = urllib.parse.urlsplit(url or "")
    if not u.hostname or u.username or u.password or not (u.scheme == "https" or (u.scheme == "http" and u.hostname in LOCAL)):
        raise OAuthError(f"{what}: not an https URL ({str(url)[:80]!r})")


def _request(method, url, headers=None, body=None, timeout=20):
    """(status, lowercase headers, text). No redirects, no proxies, https or localhost only."""
    _check_url(url, "endpoint")
    # an explicit User-Agent: Cloudflare-fronted servers refuse Python's default one
    req = urllib.request.Request(url, data=body, method=method, headers={"User-Agent": "argus-mcp/1", **(headers or {})})
    try:
        with _opener.open(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read(1 << 20).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read(1 << 20).decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        raise OAuthError(f"could not reach {urllib.parse.urlsplit(url).hostname}: {getattr(exc, 'reason', exc)}")


def _json(text, what):
    try:
        data = json.loads(text)
    except ValueError:
        raise OAuthError(f"{what}: the answer was not JSON")
    if not isinstance(data, dict):
        raise OAuthError(f"{what}: unexpected answer")
    return data


def _problem(text):
    """The authorization server's error code, for a message. Never the whole body."""
    try:
        d = json.loads(text)
        return " ".join(str(d.get(k))[:120] for k in ("error", "error_description") if d.get(k)) or "no detail"
    except (ValueError, AttributeError):
        return "no detail"


# --- files and Keychain -------------------------------------------------------------------

def _meta_path(paths, server):
    return os.path.join(paths.data, "mcp", "oauth", f"{server}.json")


def load_meta(paths, server):
    try:
        with open(_meta_path(paths, server)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _save_meta(paths, server, meta):
    p = _meta_path(paths, server)
    os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
    tmp = f"{p}.{os.getpid()}.tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(meta, f, indent=2)
    os.replace(tmp, p)


def _kc(server, kind):
    return f"mcp-oauth-{server}-{kind}"


def _jwt_exp(token):
    try:
        payload = token.split(".")[1]
        return int(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("exp"))
    except (IndexError, ValueError, TypeError, AttributeError):
        return None


def _store(paths, server, meta, tok):
    at = tok.get("access_token")
    if not isinstance(at, str) or not at:
        raise OAuthError("the authorization server sent no access token")
    exp = time.time() + int(tok["expires_in"]) if isinstance(tok.get("expires_in"), (int, float)) else (_jwt_exp(at) or time.time() + 3600)
    argus_vault.keychain_put(_kc(server, "at"), at)
    if isinstance(tok.get("refresh_token"), str) and tok["refresh_token"]:
        argus_vault.keychain_put(_kc(server, "rt"), tok["refresh_token"])   # a rotated one replaces the old
    meta.update(expires_at=exp, scope=tok.get("scope") or meta.get("scope"), has_refresh=bool(
        tok.get("refresh_token") or meta.get("has_refresh")))
    _save_meta(paths, server, meta)


def logout(paths, server):
    for kind in ("at", "rt"):
        argus_vault.keychain_delete(_kc(server, kind))
    try:
        os.remove(_meta_path(paths, server))
    except OSError:
        pass


# --- using a token ------------------------------------------------------------------------

def access_token(paths, server, force_refresh=False):
    """A valid access token for this server, refreshed if it is about to expire. Raises OAuthError telling the owner to
    sign in when there is no usable token."""
    with _lock:
        meta = load_meta(paths, server)
        if not meta:
            raise OAuthError(f"not signed in: run `python3 bin/mcp_client.py login {server}` in Terminal")
        if force_refresh or time.time() >= float(meta.get("expires_at") or 0) - SKEW:
            _refresh(paths, server, meta)
        try:
            return argus_vault.keychain_get(_kc(server, "at"))
        except argus_vault.VaultError:
            raise OAuthError(f"the saved sign-in is missing: run `python3 bin/mcp_client.py login {server}`")


def _refresh(paths, server, meta):
    try:
        rt = argus_vault.keychain_get(_kc(server, "rt"))
    except argus_vault.VaultError:
        raise OAuthError(f"the sign-in expired and has no refresh token: run `python3 bin/mcp_client.py login {server}`")
    form = {"grant_type": "refresh_token", "refresh_token": rt, "client_id": meta["client_id"], "resource": meta["resource"]}
    status, _, text = _request("POST", meta["token_endpoint"], {"Content-Type": "application/x-www-form-urlencoded",
                                                                "Accept": "application/json"}, urllib.parse.urlencode(form).encode())
    if status != 200:
        raise OAuthError(f"refreshing the sign-in failed ({_problem(text)}): run `python3 bin/mcp_client.py login {server}`")
    _store(paths, server, meta, _json(text, "token refresh"))


# --- signing in ---------------------------------------------------------------------------

def discover(url):
    """What the server and its authorization server say about sign-in. Raises OAuthError."""
    status, hdrs, _ = _request("POST", url, {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
                               json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                                   "protocolVersion": "2025-06-18", "capabilities": {},
                                   "clientInfo": {"name": "argus", "version": "1"}}}).encode())
    if status != 401:
        raise OAuthError(f"the server answered HTTP {status} instead of asking for sign-in (401)")
    www = hdrs.get("www-authenticate", "")
    rm, sc = re.search(r'resource_metadata="([^"]+)"', www), re.search(r'scope="([^"]+)"', www)
    u = urllib.parse.urlsplit(url)
    prm_url = rm.group(1) if rm else f"{u.scheme}://{u.netloc}/.well-known/oauth-protected-resource{u.path}"
    status, _, text = _request("GET", prm_url)
    if status != 200:
        raise OAuthError(f"the server's sign-in details are missing (HTTP {status} at {urllib.parse.urlsplit(prm_url).path})")
    prm = _json(text, "protected-resource metadata")
    issuers = prm.get("authorization_servers")
    if not (isinstance(issuers, list) and issuers and isinstance(issuers[0], str)):
        raise OAuthError("the server names no authorization server")
    issuer = issuers[0].rstrip("/")
    iu = urllib.parse.urlsplit(issuer)
    meta = None
    for well in ("oauth-authorization-server", "openid-configuration"):
        status, _, text = _request("GET", f"{iu.scheme}://{iu.netloc}/.well-known/{well}{iu.path}")
        if status == 200:
            meta = _json(text, "authorization server metadata")
            break
    if not meta:
        raise OAuthError(f"no authorization server metadata at {iu.netloc}")
    if str(meta.get("issuer", "")).rstrip("/") != issuer:
        raise OAuthError("the authorization server's metadata names a different issuer; refusing")
    for k in ("authorization_endpoint", "token_endpoint"):
        _check_url(meta.get(k), k)
    if "S256" not in (meta.get("code_challenge_methods_supported") or []):
        raise OAuthError("the authorization server does not offer PKCE S256")
    return {"resource": prm.get("resource") or url, "issuer": issuer, "scope_hint": sc.group(1) if sc else "",
            "authorization_endpoint": meta["authorization_endpoint"], "token_endpoint": meta["token_endpoint"],
            "registration_endpoint": meta.get("registration_endpoint"),
            "cimd": bool(meta.get("client_id_metadata_document_supported")),
            "as_scopes": meta.get("scopes_supported") or []}


def _register(d, redirect_uri, scope, client_id_url):
    if client_id_url and d["cimd"]:
        _check_url(client_id_url, "oauth.client_id_url")
        return client_id_url, "cimd"
    if not d.get("registration_endpoint"):
        raise OAuthError("the authorization server offers no client registration (and no oauth.client_id_url is set)")
    body = {"client_name": "Argus", "redirect_uris": [redirect_uri], "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none", "scope": scope}
    status, _, text = _request("POST", d["registration_endpoint"], {"Content-Type": "application/json", "Accept": "application/json"},
                               json.dumps(body).encode())
    if status not in (200, 201):
        raise OAuthError(f"client registration was refused ({_problem(text)})")
    cid = _json(text, "client registration").get("client_id")
    if not isinstance(cid, str) or not cid:
        raise OAuthError("client registration returned no client_id")
    return cid, "dcr"


def _wait_for_callback(port, state, timeout):
    got = {}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
            if urllib.parse.urlsplit(self.path).path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            got.update(q)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Argus: signed in. You can close this tab." if q.get("state") == state and "code" in q
                             else b"Argus: sign-in did not complete. Go back to the terminal.")

    try:
        srv = HTTPServer(("127.0.0.1", port), H)
    except OSError as exc:
        raise OAuthError(f"cannot listen on 127.0.0.1:{port} ({exc.strerror}); set oauth.callback_port to a free port")
    srv.timeout = 1
    end = time.monotonic() + timeout
    try:
        while not got and time.monotonic() < end:
            srv.handle_request()
    finally:
        srv.server_close()
    if not got:
        raise OAuthError("timed out waiting for the browser sign-in")
    return got


def _open_browser(url):
    subprocess.run(["/usr/bin/open", url], capture_output=True)


def login(paths, server, url, oauth_cfg=None, say=print, open_url=None, timeout=300):
    """Sign in to one server. Interactive: needs a person at a browser. Returns a dict describing what happened
    (no secrets), which the CLI prints."""
    cfg = oauth_cfg or {}
    port = cfg.get("callback_port") if isinstance(cfg.get("callback_port"), int) else DEFAULT_PORT
    redirect_uri = f"http://127.0.0.1:{port}/callback"
    d = discover(url)
    scope = cfg.get("scope") or " ".join(x for x in [d["scope_hint"], "offline_access" if "offline_access" in d["as_scopes"] else ""] if x)
    old = load_meta(paths, server) or {}
    reuse = old.get("issuer") == d["issuer"] and old.get("redirect_uri") == redirect_uri and old.get("client_id")
    if reuse:
        client_id, via = old["client_id"], old.get("registered_via", "dcr")
    else:
        client_id, via = _register(d, redirect_uri, scope, cfg.get("client_id_url"))
    verifier, state = _b64(os.urandom(32)), _b64(os.urandom(16))
    params = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri, "scope": scope, "state": state,
              "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256",
              "resource": d["resource"]}
    auth_url = d["authorization_endpoint"] + ("&" if "?" in d["authorization_endpoint"] else "?") + urllib.parse.urlencode(params)
    say(f"Sign in to {server}. Opening your browser; if it does not open, visit:\n{auth_url}")
    result = {}
    t = threading.Thread(target=lambda: result.update(_wait_for_callback(port, state, timeout)), daemon=True)
    t.start()
    time.sleep(0.3)   # the listener is up before the browser can come back
    (open_url or _open_browser)(auth_url)
    t.join(timeout + 5)
    if not result:
        raise OAuthError("timed out waiting for the browser sign-in")
    if result.get("state") != state:
        raise OAuthError("the sign-in came back with the wrong state; refusing")
    if result.get("iss") and result["iss"].rstrip("/") != d["issuer"]:
        raise OAuthError("the sign-in came back from a different issuer; refusing")
    if "code" not in result:
        raise OAuthError(f"sign-in was not completed ({result.get('error', 'no code')[:80]})")
    form = {"grant_type": "authorization_code", "code": result["code"], "redirect_uri": redirect_uri, "client_id": client_id,
            "code_verifier": verifier, "resource": d["resource"]}
    status, _, text = _request("POST", d["token_endpoint"], {"Content-Type": "application/x-www-form-urlencoded",
                                                             "Accept": "application/json"}, urllib.parse.urlencode(form).encode())
    if status != 200:
        raise OAuthError(f"the token request failed ({_problem(text)})")
    tok = _json(text, "token response")
    meta = {"issuer": d["issuer"], "authorization_endpoint": d["authorization_endpoint"], "token_endpoint": d["token_endpoint"],
            "resource": d["resource"], "client_id": client_id, "registered_via": via, "redirect_uri": redirect_uri, "scope": scope}
    _store(paths, server, meta, tok)
    return {"registered_via": via, "client_id": client_id, "scope_requested": scope, "scope_granted": meta.get("scope"),
            "offline_access_requested": "offline_access" in scope.split(), "refresh_token": meta["has_refresh"],
            "resource": d["resource"], "resource_on_authorize_and_token": True,
            "expires_in_s": int(meta["expires_at"] - time.time())}
