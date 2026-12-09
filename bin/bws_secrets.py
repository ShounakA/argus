#!/usr/bin/env python3
"""
Bitwarden Secrets Manager (`bws` CLI) integration for Argus.

Pulls the secrets in one BSM project and hands them to the `claude` subprocess
environment, so API keys need not sit in plaintext in config files.

- One bootstrap secret: BWS_ACCESS_TOKEN (machine-account token) in config/argus.env.
- One `bws secret list` call per cache_ttl_seconds, cached in memory only
  (nothing is written to disk).
- Failures NEVER block Argus: it logs and carries on without the secrets.
- The token is never injected into the claude subprocess (see strip_bootstrap_token).

CLI (prints names only, never values):
    python3 bin/bws_secrets.py status
    python3 bin/bws_secrets.py sync
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse

TOKEN_ENV = "BWS_ACCESS_TOKEN"
RUN_TIMEOUT = 30
RETRY_BACKOFF_SEC = 60

_PROJECT_ID_RE = re.compile(
    r"\A[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z"
)
_ENV_NAME_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}

# Names a vault secret may never set: the bootstrap token, and variables that
# change what code the child process loads or where it runs.
_DENY_EXACT = {
    TOKEN_ENV, "PATH", "HOME", "USER", "LOGNAME", "SHELL", "PWD", "TMPDIR",
    "NODE_OPTIONS", "NODE_PATH", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME",
    "BASH_ENV", "ENV", "IFS", "CLAUDE_CODE_OAUTH_TOKEN",
}
_DENY_PREFIXES = ("LD_", "DYLD_", "BWS_")

_BWS_SEARCH = ("/opt/homebrew/bin/bws", "/usr/local/bin/bws", os.path.expanduser("~/.cargo/bin/bws"))

# Error classification (first match wins).
_ERROR_RULES = (
    ("timeout", ("timed out",)),
    ("binary", ("binary not available", "failed to invoke")),
    ("auth", ("unauthorized", "invalid token", "access token", "401", "403",
              "invalid_client", "invalid_grant", "400 bad request")),
    ("network", ("network", "connection", "resolve", "download", "dns")),
)

AUTH_HINT = ("Bitwarden rejected the machine-account access token (BWS_ACCESS_TOKEN) — it was "
             "likely revoked, expired, or belongs to another region. Create a new token "
             "(Secrets Manager → Machine accounts → Access tokens), update config/argus.env, "
             "and check bitwarden.server_url for EU/self-hosted.")


class ConfigError(RuntimeError):
    """A configured value failed validation before bws ran; nothing was sent."""


def validate_project_id(project_id):
    candidate = (project_id or "").strip()
    if not candidate:
        raise ValueError("bitwarden.project_id is empty")
    if not _PROJECT_ID_RE.match(candidate):
        raise ValueError(f"bitwarden.project_id {candidate!r} is not a project UUID "
                         "(xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx)")
    return candidate


def validate_server_url(server_url):
    """The access token is sent to this endpoint, so a bad value is an exfiltration
    channel: require https (http only for loopback), a host, and no embedded creds."""
    candidate = (server_url or "").strip()
    if not candidate:
        return ""
    try:
        parts = urllib.parse.urlsplit(candidate)
    except ValueError as exc:
        raise ValueError(f"bitwarden.server_url {candidate!r} is not a valid URL: {exc}") from exc
    if parts.scheme not in ("https", "http"):
        raise ValueError(f"bitwarden.server_url {candidate!r} must be an https:// URL")
    if not parts.hostname:
        raise ValueError(f"bitwarden.server_url {candidate!r} has no host")
    if parts.username or parts.password:
        raise ValueError("bitwarden.server_url must not embed credentials (user:pass@host)")
    if parts.scheme == "http" and parts.hostname.lower() not in _LOOPBACK_HOSTS:
        raise ValueError(f"bitwarden.server_url {candidate!r} uses plaintext http:// — the access "
                         "token would cross the network unencrypted. Use https:// "
                         "(http:// is accepted only for localhost).")
    return candidate


def classify_error(message):
    low = message.lower()
    for kind, needles in _ERROR_RULES:
        if any(n in low for n in needles):
            return kind
    return "other"


def find_bws(cfg=None):
    explicit = (cfg or {}).get("binary_path")
    if explicit:
        return explicit if os.access(explicit, os.X_OK) else None
    found = shutil.which("bws")
    if found:
        return found
    for cand in _BWS_SEARCH:
        if os.access(cand, os.X_OK):
            return cand
    return None


def _summarize_stderr(raw):
    """Reduce a bws (color-eyre) error dump to its cause lines."""
    text = raw.replace("\x1b", "").strip()
    causes = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith(("Location:", "Backtrace omitted", "Run with ")):
            break
        if s not in ("", "Error:"):
            cause = re.sub(r"^\d+:\s*", "", s)
            if cause:
                causes.append(cause)
    return "; ".join(causes) if causes else text


def _run_bws_list(bws, access_token, project_id, server_url):
    # `--` so the project id can never be read as a flag. Minimal env: the child gets
    # the token (and server URL), never Argus's other credentials.
    cmd = [bws, "secret", "list", "--output", "json", "--", project_id]
    env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "BWS_CONFIG_FILE", "BWS_PROFILE")
           if k in os.environ}
    env["NO_COLOR"] = "1"
    env[TOKEN_ENV] = access_token
    if server_url:
        env["BWS_SERVER_URL"] = server_url
    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True,
                              timeout=RUN_TIMEOUT, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"bws timed out after {RUN_TIMEOUT}s fetching secrets")
    except OSError as exc:
        raise RuntimeError(f"failed to invoke bws: {exc}")
    if proc.returncode != 0:
        err = _summarize_stderr(proc.stderr or proc.stdout or "")
        raise RuntimeError(f"bws exited {proc.returncode}: {err[:200]}")
    raw = proc.stdout.strip()
    if not raw:
        return {}, ["bws returned no output (empty project?)"]
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"bws returned non-JSON output: {exc}")
    if not isinstance(payload, list):
        raise RuntimeError(f"bws returned unexpected shape: {type(payload).__name__}")
    secrets, warnings = {}, []
    for item in payload:
        key = item.get("key") if isinstance(item, dict) else None
        value = item.get("value") if isinstance(item, dict) else None
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        if _ENV_NAME_RE.match(key):
            secrets[key] = value
        else:
            warnings.append(f"skipping secret {key!r}: not a valid env-var name")
    return secrets, warnings


def fetch_secrets(cfg, access_token):
    """Raw fetch → (secrets, warnings). Raises RuntimeError / ConfigError."""
    if not access_token:
        raise RuntimeError(f"{TOKEN_ENV} is not set")
    try:
        project_id = validate_project_id(cfg.get("project_id", ""))
        server_url = validate_server_url(cfg.get("server_url", ""))
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    bws = find_bws(cfg)
    if bws is None:
        raise RuntimeError("bws binary not available — install it (e.g. `brew install bitwarden/tap/bws` "
                           "or https://github.com/bitwarden/sdk-sm/releases) or set bitwarden.binary_path")
    return _run_bws_list(bws, access_token, project_id, server_url)


def filter_secrets(secrets, cfg):
    """Apply the allowlist (`only`) and the deny rules. Returns (kept, skipped_names)."""
    only = {str(n) for n in (cfg.get("only") or [])}
    kept, skipped = {}, []
    for name, value in secrets.items():
        if name in _DENY_EXACT or name.startswith(_DENY_PREFIXES) or (only and name not in only):
            skipped.append(name)
        else:
            kept[name] = value
    return kept, skipped


def strip_bootstrap_token(env):
    """Remove the bootstrap token (and anything bws-related) from an env dict that is
    about to be handed to Claude, so its Bash tool can never read it."""
    for k in [k for k in env if k == TOKEN_ENV or k.startswith("BWS_")]:
        env.pop(k, None)
    return env


class SecretProvider:
    """In-memory cached view of the project's secrets for the long-running daemon."""

    def __init__(self, log=print):
        self.log = log
        self._secrets = {}
        self._fetched_at = 0.0
        self._next_retry = 0.0
        self._announced = False
        self._last_error = None

    @property
    def last_error(self):
        return self._last_error

    def get(self, cfg):
        """Secrets to inject into the claude env ({} when disabled/failing). Never raises."""
        if not cfg.get("enabled"):
            return {}
        ttl = float(cfg.get("cache_ttl_seconds", 300))
        now = time.time()
        if self._fetched_at and ttl > 0 and now - self._fetched_at < ttl:
            return self._secrets
        if now < self._next_retry:
            return self._secrets  # last good (possibly empty) while backing off
        token = os.environ.get(TOKEN_ENV, "").strip()
        try:
            secrets, warnings = fetch_secrets(cfg, token)
        except Exception as exc:  # never block Argus
            msg = str(exc)
            kind = classify_error(msg)
            self._last_error = msg
            self._next_retry = now + RETRY_BACKOFF_SEC
            if kind == "auth":
                self._secrets = {}  # never keep serving secrets after the token is rejected
                msg = f"{AUTH_HINT} ({msg})"
            self.log(f"[bitwarden] fetch failed ({kind}): {msg}")
            # Stale fallback only for transport failures; otherwise it would mask a real problem.
            return self._secrets if kind in ("network", "timeout") else {}
        for w in warnings:
            self.log(f"[bitwarden] {w}")
        kept, skipped = filter_secrets(secrets, cfg)
        if skipped:
            self.log(f"[bitwarden] not applying {len(skipped)} secret(s) (denied or not in `only`): "
                     + ", ".join(sorted(skipped)))
        changed = set(kept) != set(self._secrets)
        self._secrets, self._fetched_at, self._last_error = kept, now, None
        if not self._announced or changed:
            self.log(f"[bitwarden] applied {len(kept)} secret(s): {', '.join(sorted(kept)) or '(none)'}")
            self._announced = True
        return self._secrets


# --- CLI (names only, never values) -----------------------------------------

def _cli(argv):
    import settings
    env_path = settings.PATHS.env
    if os.path.exists(env_path):
        for line in open(env_path):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                os.environ[k.strip()] = v.strip()
    cfg = settings.load().get("bitwarden", {})
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd not in ("status", "sync"):
        print("usage: bws_secrets.py [status|sync]")
        return 2
    print(f"enabled:      {bool(cfg.get('enabled'))}")
    print(f"token set:    {bool(os.environ.get(TOKEN_ENV, '').strip())}  ({TOKEN_ENV} in config/argus.env)")
    print(f"project_id:   {cfg.get('project_id') or '(unset)'}")
    print(f"server_url:   {cfg.get('server_url') or '(default: US cloud)'}")
    print(f"only:         {cfg.get('only') or '(all non-denied)'}")
    print(f"bws binary:   {find_bws(cfg) or 'NOT FOUND'}")
    try:
        secrets, warnings = fetch_secrets(cfg, os.environ.get(TOKEN_ENV, "").strip())
    except Exception as exc:
        msg = str(exc)
        print(f"fetch:        FAILED — {AUTH_HINT + ' ' if classify_error(msg) == 'auth' else ''}{msg}")
        return 1
    kept, skipped = filter_secrets(secrets, cfg)
    for w in warnings:
        print(f"warning:      {w}")
    print(f"fetch:        ok, {len(secrets)} secret(s) in project")
    print(f"would apply:  {', '.join(sorted(kept)) or '(none)'}")
    if skipped:
        print(f"not applied:  {', '.join(sorted(skipped))}")
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv))
