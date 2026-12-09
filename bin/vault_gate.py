#!/usr/bin/env python3
"""
Optional client for an external `vault-gate` service (a one-time-form service that writes to Bitwarden).
Off by default (config vault_gate.enabled).

vault-gate already does the secure part: it creates PENDING placeholder secrets in Bitwarden
Secrets Manager, serves a one-time form over Tailscale HTTPS, writes what you type straight
to Bitwarden with `bws`, and notifies you. Argus doesn't run its own page; it just:

  1. request_*()  -> runs vault-gate's cli.py, gets the one-time link to text you
  2. fetch_credentials() -> later reads the saved values back from Bitwarden (inside the gateway
     process only) so the vault can authenticate a request. The values never reach Claude.
"""
import json
import os
import re
import subprocess
import sys

import settings
from tool_api import ToolError

PENDING = "PENDING"
BWS_TIMEOUT = 30
_URL_RE = re.compile(r"^URL=(https://\S+)$", re.M)
_ID_RE = re.compile(r"^SECRET_ID\[(.+?)\]=([0-9a-fA-F-]{36})$", re.M)
_UUID_RE = re.compile(r"\A[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z")


class GateError(ToolError):
    pass


def _cfg():
    try:
        cfg = settings.load().get("vault_gate", {})
    except (OSError, ValueError):
        cfg = {}
    if not cfg.get("enabled"):
        raise GateError("vault-gate is turned off (config vault_gate.enabled)")
    return {
        "dir": os.path.expanduser(cfg.get("dir", "")),
        "bws": os.path.expanduser(cfg.get("bws_bin", "bws")),
        "env_file": os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                 os.path.expanduser(cfg.get("env_file") or "config/argus.env")),
        "project_id": (cfg.get("project_id") or "").strip(),
    }


def service_name(host, taken=()):
    """linkedin.com / www.linkedin.com -> LINKEDIN ; api.todoist.com -> TODOIST (suffix _2.. if taken)."""
    parts = [p for p in (host or "").lower().split(".") if p and p != "www"]
    base = parts[-2] if len(parts) >= 2 else (parts[0] if parts else "SERVICE")
    base = re.sub(r"[^A-Za-z0-9]+", "_", base).strip("_").upper() or "SERVICE"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    return name


def request(kind, service):
    """Ask vault-gate for a one-time link. kind: 'login' (username+password) or 'token' (one field).
    Returns {"url": ..., "secret_ids": {"username": id, "password": id} | {"token": id}}."""
    cfg = _cfg()
    cli = os.path.join(cfg["dir"], "cli.py")
    if not os.path.exists(cli):
        raise GateError(f"vault-gate not found at {cfg['dir']}")
    if not re.fullmatch(r"[A-Z0-9_]{1,40}", service):
        raise GateError("bad service name")
    if kind == "login":
        args = ["request-login", service]
    elif kind == "token":
        args = ["request", f"{service}_TOKEN"]
    else:
        raise GateError("kind must be login or token")
    if cfg["project_id"]:
        args.append(cfg["project_id"])
    try:
        p = subprocess.run([sys.executable, cli, *args], cwd=cfg["dir"], capture_output=True, text=True,
                           timeout=60, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise GateError("vault-gate timed out creating the request")
    if p.returncode != 0:
        raise GateError("vault-gate couldn't create the request: " + (p.stderr or p.stdout).strip()[:200])
    url = _URL_RE.search(p.stdout)
    ids = {label.lower(): sid for label, sid in _ID_RE.findall(p.stdout)}
    want = {"login": {"username", "password"}, "token": {f"{service}_token".lower()}}[kind]
    if not url or (kind == "login" and not want <= set(ids)) or (kind == "token" and len(ids) != 1):
        raise GateError("vault-gate returned output I couldn't understand")
    if kind == "token":
        ids = {"token": next(iter(ids.values()))}
    return {"url": url.group(1), "secret_ids": ids}


def _bws_token(env_file):
    try:
        for line in open(env_file):
            if line.startswith("BWS_ACCESS_TOKEN="):
                return line.strip().split("=", 1)[1]
    except OSError:
        pass
    raise GateError("couldn't read the Bitwarden access token")


def get_value(secret_id):
    """Value of one Bitwarden secret (or PENDING). Only called inside the gateway process."""
    if not _UUID_RE.match(secret_id or ""):
        raise GateError("bad secret id")
    cfg = _cfg()
    env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR") if k in os.environ}
    env["NO_COLOR"] = "1"
    env["BWS_ACCESS_TOKEN"] = _bws_token(cfg["env_file"])
    try:
        p = subprocess.run([cfg["bws"], "secret", "get", "--output", "json", "--", secret_id], env=env,
                           capture_output=True, text=True, timeout=BWS_TIMEOUT, stdin=subprocess.DEVNULL)
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise GateError(f"couldn't reach Bitwarden: {exc}")
    if p.returncode != 0:
        raise GateError("Bitwarden lookup failed: " + (p.stderr or "").strip().splitlines()[-1][:150]
                        if (p.stderr or "").strip() else "Bitwarden lookup failed")
    try:
        value = json.loads(p.stdout)["value"]
    except (ValueError, KeyError, TypeError):
        raise GateError("Bitwarden returned something unexpected")
    return value


def find_existing(kind, service):
    """Reuse a login that was already saved (e.g. earlier via vault-gate): the most recently revised
    non-PENDING secret named <SERVICE>_USERNAME/_PASSWORD (or <SERVICE>_TOKEN). Returns secret_ids or None.
    Values are read inside this process only to tell PENDING from saved; they're never returned."""
    cfg = _cfg()
    env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR") if k in os.environ}
    env["NO_COLOR"] = "1"
    env["BWS_ACCESS_TOKEN"] = _bws_token(cfg["env_file"])
    cmd = [cfg["bws"], "secret", "list", "--output", "json"] + (["--", cfg["project_id"]] if cfg["project_id"] else [])
    try:
        p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=BWS_TIMEOUT, stdin=subprocess.DEVNULL)
        items = json.loads(p.stdout) if p.returncode == 0 else []
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return None
    wanted = {"username": f"{service}_USERNAME", "password": f"{service}_PASSWORD"} if kind == "login" \
        else {"token": f"{service}_TOKEN"}
    found = {}
    for field, key in wanted.items():
        saved = [i for i in items if isinstance(i, dict) and i.get("key") == key
                 and isinstance(i.get("value"), str) and i["value"] not in (PENDING, "")]
        if not saved:
            return None
        found[field] = max(saved, key=lambda i: i.get("revisionDate", ""))["id"]
    return found


def get_named(keys):
    """{KEY: value} for Bitwarden secrets by name (newest wins; PENDING/empty ignored). One `bws secret list`
    call. Values stay inside this process: used by tools that need several secrets (e.g. Google OAuth)."""
    cfg = _cfg()
    env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR") if k in os.environ}
    env["NO_COLOR"] = "1"
    env["BWS_ACCESS_TOKEN"] = _bws_token(cfg["env_file"])
    cmd = [cfg["bws"], "secret", "list", "--output", "json"] + (["--", cfg["project_id"]] if cfg["project_id"] else [])
    try:
        p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=BWS_TIMEOUT, stdin=subprocess.DEVNULL)
        items = json.loads(p.stdout) if p.returncode == 0 else None
    except (subprocess.TimeoutExpired, OSError, ValueError):
        items = None
    if items is None:
        raise GateError("couldn't read secrets from Bitwarden")
    out = {}
    for key in keys:
        saved = [i for i in items if isinstance(i, dict) and i.get("key") == key
                 and isinstance(i.get("value"), str) and i["value"] not in (PENDING, "")]
        if saved:
            out[key] = max(saved, key=lambda i: i.get("revisionDate", ""))["value"]
    return out


def fetch_credentials(meta):
    """(identifier, secret) for an Argus index entry sourced from vault-gate."""
    ids = meta["secret_ids"]
    if "token" in ids:
        secret, ident = get_value(ids["token"]), ""
    else:
        ident, secret = get_value(ids["username"]), get_value(ids["password"])
    if secret == PENDING or ident == PENDING:
        raise GateError("that login hasn't been saved yet (the link wasn't opened, or it expired after "
                        "30 minutes); ask for a new link")
    return ident, secret


def status(meta):
    """'saved' | 'pending' | 'unknown' for a vault-gate sourced entry (never returns values)."""
    try:
        probe = meta["secret_ids"].get("password") or meta["secret_ids"].get("token")
        return "pending" if get_value(probe) == PENDING else "saved"
    except GateError:
        return "unknown"
