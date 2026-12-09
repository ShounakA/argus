"""argus_vault.request returns (status, body) without touching stdout; run_request prints the same text as before.
No network and no Keychain: curl and the credential lookups are stubbed. Run: python3 -I tests/test_vault_request.py"""
import contextlib
import io
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
import argus_vault as v  # noqa: E402

n = 0


def check(cond, what):
    global n
    assert cond, what
    n += 1


v.get_item = lambda h: {"agent_use": True, "origin": "https://x.test"}
v.check_url_for_item = lambda meta, url: None
v.get_credentials = lambda h: ("user", "s3cr3t-value")
v.build_request_config = lambda *a, **k: "config"
curl = {}


def fake_run(cmd, **kw):
    return subprocess.CompletedProcess(cmd, curl["rc"], curl["out"], curl.get("err", ""))


v.subprocess.run = fake_run

curl.update(rc=0, out='{"ok":1}\n[HTTP 200]\n')
check(v.request("h", "https://x.test/a") == (200, '{"ok":1}'), "status and body are split")

curl.update(out="\n[HTTP 500]\n")  # curl's -w format always starts with a newline, so an empty body looks like this
check(v.request("h", "https://x.test/a") == (500, ""), "empty body keeps the status")

curl.update(out="x" * (v.MAX_OUTPUT + 500) + "\n[HTTP 200]\n")
st, body = v.request("h", "https://x.test/a")
check(st == 200 and len(body) == v.MAX_OUTPUT, "a long body is cut but the status survives")  # old code lost it

curl.update(out="no trailer at all")
check(v.request("h", "https://x.test/a") == (0, "no trailer at all"), "missing trailer gives status 0")

buf = io.StringIO()
curl.update(out='{"ok":1}\n[HTTP 200]\n')
with contextlib.redirect_stdout(buf):
    rc = v.run_request("h", "https://x.test/a")
check(rc == 0 and buf.getvalue() == '{"ok":1}\n[HTTP 200]\n', "run_request prints exactly the old text")

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    v.request("h", "https://x.test/a")
check(buf.getvalue() == "", "request() writes nothing to stdout")

curl.update(rc=6, out="", err="could not resolve s3cr3t-value or user")
try:
    v.request("h", "https://x.test/a")
    check(False, "curl failure raises")
except v.VaultError as e:
    check("s3cr3t-value" not in str(e) and "<hidden>" in str(e), "curl errors are scrubbed of the secret")

seen = {}
v.subprocess.run = lambda cmd, **kw: (seen.update(cmd=cmd), fake_run(cmd, **kw))[1]
curl.update(rc=0, out='{"ok":1}\n[HTTP 200]\n[H:mcp-session-id:sess-9]\n[H:x-other:]\n')
check(v.request_ex("h", "https://x.test/a", capture=("mcp-session-id", "X-Other")) ==
      (200, '{"ok":1}', {"mcp-session-id": "sess-9", "x-other": ""}), "request_ex returns the captured headers")
w = seen["cmd"][seen["cmd"].index("-w") + 1]
check("%header{mcp-session-id}" in w and "%header{X-Other}" in w, "curl is asked for exactly those headers")
curl.update(out='body\n[HTTP 200]\n')
check(v.request_ex("h", "https://x.test/a", capture=("mcp-session-id",)) == (200, 'body', {"mcp-session-id": ""}),
      "a header that did not come back is an empty string")
curl.update(out='no trailer at all')
check(v.request_ex("h", "https://x.test/a", capture=("mcp-session-id",)) == (0, 'no trailer at all', {"mcp-session-id": ""}),
      "no trailer still gives status 0 when capturing")
try:
    v.request_ex("h", "https://x.test/a", capture=("bad header",))
    check(False, "bad header names are refused")
except v.VaultError:
    check(True, "bad header names are refused")
check("-w" in seen["cmd"] and seen["cmd"][seen["cmd"].index("-w") + 1] != "\n[HTTP %{http_code}]\n", "capture changes the -w format")
v.request("h", "https://x.test/a")
check(seen["cmd"][seen["cmd"].index("-w") + 1] == "\n[HTTP %{http_code}]\n", "plain request() keeps the old -w format")

v.get_item = lambda h: {"agent_use": False}
try:
    v.request("h", "https://x.test/a")
    check(False, "agent_use off is refused")
except v.VaultError:
    check(True, "agent_use off is refused")

print(f"ALL OK ({n} checks)")
