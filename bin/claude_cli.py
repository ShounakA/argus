"""
Claude Code in print mode (`claude -p`): the older way to run a turn, used when config.json has no "harness": "custom".

The daemon calls run() with the same arguments it gives the custom harness and gets the same Reply back. Everything
specific to the CLI lives here: the flags (built by policy.claude_cli_args, next to the lists they enforce), session
resumption through Claude's own session ids (kept in the daemon's state), auto-compaction settings, and handing the
Bitwarden secrets to the child's environment (minus the bootstrap token).
"""
import json
import os
import subprocess

import bws_secrets
import policy
from reply import Reply
from tool_api import ROOT

_secrets = None


def _provider(log):
    global _secrets
    if _secrets is None:
        _secrets = bws_secrets.SecretProvider(log=log)
    return _secrets


def run(prompt, session_key, state, config, log=print):
    """One turn through `claude -p`, resuming this conversation's session if there is one. Returns a Reply."""
    sessions = state.setdefault("sessions", {})
    session_id = sessions.get(session_key)

    cmd = [
        "claude", "-p", prompt,
        "--output-format", "json",
        "--max-turns", str(config.get("max_turns", 10)),
    ]
    gw_args = policy.claude_cli_args(config, ROOT)
    cmd += gw_args if gw_args else [
        "--allowedTools", config.get("allowed_tools", "Read,Write,Bash,WebSearch,WebFetch")]
    if config.get("model"):
        cmd += ["--model", config["model"]]
    if session_id:
        cmd += ["--resume", session_id]

    # Auto-compaction: Claude Code summarizes the resumed session when context
    # nears the limit. threshold_pct makes it kick in earlier than the default.
    env = os.environ.copy()
    ac = config.get("auto_compact", {})
    if ac.get("enabled", True):
        env.pop("DISABLE_AUTO_COMPACT", None)
        env.pop("DISABLE_COMPACT", None)
        if ac.get("threshold_pct"):
            env["CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"] = str(ac["threshold_pct"])
    else:
        env["DISABLE_AUTO_COMPACT"] = "1"

    # Bitwarden Secrets Manager: inject the project's secrets into Claude's env.
    # The bootstrap token itself is stripped so Claude's Bash tool can never read it.
    bw_cfg = config.get("bitwarden", {})
    secrets = _provider(log).get(bw_cfg)
    if secrets:
        if bw_cfg.get("override_existing", True):
            env.update(secrets)
        else:
            for k, v in secrets.items():
                env.setdefault(k, v)
    bws_secrets.strip_bootstrap_token(env)

    try:
        result = subprocess.run(
            cmd, cwd=ROOT, capture_output=True, text=True, timeout=600, env=env,
            stdin=subprocess.DEVNULL,  # `claude -p` appends piped stdin to the prompt
        )
    except subprocess.TimeoutExpired:
        return Reply.failure("(timed out working on that — try again or simplify the ask)")

    if result.returncode != 0:
        log(f"claude error rc={result.returncode} stderr={result.stderr[:2000]}")
        return Reply.failure("(hit an error running that — check logs)")

    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        log(f"claude non-json output: {result.stdout[:2000]}")
        return Reply.failure(result.stdout.strip() or "(no output)")

    new_session_id = data.get("session_id")
    if new_session_id:
        sessions[session_key] = new_session_id

    return Reply.of(data.get("result") or "(no reply text)")
