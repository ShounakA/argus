"""Loading config/config.json in one place, and spotting keys nobody reads.

Before this, eight modules each built the config path and read the file their own way. `load` is now the only reader.
`unknown_keys` compares a config against KNOWN so a typo such as `a2a.peer_tool` is logged instead of silently ignored.
"""
import argus_common
from tool_api import PATHS

# Keys we read. A value of None means "any keys below here are fine" (free-form data).
KNOWN = {
    "poll_interval_sec": None, "max_turns": None, "model": None, "harness": None, "allowed_tools": None,
    "wa_bridge_url": None,
    "openrouter": {"models": None, "cache": None, "cache_ttl": None, "triage": None, "triage_min_confidence": None, "triage_min_confidence_ack": None, "fast_tools": None,
                   "context_tokens": None, "compact_at": None, "keep_messages": None, "max_tokens": None,
                   "base_url": None, "decisions_url": None},
    "context": {"context_tokens": None, "compact_at": None, "keep_messages": None, "pinned_fraction": None,
                "summary_tokens": None, "item_thread_tokens": None, "pinned_log_lines": None},
    "auto_compact": {"enabled": None, "threshold_pct": None},
    "bitwarden": {"enabled": None, "project_id": None, "server_url": None, "cache_ttl_seconds": None,
                  "override_existing": None, "only": None},
    "owner": {"imessage_handles": None, "whatsapp_jids": None},
    "channels": {"imessage": None, "whatsapp": None},
    "gateway": {"enabled": None, "bash": None, "builtin_tools": None, "deny": None, "sandbox": None},
    "vault_gate": {"enabled": None, "dir": None, "bws_bin": None, "env_file": None, "project_id": None},
    "browser": {"enabled": None, "name": None, "cdp_port": None, "server_port": None, "headless": None,
                "allow_local": None, "allowed_domains": None},
    "a2a": {"enabled": None, "port": None, "public_url": None, "peers": None, "notify_owner": None,
            "rate_per_min": None, "max_pending": None, "max_hops": None, "blocking_wait_sec": None,
            "peer_tools": None, "trusted_tools": None, "untrusted_tools": None},
    "mcp": {"servers": None, "startup_wait_sec": None, "call_timeout_sec": None, "connect_timeout_sec": None,
            "max_tools": None},  # each server is checked by bin/mcp_client.py (validate)
}


CONTEXT_DEFAULTS = {
    "context_tokens": 200000,   # the budget everything below is a share of
    "compact_at": 0.7,          # compact once the prompt passes this share of the budget
    "keep_messages": 12,        # recent messages kept verbatim when compacting (the floor)
    "pinned_fraction": 0.25,    # share of the budget for open work items shown in full
    "summary_tokens": 3000,     # the rolling summary of older conversation
    "item_thread_tokens": 2000, # one work item's digest of its older log and conversation
    "pinned_log_lines": 4,      # newest log lines shown with each pinned item
}


def context(config):
    """The context limits: the defaults, then the older openrouter.* spellings, then the `context` section."""
    out = dict(CONTEXT_DEFAULTS)
    legacy = (config or {}).get("openrouter") or {}
    out.update({k: legacy[k] for k in ("context_tokens", "compact_at", "keep_messages") if k in legacy})
    out.update({k: v for k, v in ((config or {}).get("context") or {}).items() if k in CONTEXT_DEFAULTS})
    return out


def peer_trust(config, peer):
    """'trusted' only if config says so for this peer (a2a.peers.<name>.trust); anything else, including an unknown
    peer, is untrusted. Nothing a message says can change this."""
    p = (((config or {}).get("a2a") or {}).get("peers") or {}).get(peer) or {}
    return "trusted" if p.get("trust") == "trusted" else "untrusted"


def trusted_peers(config):
    return frozenset(n for n in (((config or {}).get("a2a") or {}).get("peers") or {}) if peer_trust(config, n) == "trusted")


def config_path(paths=None):
    return (paths or PATHS).config


def load(paths=None):
    """The parsed config.json, or {} if there is none. A file that isn't valid JSON raises ValueError."""
    return argus_common.load_json(config_path(paths), {})


def load_file(path):
    """Like `load` for an explicit file (the browser driver is pointed at one with ARGUS_CONFIG)."""
    return argus_common.load_json(path, {})


def unknown_keys(config, known=KNOWN, prefix=""):
    """Dotted names of keys in `config` that Argus never reads: ['a2a.peer_tool']."""
    out = []
    for key, value in (config or {}).items():
        name = prefix + key
        if key not in known:
            out.append(name)
        elif isinstance(known[key], dict) and isinstance(value, dict):
            out += unknown_keys(value, known[key], name + ".")
    return out
