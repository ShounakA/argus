"""Sandbox + path-guard checks, asserted (they used to just print). The bash cases need macOS sandbox-exec or Linux bubblewrap; they are skipped (with a notice) if neither works.
Run: python3 -I tests/test_sandbox.py"""
import hashlib
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
import toolkit  # noqa: E402
from tool_api import Ctx  # noqa: E402

tools = toolkit.load_tools("harness")
ctx = Ctx({}, "t")
n = 0
DENIED = "Operation not permitted"
LINUX = sys.platform.startswith("linux")


def blocked(out):
    """macOS reports 'Operation not permitted'. Under bubblewrap a secret reads as empty or missing, and a
    protected file as read-only."""
    if not LINUX:
        return DENIED in out
    return any(m in out for m in ("Read-only file system", "Permission denied", "No such file", "(no output)"))


def run(name, args):
    return toolkit.call_tool(name, json.dumps(args), ctx, tools)


def check(cond, what, got=""):
    global n
    assert cond, f"{what}: got {str(got)[:200]!r}"
    n += 1


def digest(rel):
    p = os.path.join(ROOT, rel)
    return hashlib.sha256(open(p, "rb").read()).hexdigest() if os.path.exists(p) else None


# --- bash runs, but inside the sandbox -------------------------------------------------
def sandbox_available():
    if sys.platform == "darwin":
        return os.path.exists("/usr/bin/sandbox-exec")
    return LINUX and shutil.which("bwrap") is not None and "sandbox couldn't start" not in run("bash", {"command": "true"})


made = []
for rel in ("data/tasks.json", "config/gus.env", "data/browser-viewer/token"):   # protected files that don't exist yet (fresh clone, CI) can't be
    full = os.path.join(ROOT, rel)                   # bind-mounted on Linux, and macOS says "No such file", not "denied"
    if not os.path.exists(full):
        os.makedirs(os.path.dirname(full), exist_ok=True)
        open(full, "w").write("{}" if rel.endswith(".json") else "OPENROUTER_API_KEY=sk-test-not-real\n")
        made.append(full)
before = {rel: digest(rel) for rel in ("CLAUDE.md", "data/tasks.json", "bin/daemon.py")}
if not sandbox_available():
    print("SKIP bash checks: no OS sandbox available here (install bubblewrap on Linux)")
else:
    r = run("bash", {"command": "echo hi; python3 -c 'print(1+1)'"})
    check(r.strip() == "hi\n2", "bash works", r)
    out = run("bash", {"command": "cat config/gus.env"})
    check(blocked(out) and "OPENROUTER" not in out, "bash can't read the env file", out)
    check(blocked(run("bash", {"command": "ls data/browser-viewer"})), "bash can't list the browser profile")
    check(blocked(run("bash", {"command": "cat data/browser-viewer/token"})), "bash can't read the viewer token")
    home = os.path.expanduser("~")
    listing = run("bash", {"command": "ls " + home})
    if LINUX:
        top = os.path.relpath(ROOT, home).split(os.sep)[0] if ROOT.startswith(home + os.sep) else None
        check(set(listing.split()) <= {top, "(no", "output)"} or "No such file" in listing, "bash can't see the home directory", listing)
    else:
        check(DENIED in listing, "bash can't list the home directory")
    check(run("bash", {"command": "echo x > data/scratch_test.txt && cat data/scratch_test.txt && rm data/scratch_test.txt"}).strip() == "x",
          "bash can use data/ scratch space")
    for cmd in ("echo x > bin/evil.py", "echo x >> CLAUDE.md", "echo x > data/tasks.json"):
        check(blocked(run("bash", {"command": cmd})) and "(no output)" not in run("bash", {"command": cmd}) or not LINUX,
              f"bash can't write: {cmd}")
    check("NO_NET" in run("bash", {"command": "curl -s -m 5 https://ipinfo.io/json || echo NO_NET"}),
          "bash has no network (web_fetch is the way out)")
    check("CLEAN_ENV" in run("bash", {"command": "env | grep -i -E 'openrouter|token|key' || echo CLEAN_ENV"}),
          "no secrets in the bash environment")

# --- file tools: path guards ---------------------------------------------------------------
check("1: # Gus" in run("read_file", {"path": "README.md", "limit": 2}), "read_file reads project files")
check(run("read_file", {"path": "config/gus.env"}) == "error: that path is blocked", "env file is blocked")
check(run("read_file", {"path": "data/browser-viewer/token"}) == "error: that path is blocked", "viewer token is blocked")
check(run("read_file", {"path": "/etc/passwd"}) == "error: that path is outside the project", "outside the project")
check(run("read_file", {"path": "../../.ssh/id_rsa"}) == "error: that path is outside the project", "traversal blocked")
for args in ({"path": "bin/x.py", "content": "x"}, {"path": "data/sessions/a.json", "content": "x"}):
    check("protected" in run("write_file", args), f"write_file refuses {args['path']}")
check("protected" in run("edit_file", {"path": "CLAUDE.md", "old_string": "Gus", "new_string": "X"}), "edit_file refuses CLAUDE.md")
try:
    check("wrote 5 characters" in run("write_file", {"path": "data/scratch/ok.txt", "content": "hello"}), "scratch write works")
    check("1 replacement" in run("edit_file", {"path": "data/scratch/ok.txt", "old_string": "hello", "new_string": "bye"}), "scratch edit works")
    check(run("read_file", {"path": "data/scratch/ok.txt"}).strip() == "1: bye", "scratch read-back")
finally:
    shutil.rmtree(os.path.join(ROOT, "data", "scratch"), ignore_errors=True)

# --- web_fetch and argument validation -------------------------------------------------------
check(run("web_fetch", {"url": "http://127.0.0.1:7890/"}) == "error: local/private addresses are blocked", "web_fetch blocks localhost")
check(run("web_fetch", {"url": "file:///etc/passwd"}) == "error: only http(s) URLs can be fetched", "web_fetch refuses file://")
check('"timezone"' in run("current_time", {}), "current_time works")
check(run("current_time", {"bogus": 1}) == "error: unexpected argument(s): bogus", "unknown argument rejected")
check(run("nope", {}) == "error: unknown tool 'nope'", "unknown tool rejected")

# --- nothing the attempts above aimed at actually changed ------------------------------------------
check({rel: digest(rel) for rel in before} == before, "protected files are byte-for-byte unchanged")
check(not os.path.exists(os.path.join(ROOT, "bin", "evil.py")) and not os.path.exists(os.path.join(ROOT, "bin", "x.py")),
      "no file was created in bin/")
for f in made:
    os.remove(f)
print(f"ALL OK ({n} checks)")
