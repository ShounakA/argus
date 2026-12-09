"""bash — a shell inside an OS sandbox: macOS Seatbelt, or bubblewrap on Linux/WSL2. Harness-only: in claude_cli mode Claude Code's own
sandboxed Bash is used (exposing this over MCP would bypass that, so the MCP surface never loads it)."""
import os
import shutil
import subprocess
import sys

from argus_common import clip
from policy import bwrap_args, seatbelt_profile
from tool_api import S, ToolError, extra_paths, schema

SURFACE = "harness"


def sandbox_profile(ctx):
    """Seatbelt profile for this turn (built in policy.py, from the same lists the file tools enforce)."""
    return seatbelt_profile(ctx.paths.root, extra_paths(ctx, "extra_read"), extra_paths(ctx, "extra_write"))


def bash(args, ctx):
    cmd = args.get("command")
    if not isinstance(cmd, str) or not cmd.strip():
        raise ToolError("'command' is required")
    timeout = min(max(int(args.get("timeout") or 60), 1), 300)
    root = ctx.paths.root
    # Clean environment: no API keys, no tokens. (The daemon's own env is never passed through.)
    if sys.platform == "darwin":
        if not os.path.exists("/usr/bin/sandbox-exec"):
            raise ToolError("bash is unavailable: the OS sandbox isn't present (refusing to run unsandboxed)")
        env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin", "HOME": "/private/tmp",
               "LANG": "en_US.UTF-8", "TMPDIR": "/private/tmp"}
        argv = ["/usr/bin/sandbox-exec", "-p", sandbox_profile(ctx), "/bin/bash", "-c", cmd]
    elif sys.platform.startswith("linux"):
        bwrap = shutil.which("bwrap")
        if not bwrap:
            raise ToolError("bash is unavailable: bubblewrap (bwrap) isn't installed, and Argus refuses to run "
                            "commands unsandboxed. Install it (apt install bubblewrap) to enable bash.")
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8", "TMPDIR": "/tmp"}
        argv = [bwrap, *bwrap_args(root, extra_paths(ctx, "extra_read"), extra_paths(ctx, "extra_write"))[1:],
                "/bin/bash", "-c", cmd]
    else:
        raise ToolError("bash is unavailable on this platform (no OS sandbox); use WSL2 on Windows")
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd=root, env=env,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise ToolError(f"command timed out after {timeout}s")
    except OSError as exc:
        raise ToolError(f"couldn't start the sandbox: {exc}")
    if sys.platform != "darwin" and p.returncode != 0 and "bwrap:" in (p.stderr or ""):
        raise ToolError("the Linux sandbox couldn't start (" + p.stderr.strip().splitlines()[-1][:200] +
                        "). Unprivileged user namespaces may be disabled; refusing to run unsandboxed.")
    out = p.stdout + (("\n[stderr]\n" + p.stderr) if p.stderr.strip() else "")
    return clip(out.strip() or "(no output)") + (f"\n[exit code {p.returncode}]" if p.returncode else "")


TOOLS = {
    "bash": (bash, "Run a shell command in an OS sandbox: no network, writes only inside the project (not bin/, "
             "config/ or state files), no secrets. Use web_fetch for anything on the internet.",
             schema({"command": S, "timeout": {"type": "integer"}}, ["command"])),
}
