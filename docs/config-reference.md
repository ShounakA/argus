# Configuration reference

`config/config.json` is your real configuration. It is **not** in git (it holds your phone numbers and peer token
hashes); `config/config.example.json` is the tracked template with the same shape and placeholder values.

```
cp config/config.example.json config/config.json     # then fill in owner.* (see "owner" below)
```

The daemon re-reads `config.json` every cycle, so config changes need no restart. Python code changes and
`config/argus.env` changes do:

```
launchctl kickstart -k gui/$(id -u)/com.argus.daemon     # the daemon
launchctl kickstart -k gui/$(id -u)/com.argus.a2a        # the A2A listener
```

Secrets are not in `config.json`. They live in `config/argus.env` (gitignored, never readable by the model):

| Variable | Needed for |
|---|---|
| `OPENROUTER_API_KEY` | the custom harness (the default) |
| `CLAUDE_CODE_OAUTH_TOKEN` | `claude -p` mode only |
| `BWS_ACCESS_TOKEN` | Bitwarden Secrets Manager (the vault, Google, `bitwarden.*`); usually read from `vault_gate.env_file` |

"Mode" below means which way a turn runs: **harness** is `"harness": "custom"` (OpenRouter, the default); **claude -p**
is anything else.

## Top level

| Key | Default | Mode | Meaning |
|---|---|---|---|
| `poll_interval_sec` | `15` | both | Seconds between daemon cycles (channels, A2A, schedule). |
| `harness` | `"custom"` | both | `"custom"` runs `bin/harness.py`; any other value runs `claude -p` (`bin/claude_cli.py`). A2A peer messages need `"custom"`. |
| `max_turns` | `10` | both | Most model calls in one turn (`--max-turns` for `claude -p`). |
| `model` | `"sonnet"` | claude -p | Model alias passed to `claude`. |
| `allowed_tools` | `Read,Write,Edit,Bash,WebSearch,WebFetch` | claude -p | Used only when `gateway.enabled` is false. |
| `wa_bridge_url` | `http://127.0.0.1:7890` | both | Where the WhatsApp bridge listens. |

## `owner`: who Argus answers

Only messages from these identifiers get a reply. Everyone else is ignored, even if they text the linked accounts.

| Key | Meaning |
|---|---|
| `owner.imessage_handles` | Your number(s) or Apple ID(s), as in `imsg chats --json` (field `identifier`), e.g. `["+14155551212"]`. |
| `owner.whatsapp_jids` | Your WhatsApp id(s), e.g. `"14155551212@s.whatsapp.net"` or a `...@lid`. They appear in `data/wa_inbox.jsonl` after you text the linked number. The first one is where Argus's own notes and scheduled texts go. |

## `channels`

`channels.imessage` and `channels.whatsapp` (both default `true`) switch a channel on or off. An off channel isn't
polled, isn't chosen for notes to you, and new routines can't be set to use it.

## `openrouter` (harness mode)

| Key | Default | Meaning |
|---|---|---|
| `models.main` | `anthropic/claude-haiku-5.5` | The capable model: multi-step work, anything unclear. |
| `models.fast` | `typesafe/jev-router` | Cheap model for simple turns, summaries, `web_search`. |
| `models.decide` | `cloudflare/clef-flash` | Triage model (Decisions API): ack / fast / main. |
| `triage` | `true` (the example config sets `false`) | Triage each text from you; `false` sends everything to the main model. Scheduled and peer turns are never triaged. |
| `fast_tools` | `current_time, note_read, note_append, remind_me, work_list, schedule_list` | The only tools a *fast* turn gets (plus `escalate`). Add `web_search` here if you want quick facts answered on the fast model; otherwise those turns hand over to main. |
| `triage_min_confidence` | `0.8` | Below this, a `fast` verdict is treated as `main`. |
| `triage_min_confidence_ack` | `0.8` | Same for `ack`, which sends no reply, so it is kept strict. |
| `max_tokens` | `8192` | Output limit per model call. |
| `cache`, `cache_ttl` | `true`, `"5m"` | Prompt caching for Anthropic models; `"1h"` costs more to write but survives idle gaps. |
| `base_url`, `decisions_url` | OpenRouter's | Override only to point at a different OpenRouter-compatible endpoint (the tests do). |

## `context`: how much Argus keeps in view

One conversation serves every channel; see [context-design.md](context-design.md). These are its limits. The first
three used to live under `openrouter` and are still read from there if not set here.

| Key | Default | Meaning |
|---|---|---|
| `context_tokens` | `200000` | The budget the other limits are shares of. |
| `compact_at` | `0.7` | Compact old messages once the prompt passes this share of the budget. |
| `keep_messages` | `12` | Recent messages kept verbatim when compacting (the floor). |
| `pinned_fraction` | `0.25` | Share of the budget for open work items shown in full. Items past it are shown as a line each; `work_get` fetches them. |
| `pinned_log_lines` | `4` | Newest log lines shown with each pinned item. |
| `summary_tokens` | `3000` | Limit for the rolling summary of older conversation. |
| `item_thread_tokens` | `2000` | Limit for one open work item's digest of its older conversation. |

## `gateway`: sandbox and tool limits

| Key | Mode | Meaning |
|---|---|---|
| `gateway.enabled` | claude -p | Use the restricted toolset and sandbox rules built in `bin/policy.py`. If false, `allowed_tools` applies instead. |
| `gateway.bash` | claude -p | Give `claude -p` a Bash tool, inside the OS sandbox only. |
| `gateway.builtin_tools` | claude -p | Which of Claude Code's own tools are allowed. |
| `gateway.deny` | claude -p | Extra Claude Code permission rules to deny, e.g. `"Bash(rm:*)"`. |
| `gateway.sandbox.allowed_domains` | claude -p | The only hosts the `claude -p` sandbox may reach. |
| `gateway.sandbox.extra_read`, `extra_write` | **both** | Extra directories the model may read or write outside the project. Applies to the file tools and the `bash` sandbox in harness mode. Empty by default; add sparingly. |

In harness mode the `bash` tool has **no network at all**; the model uses `web_fetch` and `web_search`.

## `bitwarden` (claude -p mode)

Hands the secrets of one Bitwarden Secrets Manager project to the `claude` subprocess's environment.
`enabled`, `project_id`, `server_url`, `cache_ttl_seconds` (default 300), `override_existing`, and `only` (an
allowlist of secret names). The bootstrap `BWS_ACCESS_TOKEN` is never passed through. Check it with
`python3 bin/bws_secrets.py status`.

## `vault_gate`: saving logins from your phone

**Optional and off by default** (`enabled: false` in the example config). Settings for the client of a separate `vault-gate` service you run yourself, which creates the one-time form where you enter a
password or token (it goes straight to Bitwarden, never through chat). `enabled`, `dir` (where vault-gate is checked
out), `bws_bin` (the `bws` binary, default `bws` on PATH), `env_file` (where `BWS_ACCESS_TOKEN` is read from; default `config/argus.env`) and `project_id`.

## `browser`

Argus's own Chromium. `enabled`; `name` (profile name, default `argus`); `cdp_port` (9322); `server_port` (9381, the
live view for hand-offs); `headless` (default `true`); `allow_local` (default `false`: local and private addresses
are blocked); and **`allowed_domains`**, the only sites it will open (for example `"linkedin.com"`).

> **An empty `allowed_domains` means no site restriction**: the browser will open any public site. The template ships
> it empty. List the sites you want if you'd rather it be allow-list only; local and private addresses stay blocked
> either way (unless `allow_local`).

## `mcp`: other MCP servers

Harness mode only (`claude -p` mode can't use them). Only you can add a server: the model cannot write `config/`.
Check one with `python3 bin/mcp_client.py check [server]`; ask Argus `mcp_status` to see why a server is down.

```json
"mcp": {
  "startup_wait_sec": 10,
  "servers": {
    "notes":  {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/Users/me/Notes"]},
    "github": {"url": "https://api.example.com/mcp/", "vault_handle": "b_1234abcd", "auth": "bearer"}
  }
}
```

| Key | Default | Meaning |
|---|---|---|
| `startup_wait_sec` | `10` | How long a turn waits for servers that are still connecting. After that the turn goes ahead without their tools, and a later turn picks them up. |
| `call_timeout_sec` | `60` | One tool call. Through the vault a call can't run past 30s (curl's limit). |
| `connect_timeout_sec` | `30` | Start-up and handshake per server. Raise it for a server whose first run downloads packages. |
| `max_tools` | `40` | Most tools one server may add (the rest are dropped, in name order). Every tool costs prompt space on every turn; use `allow` to choose. |
| `servers.<name>` | | Name: 2-16 lowercase letters/digits. Its tools are named `mcp_<name>_<tool>`. |

Per server, either **stdio** (a local process):

| Key | Meaning |
|---|---|
| `command`, `args` | What to run. `command` is looked up on a PATH that includes `/opt/homebrew/bin` and `/usr/local/bin` (launchd's own is short). |
| `env` | Extra plain environment variables. The child gets only `PATH`, `HOME`, `USER`, `LANG`, `TMPDIR`, `SHELL`, `TERM` from the daemon, **not** its other environment, so your API keys are not handed over. |
| `secret_env` | `{"VAR": "<vault handle>"}`: puts that saved login's secret into the child's environment only. The login must be enabled for Argus. |
| `cwd` | Working directory (default `data/mcp/<name>/`). |

or **HTTP** (a remote streamable-HTTP server):

| Key | Meaning |
|---|---|
| `url` | `https://...` (plain `http` only for localhost). Redirects are never followed. |
| `vault_handle`, `auth` | The saved login to use (`basic`, `bearer` by default, or `header:NAME`). The vault adds the secret and only lets the request go to that login's own site. Leave `vault_handle` out for a public server. |
| `auth: "oauth"`, `oauth` | For a server that signs you in with OAuth (no `vault_handle`). Run `python3 bin/mcp_client.py login <server>` once in Terminal: it opens your browser and catches the redirect on `http://127.0.0.1:<callback_port>/callback`. Tokens go in the Keychain, the rest in `data/mcp/oauth/<server>.json`, and expired ones are refreshed on use. `oauth.scope` (default: the server's hint plus `offline_access` when offered), `oauth.callback_port` (default `7893`; changing it registers a new client), `oauth.client_id_url` (use a published client metadata document instead of dynamic registration). A 403 "client not approved" is shown with the client id so you can approve it. `logout <server>` forgets the sign-in. |

And for both: `enabled` (set `false` to switch one off), `allow` (a list of the server's own tool names; only those are exposed), and per-server overrides of the timeouts above.

How its tools are treated:

- A tool is flagged **"confirm first"** unless the server marks it `readOnlyHint`. Output is labelled untrusted data.
- Servers can't ask Argus for anything: sampling, roots and elicitation are refused. Resources and prompts are not used.
- **Fast turns and A2A peers don't get these tools** (they have their own allowlists). To allow one, add its `mcp_...` name to `openrouter.fast_tools` or `a2a.trusted_tools`.
- A server that fails to connect is retried with a growing delay (30s, 1m, 2m ... 10m), never on every turn. A stdio server that dies is restarted on the next call; the call it died in is not repeated, because it may already have run.
- Not supported: the older HTTP+SSE transport.

## `a2a`: other agents

See [a2a.md](a2a.md) for how it works and how to add an agent.

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Run the listener and process queued messages. |
| `port` | `7891` | The listener's port. It only ever binds `127.0.0.1`. |
| `public_url` | `""` | The https URL other devices reach it on (from `tailscale serve`); shown in the agent card. |
| `peers.<name>.token_sha256` | | SHA-256 of the token that peer must send. Created by `a2a_admin.py add-peer`; the token itself is never stored. |
| `peers.<name>.trust` | `untrusted` | `trusted` for your own agents (shares your conversation, gets more tools); anything else is untrusted. See [a2a.md](a2a.md). |
| `peers.<name>.url`, `.vault_handle` | | Only if Argus should message that peer: its URL, and the vault login holding the token **they** gave you. |
| `notify_owner` | `true` | Text you a short note for every exchange. |
| `rate_per_min` | `10` | Messages per peer per minute before refusing. |
| `max_pending` | `10` | Unfinished tasks per peer before refusing. |
| `max_hops` | `3` | Refuse a message that has already been relayed this many times. |
| `blocking_wait_sec` | `25` | How long a `blocking` request waits for the answer. |
| `untrusted_tools` | `current_time, note_read, work_list, schedule_list, web_search, web_fetch` | The only tools an untrusted peer's turn can use. `peer_tools` is the older name and still works. |
| `trusted_tools` | the list above plus `memory_search, work_get, work_add, work_note` | The only tools a trusted peer's turn can use. |

## Environment overrides

`ARGUS_CONFIG` (a config file path, read by the browser driver) and `ARGUS_VAULT_BACKEND` (`keychain`, `secret-tool` or `file`; default `keychain` on macOS, `file` elsewhere), `ARGUS_VAULT_SERVICE` (the Keychain service name,
default `argus-vault`) are the only environment variables read besides the secrets above.
