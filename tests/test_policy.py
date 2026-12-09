"""policy.py: the file tools, the bash sandbox and the claude-CLI rules all enforce the SAME lists, and every state file
the code writes is either protected or deliberately writable. Run: python3 -I tests/test_policy.py"""
import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import policy  # noqa: E402
import shell  # noqa: E402  (tools/shell.py)
import toolkit  # noqa: E402
from tool_api import ROOT as REAL_ROOT, Ctx, Paths, ToolError  # noqa: E402

n = 0


def check(cond, what, got=""):
    global n
    assert cond, f"{what}: {str(got)[:300]}"
    n += 1


ctx = Ctx({})
S, P = policy.SECRET_PATHS, policy.PROTECTED_PATHS
abs_ = lambda rel: os.path.join(REAL_ROOT, rel)  # noqa: E731
RD = lambda cfg: policy.claude_cli_args(cfg, REAL_ROOT)  # noqa: E731

# --- the lists themselves ----------------------------------------------------------------------
check(set(S) <= set(P), "every secret path is also protected")
check(len(P) == len(set(P)) and len(S) == len(set(S)), "no duplicate entries")
for must in ("bin", "config", "tools", "skills", "tests", ".git", ".gitignore", "CLAUDE.md", "data/sessions", "data/a2a_tasks.json"):
    check(must in P, f"{must} is protected")
check(not set(policy.DELIBERATELY_WRITABLE) & set(P), "nothing is both protected and 'deliberately writable'")

# --- 1. file tools -------------------------------------------------------------------------------------
for rel in S:
    for probe in (rel, rel + "/child"):
        try:
            policy.check_read(probe, ctx)
            check(False, f"check_read refuses {probe}")
        except ToolError as e:
            check("blocked" in str(e), f"check_read refuses {probe}", e)
for rel in P:
    for probe in (rel, rel + "/child"):
        try:
            policy.check_write(probe, ctx)
            check(False, f"check_write refuses {probe}")
        except ToolError as e:
            check("protected" in str(e), f"check_write refuses {probe}", e)
for rel in policy.DELIBERATELY_WRITABLE + ["README.md"]:
    check(policy.check_write(rel, ctx).endswith(rel), f"check_write allows {rel}")
for bad in ("/etc/passwd", "../outside", os.path.expanduser("~/.ssh/id_rsa")):
    for fn in (policy.check_read, policy.check_write):
        try:
            fn(bad, ctx)
            check(False, f"{fn.__name__} refuses {bad}")
        except ToolError:
            check(True, f"{fn.__name__} refuses {bad}")
# a symlink inside the project must not be a way around the lists
link = abs_("data/scratch_link_test")
try:
    os.makedirs(abs_("data"), exist_ok=True)
    os.symlink(abs_("config/argus.env"), link)
    try:
        policy.check_read("data/scratch_link_test", ctx)
        check(False, "a symlink to a secret is refused")
    except ToolError:
        check(True, "a symlink to a secret is refused")
finally:
    if os.path.islink(link):
        os.remove(link)

# --- 2. bash sandbox ---------------------------------------------------------------------------------------
prof = shell.sandbox_profile(ctx)
lines = {ln.split(" ", 1)[0] + " " + ln.split(" ", 2)[1]: ln for ln in prof.splitlines() if ln.startswith("(deny file-")}
write_deny = next(ln for ln in prof.splitlines() if ln.startswith("(deny file-write*") and "subpath" in ln)
read_deny = [ln for ln in prof.splitlines() if ln.startswith("(deny file-read*") and "subpath" in ln][-1]  # the secrets rule
for rel in P:
    check(f'(subpath "{abs_(rel)}")' in write_deny, f"sandbox denies writing {rel}")
for rel in S:
    check(f'(subpath "{abs_(rel)}")' in read_deny, f"sandbox denies reading {rel}")
check("(deny network*)" in prof, "sandbox has no network")
prof2 = shell.sandbox_profile(Ctx({"gateway": {"sandbox": {"extra_read": ["/tmp/r"], "extra_write": ["/tmp/w"]}}}))
check('(subpath "/private/tmp/r")' in prof2 or '(subpath "/tmp/r")' in prof2, "extra_read reaches the profile")

# --- 3. claude -p mode ---------------------------------------------------------------------------------------
check(RD({}) is None and RD({"gateway": {"enabled": False}}) is None, "disabled gateway adds no flags")
args = RD({"gateway": {"enabled": True, "bash": True, "deny": ["Bash(rm:*)"],
                                           "sandbox": {"extra_read": ["/x/r"], "extra_write": ["/x/w"]}}})
settings = json.loads(args[args.index("--settings") + 1])["sandbox"]
fs = settings["filesystem"]
for rel in S:
    check(f"{REAL_ROOT}/{rel}" in fs["denyRead"], f"claude sandbox denies reading {rel}")
for rel in P:
    check(f"{REAL_ROOT}/{rel}" in fs["denyWrite"], f"claude sandbox denies writing {rel}")
check(fs["allowRead"] == [REAL_ROOT, "/x/r"] and fs["allowWrite"] == ["/x/w"], "extra paths pass through")
check(settings["allowUnsandboxedCommands"] is False and settings["failIfUnavailable"] is True, "no unsandboxed escape hatch")
deny = args[args.index("--disallowedTools") + 1:]
for rel in S:
    check(any(d.startswith("Read(") and f"{REAL_ROOT}/{rel}" in d for d in deny), f"claude Read rule for {rel}")
for rel in P:
    for tool in ("Edit", "Write"):
        check(any(d.startswith(tool + "(") and f"{REAL_ROOT}/{rel}" in d for d in deny), f"claude {tool} rule for {rel}")
check("Bash(rm:*)" in deny, "owner's extra deny rules are kept")
check("Bash" not in args[args.index("--allowedTools") + 1].split(","), "Bash is never in the allow list")

# --- the daemon resolves its root the same way ---------------------------------------------------------------------
import daemon  # noqa: E402
check(daemon.Daemon(channels={}).paths.root == REAL_ROOT == os.path.realpath(ROOT), "the daemon runs on the resolved project root")
import claude_cli  # noqa: E402
check(claude_cli.policy is policy, "the claude -p path builds its flags from policy.py")

# --- every state file the code writes is protected or deliberately writable --------------------------------------
found = set()
for f in glob.glob(os.path.join(ROOT, "bin", "*.py")) + glob.glob(os.path.join(ROOT, "tools", "*.py")) + glob.glob(os.path.join(ROOT, "browser", "*.py")):
    if os.path.basename(f) == "policy.py":
        continue
    src = open(f, encoding="utf-8").read()
    for m in re.finditer(r'"data",\s*"([A-Za-z0-9_.\-]+)"(?:,\s*"([A-Za-z0-9_.\-]+)")?', src):
        found.add("data/" + m.group(1))
    for m in re.finditer(r'["\'/]data/([A-Za-z0-9_.\-]+)', src):
        found.add("data/" + m.group(1))
covered = lambda rel: any(rel == p or rel.startswith(p + "/") for p in P + policy.DELIBERATELY_WRITABLE)  # noqa: E731
unknown = sorted(r for r in found if not covered(r))
check(len(found) >= 8, "the scan finds the state files", sorted(found))
check(not unknown, "every data/ path the code uses is protected or deliberately writable; add new ones to policy.py", unknown)

# --- end to end: the sandbox really stops a .git hook write ----------------------------------------------------
if os.path.isdir(abs_(".git")) and os.path.exists("/usr/bin/sandbox-exec"):
    tools = toolkit.load_tools("harness")
    r = toolkit.call_tool("bash", json.dumps({"command": "echo x > .git/hooks/pre-commit"}), ctx, tools)
    check("Operation not permitted" in r and not os.path.exists(abs_(".git/hooks/pre-commit")), "bash cannot plant a git hook", r)
    r = toolkit.call_tool("write_file", json.dumps({"path": ".git/hooks/pre-commit", "content": "x"}), ctx, tools)
    check("protected" in r, "write_file cannot plant a git hook", r)

# --- the guards follow ctx.paths, not the real project ----------------------------------------------------------
import tempfile  # noqa: E402
tmp = os.path.realpath(tempfile.mkdtemp())
tctx = Ctx({}, paths=Paths(tmp))
for rel in ("data/tasks.json", "bin/x.py", ".git/config", "config/argus.env"):
    try:
        policy.check_write(rel, tctx)
        check(False, f"temp-root check_write refuses {rel}")
    except ToolError as e:
        check("protected" in str(e) or "blocked" in str(e), f"temp-root check_write refuses {rel}", e)
check(policy.check_write("data/scratch/a.txt", tctx) == os.path.join(tmp, "data", "scratch", "a.txt"),
      "a relative path resolves against the temp root, not the real project")
try:
    policy.check_read(abs_("README.md"), tctx)
    check(False, "the real project is outside a temp-root ctx")
except ToolError as e:
    check("outside" in str(e), "the real project is outside a temp-root ctx", e)
tprof = shell.sandbox_profile(tctx)
check(f'(subpath "{tmp}")' in tprof and f'(subpath "{REAL_ROOT}")' not in tprof, "sandbox profile is built for the temp root")
check(f"{tmp}/bin" in " ".join(policy.claude_cli_args({"gateway": {"enabled": True, "bash": True}}, tmp)),
      "claude -p rules are built for the given root")

print(f"ALL OK ({n} checks)")
