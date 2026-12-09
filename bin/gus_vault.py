#!/usr/bin/env python3
"""
Gus login vault — a small, model-blind store for logins.

- Passwords live in the macOS Keychain (service "gus-vault"), or on Linux/WSL in libsecret or a mode-600 file
  (see "secret storage" below). Only non-secret metadata
  (label, site, identifier, opaque handle) is kept on disk, in data/vault/index.json.
- ADD / REMOVE need a real terminal (masked prompt). A headless session (like Gus's own Bash tool, texted over WhatsApp) cannot add or
  delete logins, so a password never has to travel through a chat message.
- Gus can only USE an item you explicitly marked agent-usable at add time, and only
  through `request`: an HTTP call that the vault builds itself, restricted to the item's
  own site, no redirects, with the secret passed to curl on stdin (never in argv or the
  environment). Gus never composes a command around the secret. The secret is not printed.

Usage:
    gus_vault.py add                          # interactive, TTY only
    gus_vault.py list                         # metadata only
    gus_vault.py request <handle> <url> [-X METHOD] [-H "Name: value"]... [-d DATA]
                           [--auth basic|bearer|header:NAME]     # agent-usable items only
    gus_vault.py use <handle> -- cmd ...      # TTY only: run cmd with GUS_VAULT_IDENTIFIER/PASSWORD
    gus_vault.py agent <handle> on|off        # TTY only: allow/deny Gus using this item
    gus_vault.py remove <handle>              # TTY only
"""
import base64
import contextlib
import getpass
import json
import os
import re
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit

import gus_common as common
import vault_gate
from tool_api import ToolError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VAULT_DIR = os.path.join(ROOT, "data", "vault")
INDEX_PATH = os.path.join(VAULT_DIR, "index.json")
SERVICE = os.environ.get("GUS_VAULT_SERVICE", "gus-vault")
LEGACY_SERVICE = "argus-vault"   # logins saved before the project was renamed; read-only fallback (macOS Keychain)
SECURITY = "/usr/bin/security"


class VaultError(ToolError):
    """A vault problem. A ToolError, so tools can let it through and the model reads the message."""


# --- metadata index (no secrets) --------------------------------------------

def _load_index():
    if not os.path.exists(INDEX_PATH):
        return {}
    with open(INDEX_PATH) as f:
        return json.load(f)


def _save_index(index):
    os.makedirs(VAULT_DIR, mode=0o700, exist_ok=True)
    tmp = f"{INDEX_PATH}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(index, f, indent=2)
    os.replace(tmp, INDEX_PATH)


@contextlib.contextmanager
def _locked_index():
    """Read-modify-write of the index under the same cross-process lock as the other state files. Without it, two
    edits at once (Gus saving a login while the owner toggles agent_use in Terminal) could lose one. Saved only on
    a clean exit, so a refused change writes nothing. Not re-entrant: keep slow work out where you can."""
    with common.file_lock(ROOT):
        index = _load_index()
        yield index
        _save_index(index)


def normalize_origin(site):
    """'github.com' / 'https://github.com/login' -> 'https://github.com'. '' stays ''."""
    site = (site or "").strip()
    if not site:
        return ""
    if "://" not in site:
        site = "https://" + site
    parts = urlsplit(site)
    if not parts.hostname:
        raise VaultError(f"not a valid site: {site!r}")
    port = f":{parts.port}" if parts.port and parts.port not in (80, 443) else ""
    return f"{parts.scheme}://{parts.hostname.lower()}{port}"


# --- secret storage (OS-specific) --------------------------------------------
# Three backends, picked by GUS_VAULT_BACKEND or by platform:
#   keychain     macOS Keychain (default on macOS). The secret goes to `security -i` on stdin, never in argv.
#   secret-tool  Linux libsecret / GNOME Keyring / KWallet. Needs `secret-tool` and an unlocked session keyring,
#                which a headless server or WSL usually lacks, so it is opt-in.
#   file         data/vault/secrets.json, mode 600 (default on Linux). Not encrypted: it is as safe as
#                config/gus.env, which sits beside it, and the model cannot read either (policy.SECRET_PATHS).
# Secrets are base64-encoded so they are shell-safe. The model never sees any of them.

SECRETS_PATH = os.path.join(VAULT_DIR, "secrets.json")


def backend():
    name = os.environ.get("GUS_VAULT_BACKEND", "").strip().lower()
    if name in ("keychain", "secret-tool", "file"):
        return name
    return "keychain" if sys.platform == "darwin" else "file"


def _kc_put(handle, secret):
    b64 = base64.b64encode(secret.encode()).decode()
    be = backend()
    if be == "keychain":
        cmd = f"add-generic-password -U -s {SERVICE} -a {handle} -w {b64}\n"
        p = subprocess.run([SECURITY, "-i"], input=cmd, capture_output=True, text=True)
        if p.returncode != 0 or "error" in (p.stderr or "").lower():
            raise VaultError(f"Keychain write failed: {(p.stderr or p.stdout).strip()[:200]}")
    elif be == "secret-tool":
        p = subprocess.run(["secret-tool", "store", "--label", f"{SERVICE} {handle}", "service", SERVICE,
                            "account", handle], input=b64, capture_output=True, text=True)
        if p.returncode != 0:
            raise VaultError(f"secret-tool write failed: {(p.stderr or '').strip()[:200]}")
    else:
        with common.file_lock(ROOT):
            data = _load_secrets()
            data[handle] = b64
            _save_secrets(data)


def _kc_get(handle):
    be = backend()
    if be == "keychain":
        p = subprocess.run([SECURITY, "find-generic-password", "-s", SERVICE, "-a", handle, "-w"],
                           capture_output=True, text=True)
        if p.returncode != 0:
            p = subprocess.run([SECURITY, "find-generic-password", "-s", LEGACY_SERVICE, "-a", handle, "-w"],
                               capture_output=True, text=True)
        out, ok = p.stdout.strip(), p.returncode == 0
    elif be == "secret-tool":
        p = subprocess.run(["secret-tool", "lookup", "service", SERVICE, "account", handle],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL)
        out, ok = p.stdout.strip(), p.returncode == 0 and bool(p.stdout.strip())
    else:
        out = _load_secrets().get(handle, "")
        ok = bool(out)
    if not ok:
        raise VaultError(f"secret not found in the {be} store (or access was denied)")
    try:
        return base64.b64decode(out).decode()
    except Exception:
        raise VaultError("stored item is not a Gus vault entry")


def _kc_delete(handle):
    be = backend()
    if be == "keychain":
        subprocess.run([SECURITY, "delete-generic-password", "-s", SERVICE, "-a", handle],
                       capture_output=True, text=True)
    elif be == "secret-tool":
        subprocess.run(["secret-tool", "clear", "service", SERVICE, "account", handle],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL)
    else:
        with common.file_lock(ROOT):
            data = _load_secrets()
            if data.pop(handle, None) is not None:
                _save_secrets(data)


def _load_secrets():
    try:
        with open(SECRETS_PATH) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_secrets(data):
    os.makedirs(VAULT_DIR, mode=0o700, exist_ok=True)
    tmp = f"{SECRETS_PATH}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.replace(tmp, SECRETS_PATH)


def keychain_put(name, secret):
    """Store a secret under a name of our own choosing (letters, digits, '-' and '_'), outside the login index.
    For tokens that Gus itself obtains and refreshes (see mcp_oauth.py)."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", name):
        raise VaultError("bad keychain name")
    _kc_put(name, secret)


def keychain_get(name):
    return _kc_get(name)


def keychain_delete(name):
    _kc_delete(name)


# --- operations --------------------------------------------------------------

def add_item(label, site, identifier, password, agent_use=False):
    if not identifier or not password:
        raise VaultError("identifier and password are required")
    origin = normalize_origin(site)
    handle = "v_" + uuid.uuid4().hex[:8]
    id_type = "email" if "@" in identifier else ("phone" if identifier.lstrip("+").isdigit() else "username")
    _kc_put(handle, password)
    with _locked_index() as index:
        index[handle] = {
            "label": (label or origin or handle).strip(),
            "origin": origin,
            "identifier": identifier.strip(),
            "identifier_type": id_type,
            "agent_use": bool(agent_use),
            "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    return handle


def add_gate_item(label, site, kind, secret_ids, service):
    """Register a login whose secrets live in Bitwarden (created via vault-gate). Usable by Gus
    immediately; requests fail with a clear message until the form has been submitted."""
    origin = normalize_origin(site)
    handle = "b_" + uuid.uuid4().hex[:8]
    with _locked_index() as index:
        index[handle] = {
            "label": (label or origin or handle).strip()[:40], "origin": origin, "source": "bws",
            "kind": kind, "service": service, "secret_ids": secret_ids,
            "identifier": "(in Bitwarden)" if kind == "login" else "(API token)",
            "identifier_type": "bitwarden", "agent_use": True,
            "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    return handle


def get_credentials(handle):
    """(identifier, secret) from the Keychain or Bitwarden. Only for use inside the vault/gateway."""
    meta = get_item(handle)
    if meta.get("source") == "bws":
        try:
            return vault_gate.fetch_credentials(meta)
        except vault_gate.GateError as exc:
            raise VaultError(str(exc))
    return meta["identifier"], _kc_get(handle)


def list_items():
    return [{"handle": h, **meta} for h, meta in sorted(_load_index().items(), key=lambda kv: kv[1]["created"])]


def get_item(handle):
    meta = _load_index().get(handle)
    if meta is None:
        raise VaultError(f"unknown handle {handle!r} (see `list`)")
    return meta


def remove_item(handle):
    with _locked_index() as index:
        if handle not in index:
            raise VaultError(f"unknown handle {handle!r}")
        if index[handle].get("source") != "bws":
            _kc_delete(handle)  # Bitwarden-backed secrets stay in Bitwarden; only Gus's pointer is removed
        del index[handle]


def set_agent_use(handle, allowed):
    with _locked_index() as index:
        if handle not in index:
            raise VaultError(f"unknown handle {handle!r}")
        index[handle]["agent_use"] = bool(allowed)


def run_with_secret(handle, argv):
    """HUMAN use (terminal only): run argv with the login in its environment."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise VaultError("`use` runs arbitrary commands with the secret, so it needs an interactive "
                         "terminal. Gus uses logins through `request` instead.")
    meta = get_item(handle)
    if not argv:
        raise VaultError("no command given: use `use <handle> -- command ...`")
    env = os.environ.copy()
    identifier, secret = get_credentials(handle)
    env["GUS_VAULT_IDENTIFIER"] = identifier
    env["GUS_VAULT_PASSWORD"] = secret
    return subprocess.run(argv, env=env).returncode


CURL = "/usr/bin/curl"
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"}
_HEADER_NAME_RE = re.compile(r"\A[A-Za-z0-9-]+\Z")
_FORBIDDEN_HEADERS = {"host", "proxy-authorization", "connection", "transfer-encoding"}
_LOCAL_HOSTS = {"localhost", "127.0.0.1"}
MAX_OUTPUT = 200_000


def _cq(value):
    """Quote a value for a curl config file. Rejects control characters that could
    smuggle extra config lines or headers."""
    if any(ord(c) < 32 and c not in "\t" for c in value):
        raise VaultError("control characters are not allowed in request values")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\t", "\\t") + '"'


def check_url_for_item(meta, url):
    """The request may only go to the login's own origin: same scheme, host and port."""
    origin = meta.get("origin")
    if not origin:
        raise VaultError("this login has no site saved, so Gus can't use it for requests")
    u, o = urlsplit(url), urlsplit(origin)
    if u.username or u.password:
        raise VaultError("URLs with embedded credentials are not allowed")
    if o.scheme != "https" and (o.hostname or "") not in _LOCAL_HOSTS:
        raise VaultError("only https sites (or localhost) can be used")
    default = {"http": 80, "https": 443}
    same = (u.scheme == o.scheme and (u.hostname or "").lower() == (o.hostname or "").lower()
            and (u.port or default.get(u.scheme)) == (o.port or default.get(o.scheme)))
    if not same:
        raise VaultError(f"{handle_label(meta)} can only be used with {origin} (got {u.scheme}://{u.hostname})")


def handle_label(meta):
    return meta.get("label") or "this login"


def build_request_config(meta, identifier, secret, url, method="GET", headers=(), data=None, auth="basic"):
    """curl config text (passed on stdin). Contains the secret; never log it."""
    check_url_for_item(meta, url)
    method = method.upper()
    if method not in METHODS:
        raise VaultError(f"method must be one of {', '.join(sorted(METHODS))}")
    lines = [f"url = {_cq(url)}", f"request = {_cq(method)}"]
    for h in headers:
        name = h.split(":", 1)[0].strip()
        if ":" not in h or not _HEADER_NAME_RE.match(name):
            raise VaultError(f"bad header {h!r} (use 'Name: value')")
        if name.lower() in _FORBIDDEN_HEADERS:
            raise VaultError(f"header {name} is not allowed")
        lines.append(f"header = {_cq(h)}")
    if data is not None:
        lines.append(f"data = {_cq(data)}")
    if auth == "basic":
        if not identifier:
            raise VaultError("this is an API token with no username; use auth=bearer or header:NAME")
        lines.append(f"user = {_cq(identifier + ':' + secret)}")
    elif auth == "bearer":
        lines.append(f"header = {_cq('Authorization: Bearer ' + secret)}")
    elif auth.startswith("header:") and _HEADER_NAME_RE.match(auth[7:]) \
            and auth[7:].lower() not in _FORBIDDEN_HEADERS:
        lines.append(f"header = {_cq(auth[7:] + ': ' + secret)}")
    else:
        raise VaultError("--auth must be basic, bearer, or header:NAME")
    return "\n".join(lines) + "\n"


_STATUS_TRAILER = re.compile(r"\n\[HTTP (\d+)\]\n?\Z")  # curl -w appends this after the body


def render(status, body):
    """The text form of a response: the body, then a trailer line with the HTTP status."""
    return f"{body}\n[HTTP {status}]\n"


_CAPTURE_TRAILER = re.compile(r"\n\[HTTP (\d+)\]\n((?:\[H:[A-Za-z0-9-]+:[^\n]*\]\n)*)\Z")


def request(handle, url, method="GET", headers=(), data=None, auth="basic"):
    """Make one request with a saved login. Returns (http_status, body); the secret never leaves this function.
    Raises VaultError. (Body is cut to MAX_OUTPUT; the status is read before cutting, so it is never lost.)"""
    status, body, _ = request_ex(handle, url, method, headers, data, auth)
    return status, body


def request_ex(handle, url, method="GET", headers=(), data=None, auth="basic", capture=()):
    """Like request(), and also returns the named response headers: (status, body, {lowercase name: value}). A header
    that was not sent comes back as ''. Needs curl 7.84+ for `%header{}` (macOS ships newer)."""
    capture = tuple(capture)
    for name in capture:
        if not _HEADER_NAME_RE.match(name):
            raise VaultError(f"bad header name {name!r}")
    meta = get_item(handle)
    if not meta.get("agent_use"):
        raise VaultError(f"{handle} is not enabled for Gus. The owner can run (in Terminal): "
                         f"gus_vault.py agent {handle} on")
    check_url_for_item(meta, url)  # fail before touching the Keychain
    identifier, secret = get_credentials(handle)
    config = build_request_config(meta, identifier, secret, url, method, headers, data, auth)
    scheme = urlsplit(url).scheme
    fmt = "\n[HTTP %{http_code}]\n" + "".join(f"[H:{n}:%header{{{n}}}]\n" for n in capture)
    cmd = [CURL, "-sS", "--max-time", "30", "--max-redirs", "0", "--noproxy", "*",
           "--proto", f"={scheme}", "-w", fmt, "-K", "-"]
    p = subprocess.run(cmd, input=config, capture_output=True, text=True)
    if p.returncode != 0:
        err = (p.stderr or "").strip()
        for secret_text in (identifier, secret):
            if secret_text:
                err = err.replace(secret_text, "<hidden>")
        err = err[:300]
        raise VaultError(f"request failed (curl {p.returncode}): {err}")
    out = p.stdout or ""
    got = {}
    if capture:
        m = _CAPTURE_TRAILER.search(out)
        if m:
            for line in m.group(2).splitlines():
                name, _, value = line[3:-1].partition(":")
                got[name.lower()] = value.strip()
    else:
        m = _STATUS_TRAILER.search(out)
    status, body = (int(m.group(1)), out[:m.start()]) if m else (0, out)
    return status, body[:MAX_OUTPUT], {n.lower(): got.get(n.lower(), "") for n in capture}


def run_request(handle, url, method="GET", headers=(), data=None, auth="basic"):
    """CLI form of request(): print the response and the status trailer."""
    status, body = request(handle, url, method, headers, data, auth)
    sys.stdout.write(render(status, body))
    return 0


# --- CLI ---------------------------------------------------------------------

def _require_tty(action):
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise VaultError(f"`{action}` needs an interactive terminal (masked prompt). This session "
                         "can't ask for it, so run it yourself in Terminal. Secrets are never "
                         "accepted over chat.")


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd = argv[1]
    try:
        if cmd == "add":
            _require_tty("add")
            label = input("Label (e.g. GitHub): ").strip()
            site = input("Site (e.g. github.com, optional): ").strip()
            identifier = input("Username / email: ").strip()
            password = getpass.getpass("Password (hidden): ")
            if password != getpass.getpass("Again: "):
                raise VaultError("passwords did not match; nothing saved")
            agent_use = input("Let Gus use this login when you ask it to? [y/N]: ").strip().lower() == "y"
            handle = add_item(label, site, identifier, password, agent_use)
            print(f"saved as {handle} (agent use: {'on' if agent_use else 'off'})")
        elif cmd == "list":
            items = list_items()
            if not items:
                print("(vault is empty)")
            for it in items:
                print(f"{it['handle']}  {it['label']:<20} {it['origin'] or '-':<28} {it['identifier']}  "
                      f"[agent: {'on' if it['agent_use'] else 'off'}]")
        elif cmd == "use":
            if len(argv) < 3:
                raise VaultError("usage: use <handle> -- command ...")
            rest = argv[3:]
            if rest and rest[0] == "--":
                rest = rest[1:]
            return run_with_secret(argv[2], rest)
        elif cmd == "request":
            if len(argv) < 4:
                raise VaultError("usage: request <handle> <url> [-X METHOD] [-H 'Name: value'] [-d DATA] [--auth ...]")
            handle, url = argv[2], argv[3]
            method, headers, data, auth = "GET", [], None, "basic"
            rest, i = argv[4:], 0
            while i < len(rest):
                flag = rest[i]
                if flag not in ("-X", "-H", "-d", "--auth") or i + 1 >= len(rest):
                    raise VaultError(f"unsupported or incomplete option {flag!r}")
                val = rest[i + 1]
                if flag == "-X": method = val
                elif flag == "-H": headers.append(val)
                elif flag == "-d": data = val
                else: auth = val
                i += 2
            return run_request(handle, url, method, headers, data, auth)
        elif cmd == "agent":
            _require_tty("agent")
            if len(argv) != 4 or argv[3] not in ("on", "off"):
                raise VaultError("usage: agent <handle> on|off")
            set_agent_use(argv[2], argv[3] == "on")
            print(f"{argv[2]}: agent use {argv[3]}")
        elif cmd == "remove":
            _require_tty("remove")
            if len(argv) != 3:
                raise VaultError("usage: remove <handle>")
            remove_item(argv[2])
            print(f"removed {argv[2]}")
        else:
            raise VaultError(f"unknown command {cmd!r}")
    except VaultError as exc:
        print(f"gus_vault: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
