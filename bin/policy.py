"""
Access policy: what the model may read and write, in ONE place.

Two lists (project-relative):
  SECRET_PATHS     never readable or writable by the model (tokens, logins, WhatsApp session, browser profile)
  PROTECTED_PATHS  never writable: secrets plus Argus's own code, config, instructions and state. Self-modification
                   would let a prompt-injected message switch off these very rules, so only the owner edits these.

Everything else under the project is readable and writable (data/scratch, docs, ...). Outside the project: nothing,
except gateway.sandbox.extra_read / extra_write from config.json.

The same two lists are enforced three ways, and all three are rendered from here so they cannot drift apart:
  check_read / check_write   the Python file tools (tools/files.py)
  seatbelt_profile           the macOS sandbox around the `bash` tool (tools/shell.py)
  bwrap_args                 the Linux (bubblewrap) equivalent, also used under WSL2
  claude_cli_args            sandbox settings and permission rules for the optional `claude -p` mode (daemon.py)
tests/test_policy.py checks that the three agree.
"""
import json
import os
import sys

from tool_api import ToolError, abs_, extra_paths, resolve, within

SECRET_PATHS = ["config/argus.env", "whatsapp/auth", "data/vault", "data/browser-viewer"]
PROTECTED_PATHS = SECRET_PATHS + [
    "bin", "config", "whatsapp", "CLAUDE.md", "install.sh", "browser", ".venv",
    "tools", "skills", "connectors", "tests",                       # code and instructions: owner-reviewed only
    ".git", ".gitignore",                                            # a writable .git/hooks would run on the owner's next commit
    "data/skill_proposals", "data/connector_proposals",              # written only by the validated propose tools
    "data/tasks.json", "data/work.json", "data/usage.jsonl", "data/schedule.json", "data/state.json", "data/.turn.json",
    "data/sessions", "data/archive", "data/memory.db", "data/a2a_tasks.json", "data/facts.json", "data/wa_inbox.jsonl", "data/location.json", "data/.lock"]

# Writable on purpose (listed so tests can tell "deliberate" from "forgotten"):
#   data/scratch  the model's working space
#   data/notes.md the model's own memory (also written through note_append; the file tools can edit it too)
#   docs, logs    documentation, and the log files (readable; writable too, which is a known soft spot)
DELIBERATELY_WRITABLE = ["data/scratch", "data/notes.md", "docs", "logs"]


# --- 1. the Python file tools ---------------------------------------------------------------

def check_read(p, ctx):
    root = ctx.paths.root
    rp = resolve(p, root)
    if not any(within(rp, b) for b in [root] + extra_paths(ctx, "extra_read")):
        raise ToolError("that path is outside the project")
    if any(within(rp, abs_(s, root)) for s in SECRET_PATHS):
        raise ToolError("that path is blocked")
    return rp


def check_write(p, ctx):
    root = ctx.paths.root
    rp = resolve(p, root)
    if not any(within(rp, b) for b in [root] + extra_paths(ctx, "extra_write")):
        raise ToolError("that path is outside the project")
    if any(within(rp, abs_(s, root)) for s in PROTECTED_PATHS):
        raise ToolError("that path is protected; use the argus tools for tasks, schedule and notes")
    return rp


# --- 2. the sandbox around `bash` (macOS Seatbelt, Linux bubblewrap) -----------------------------------------------

def _sbpl(path):
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def seatbelt_profile(root, extra_read=(), extra_write=()):
    """Seatbelt profile (last matching rule wins): no network, writes only inside the project minus protected
    paths (plus /tmp), reads only the project minus secrets (the home directory is denied)."""
    home = os.path.realpath(os.path.expanduser("~"))
    w_ok = [root, "/private/tmp", "/private/var/folders"]  # macOS paths + list(extra_write)
    r_ok = [root] + list(extra_read)
    lines = ["(version 1)", "(allow default)", "(deny network*)", "(deny file-write*)",
             "(allow file-write* " + " ".join(f"(subpath {_sbpl(p)})" for p in w_ok) +
             ' (literal "/dev/null") (literal "/dev/dtracehelper"))',
             "(deny file-write* " + " ".join(f"(subpath {_sbpl(abs_(p, root))})" for p in PROTECTED_PATHS) + ")",
             f"(deny file-read* (subpath {_sbpl(home)}))",
             "(allow file-read* " + " ".join(f"(subpath {_sbpl(p)})" for p in r_ok) + ")",
             "(deny file-read* " + " ".join(f"(subpath {_sbpl(abs_(p, root))})" for p in SECRET_PATHS) + ")"]
    return "\n".join(lines)


def bwrap_args(root, extra_read=(), extra_write=()):
    """bubblewrap argv prefix (Linux/WSL2): no network, a fresh /tmp, system dirs read-only, the project writable,
    PROTECTED_PATHS read-only on top of it, SECRET_PATHS hidden (a directory becomes an empty tmpfs, a file becomes
    /dev/null). The home directory is not mounted at all except the parents of the project. Mounts later in the
    list win. Caveat: a protected path that does not exist yet cannot be bind-mounted, so it stays creatable;
    Argus creates its state files at startup, so in practice they all exist."""
    a = ["bwrap", "--die-with-parent", "--new-session", "--unshare-all",
         "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for d in ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/etc"):
        a += ["--ro-bind-try", d, d]
    for d in extra_read:
        a += ["--ro-bind-try", d, d]
    a += ["--bind", root, root]
    for d in extra_write:
        a += ["--bind-try", d, d]
    for rel in PROTECTED_PATHS:
        full = abs_(rel, root)
        if os.path.exists(full):
            a += ["--ro-bind", full, full]
    for rel in SECRET_PATHS:
        full = abs_(rel, root)
        if os.path.isdir(full):
            a += ["--tmpfs", full]
        elif os.path.exists(full):
            a += ["--ro-bind", "/dev/null", full]
    return a + ["--chdir", root]


# --- 3. the optional `claude -p` mode -----------------------------------------------------------

def claude_cli_args(config, root):
    """Claude CLI flags for the tool-gateway mode: a restricted built-in toolset, the
    Argus MCP server (typed tools), and deny rules for secrets + Argus's own code/config.
    Returns None when the gateway is disabled (legacy allowed_tools mode)."""
    gw = config.get("gateway", {})
    if not gw.get("enabled"):
        return None
    builtin = gw.get("builtin_tools", "Read,Write,Edit,WebSearch,WebFetch")
    settings_args = []
    if gw.get("bash"):
        # Bash exists ONLY inside the OS sandbox (macOS Seatbelt). There is no unsandboxed
        # mode: no escape-hatch retry, and Claude refuses to start if the sandbox is unavailable.
        builtin += ",Bash"
        sb = gw.get("sandbox", {})
        settings_args = ["--settings", json.dumps({"sandbox": {
            "enabled": True,
            "failIfUnavailable": True,
            "allowUnsandboxedCommands": False,
            "autoAllowBashIfSandboxed": True,
            "filesystem": {
                # Read only the project (a narrower allow beats the wider deny); secrets
                # inside it are carved back out (a narrower deny beats the wider allow).
                "denyRead": ["~/"] + [f"{root}/{pth}" for pth in SECRET_PATHS],
                "allowRead": [root] + list(sb.get("extra_read", [])),
                # Writes default to the project dir; fence off code, config and state.
                "denyWrite": [f"{root}/{pth}" for pth in PROTECTED_PATHS],
                "allowWrite": list(sb.get("extra_write", [])),
            },
            # Strict allowlist: any other host is refused (never prompts, never hangs).
            "network": {"strictAllowlist": True,
                        "allowedDomains": list(sb.get("allowed_domains", []))},
            "credentials": {"envVars": [{"name": n, "mode": "deny"} for n in
                                        ("CLAUDE_CODE_OAUTH_TOKEN", "BWS_ACCESS_TOKEN")]},
        }})]
    mcp = json.dumps({"mcpServers": {"argus": {
        "command": sys.executable, "args": [os.path.join(root, "bin", "argus_mcp.py")]}}})
    # File tools run OUTSIDE the sandbox, so they get their own deny rules.
    # `//` = absolute path in permission-rule syntax.
    deny = [f"Read(/{root}/{pth}{'/**' if os.path.isdir(os.path.join(root, pth)) else ''})" for pth in SECRET_PATHS]
    deny += [f"{tool}(/{root}/{pth}{'/**' if os.path.isdir(os.path.join(root, pth)) else ''})" for pth in PROTECTED_PATHS for tool in ("Edit", "Write")]
    deny += list(gw.get("deny", []))
    # Bash is deliberately NOT in --allowedTools: sandboxed commands are auto-approved by the
    # sandbox itself, and an allow rule would also approve an unsandboxed retry.
    allowed = ",".join(t for t in builtin.split(",") if t != "Bash") + ",mcp__argus"
    return ["--restricted", "--strict-mcp-config", "--mcp-config", mcp, *settings_args,
            "--tools", builtin, "--allowedTools", allowed, "--disallowedTools", *deny]
