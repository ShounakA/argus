#!/usr/bin/env python3
"""
One-time Google sign-in for Argus. Run it yourself in Terminal (it refuses to run without a TTY):

    python3 bin/google_auth.py                       # Gmail + Calendar + Drive, all READ-ONLY
    python3 bin/google_auth.py --services calendar   # only some services
    python3 bin/google_auth.py --client-file ~/google_client_secret.json   # reuse an existing OAuth client

Opens Google's consent screen in your browser (loopback redirect + PKCE), then saves the OAuth client id/secret
and the refresh token as Bitwarden Secrets Manager secrets (GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET,
GOOGLE_REFRESH_TOKEN, GOOGLE_SCOPES) via `bws`. Nothing is written to disk, and the model never sees any of it.
Note: `bws` only takes values as command-line arguments, so the values are briefly visible to other processes
running as you while the save runs. Re-running replaces the secrets (e.g. to change scopes).

Before the first run, in Google Cloud Console: create a project, enable the Gmail/Calendar/Drive APIs, create an
OAuth client of type "Desktop app", add your account as a test user, and set the publishing status to
"In production" (otherwise Google expires the refresh token after 7 days).
"""
import argparse
import base64
import getpass
import hashlib
import http.server
import json
import os
import secrets
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vault_gate  # noqa: E402

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE_URLS = {
    "gmail": "https://www.googleapis.com/auth/gmail.readonly",
    "calendar": "https://www.googleapis.com/auth/calendar.readonly",
    "drive": "https://www.googleapis.com/auth/drive.readonly",
}
KEYS = ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN", "GOOGLE_SCOPES")


def scopes_for(services):
    return [SCOPE_URLS[s] for s in services]


def load_client_file(path):
    """(client_id, client_secret) from a Google 'Desktop app' client JSON (the file you download from Cloud Console).
    Only the client is read: any refresh token in a sibling file is never touched, so Argus gets its own grant."""
    try:
        data = json.load(open(os.path.expanduser(path)))
    except (OSError, ValueError) as exc:
        raise ValueError(f"can't read {path}: {exc}")
    c = data.get("installed")
    if not isinstance(c, dict) or not c.get("client_id") or not c.get("client_secret"):
        raise ValueError("that file isn't a Desktop-app OAuth client (expected an 'installed' section)")
    return c["client_id"], c["client_secret"]


def pkce_pair():
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def build_auth_url(client_id, redirect_uri, scopes, state, challenge):
    q = {"client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code", "scope": " ".join(scopes),
         "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
         "access_type": "offline", "prompt": "consent"}  # offline+consent => a refresh token is always issued
    return AUTH_URL + "?" + urllib.parse.urlencode(q)


def wait_for_code(state, port=0, timeout=300, open_url=None):
    """Start the loopback server; returns (code, redirect_uri, server_ready_callback-less). Raises on state mismatch."""
    result = {}
    done = threading.Event()

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            if q.get("state", [None])[0] != state:
                self.send_response(400); self.end_headers(); self.wfile.write(b"State mismatch.")
                return
            result["code"] = (q.get("code") or [None])[0]
            result["error"] = (q.get("error") or [None])[0]
            self.send_response(200); self.send_header("Content-Type", "text/plain"); self.end_headers()
            self.wfile.write(b"Argus is connected. You can close this tab.")
            done.set()

    srv = http.server.HTTPServer(("127.0.0.1", port), H)
    redirect_uri = f"http://127.0.0.1:{srv.server_port}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        if open_url:
            open_url(redirect_uri)
        if not done.wait(timeout):
            raise RuntimeError("timed out waiting for Google's response")
    finally:
        srv.shutdown()
    if result.get("error") or not result.get("code"):
        raise RuntimeError(f"Google returned an error: {result.get('error') or 'no code'}")
    return result["code"], redirect_uri


def exchange_code(client_id, client_secret, code, redirect_uri, verifier, token_url=TOKEN_URL):
    body = urllib.parse.urlencode({"client_id": client_id, "client_secret": client_secret, "code": code,
                                   "redirect_uri": redirect_uri, "grant_type": "authorization_code",
                                   "code_verifier": verifier}).encode()
    req = urllib.request.Request(token_url, data=body, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Google rejected the code: {exc.read().decode(errors='replace')[:200]}")


# --- Bitwarden ---------------------------------------------------------------------

def _bws(args):
    cfg = vault_gate._cfg()
    env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR") if k in os.environ}
    env["NO_COLOR"] = "1"
    env["BWS_ACCESS_TOKEN"] = vault_gate._bws_token(cfg["env_file"])
    p = subprocess.run([cfg["bws"], *args], env=env, capture_output=True, text=True, timeout=60,
                       stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise RuntimeError("bws failed: " + ((p.stderr or "").strip().splitlines() or ["unknown error"])[-1][:200])
    return json.loads(p.stdout) if p.stdout.strip() else None


def pick_project(choose=input):
    pid = vault_gate._cfg()["project_id"]
    if pid:
        return pid
    projects = _bws(["project", "list", "--output", "json"]) or []
    if len(projects) == 1:
        return projects[0]["id"]
    if not projects:
        raise RuntimeError("no Bitwarden Secrets Manager projects found; create one first")
    for i, p in enumerate(projects, 1):
        print(f"  {i}. {p['name']}")
    return projects[int(choose("Save the Google secrets in which project? number: ")) - 1]["id"]


def save_secrets(values, project_id):
    """Create or update each secret (by name, within the project)."""
    existing = _bws(["secret", "list", "--output", "json", "--", project_id]) or []
    for key, value in values.items():
        found = [s for s in existing if s.get("key") == key]
        if found:
            _bws(["secret", "edit", "--output", "json", "--value", value, "--", found[0]["id"]])
        else:
            _bws(["secret", "create", "--output", "json", "--", key, value, project_id])


def main(argv=None):
    ap = argparse.ArgumentParser(description="Connect Argus to your Google account (one time).")
    ap.add_argument("--client-file", help="Google OAuth client JSON to reuse (Desktop app type), e.g. from another tool")
    ap.add_argument("--services", default="gmail,calendar,drive", help="comma list of gmail,calendar,drive")
    a = ap.parse_args(argv)
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.exit("This needs an interactive Terminal (it asks for a secret). Argus can't run it for you.")
    services = [s.strip() for s in a.services.split(",") if s.strip()]
    if not services or any(s not in SCOPE_URLS for s in services):
        sys.exit("--services must be a comma list of: " + ", ".join(SCOPE_URLS))
    scopes = scopes_for(services)

    if a.client_file:
        try:
            client_id, client_secret = load_client_file(a.client_file)
        except ValueError as exc:
            sys.exit(str(exc))
        print("Using the OAuth client from " + a.client_file + " (the client only; you'll get a new, separate sign-in).")
    else:
        have = vault_gate.get_named(("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"))
        client_id = have.get("GOOGLE_CLIENT_ID") or input("OAuth client ID (Desktop app): ").strip()
        client_secret = have.get("GOOGLE_CLIENT_SECRET") or getpass.getpass("OAuth client secret (hidden): ").strip()
    if not client_id or not client_secret:
        sys.exit("client id and secret are required")
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(16)

    def opener(redirect_uri):
        url = build_auth_url(client_id, redirect_uri, scopes, state, challenge)
        print("\nOpening Google's consent screen. If nothing opens, paste this URL into your browser:\n\n  " + url + "\n")
        webbrowser.open(url)

    code, redirect_uri = wait_for_code(state, open_url=opener)
    tok = exchange_code(client_id, client_secret, code, redirect_uri, verifier)
    if not tok.get("refresh_token"):
        sys.exit("Google didn't return a refresh token. Remove Argus at myaccount.google.com/permissions and re-run.")
    project = pick_project()
    save_secrets({"GOOGLE_CLIENT_ID": client_id, "GOOGLE_CLIENT_SECRET": client_secret,
                  "GOOGLE_REFRESH_TOKEN": tok["refresh_token"], "GOOGLE_SCOPES": " ".join(scopes)}, project)
    print("Saved to Bitwarden. Connected scopes:\n  " + "\n  ".join(scopes))
    print("Argus can use Google on its next message (no restart needed).")


if __name__ == "__main__":
    main()
