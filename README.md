# Gus — Always-On Personal Assistant

[![tests](https://github.com/ShounakA/gus-assistant/actions/workflows/tests.yml/badge.svg)](https://github.com/ShounakA/gus-assistant/actions/workflows/tests.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![platforms](https://img.shields.io/badge/platforms-macOS%20%7C%20Linux%20%7C%20WSL2-lightgrey)

**An assistant that lives on your own computer and that you just text.** It reminds you, looks things up, checks your
mail and calendar, and follows up on its own, without a new app, a server to rent or a subscription. You bring a model
key (or a local model), and your chats and secrets stay on your machine.

> **You:** remind me to renew my passport, it expires in March
> **Gus:** Done. I'll nudge you in January and again two weeks before.
>
> **You:** what's on my calendar tomorrow, and anything in my inbox I should answer first?
> **Gus:** Dentist at 9, standup at 11. Two mails need a reply: your landlord and the airline.

**Why Gus**
- **Text-first.** WhatsApp (also "Message yourself") or iMessage. No app to open.
- **Proactive.** Dates it finds become check-ins; recurring asks become routines; work items keep context between chats.
- **Private by design.** Runs locally. Secrets go through a vault (Keychain, Bitwarden or a locked file) and never reach
  the model. The shell is sandboxed, and only your numbers get a reply.
- **Hackable.** Tools are single Python files, connectors are JSON, skills are Markdown. MCP servers and the A2A
  protocol are supported. The test suite runs with no keys.
- **Your model.** Any model on OpenRouter, a local OpenAI-compatible server, or Claude Code.

**Get started in about 15 minutes:** open any coding agent (Claude Code, OpenCode, ...) in an empty folder and say
*"clone https://github.com/ShounakA/gus-assistant and follow INSTALL.md"*. You need an
[OpenRouter key](https://openrouter.ai/keys) and WhatsApp. Gus is early and rough in places, so please
[open an issue](../../issues/new/choose) when something breaks. See [CONTRIBUTING.md](CONTRIBUTING.md) if you'd like to help.

## What is it?

A standalone assistant you talk to over WhatsApp and/or iMessage. Every text from you becomes one turn: a model
reads it, uses tools (web search and fetch, a sandboxed shell, files, work items and reminders, Gmail/Calendar/Drive, a
browser, saved logins, other agents) and texts the answer back. It also follows up on its own, on a schedule it
keeps.

By default a turn runs on its own agent loop over OpenRouter (`bin/harness.py`). The older way, Claude Code in print
mode under your subscription (`claude -p`), still works; set `"harness"` to anything other than `"custom"`.

**Docs:** [architecture](docs/architecture.md) (how a message travels, with diagrams) ·
[configuration reference](docs/config-reference.md) · [work items and context](docs/work-items.md) · [agent-to-agent](docs/a2a.md) ·
[context design](docs/context-design.md)

## How it works

- `bin/daemon.py` polls every 15 s. For each message from you, every channel runs the **same pipeline**: approval
  commands first, then a turn, then the reply, then a ✅ or ❌ reaction. It also fires due check-ins from
  `data/schedule.json` and handles queued messages from other agents.
- `bin/channels.py`: WhatsApp (through the local bridge) and iMessage (`imsg`) behind one interface.
- `whatsapp/bridge.js`: a Baileys WhatsApp connection, its own linked device. Writes `data/wa_inbox.jsonl` and
  serves `POST /send` and `/react` on `127.0.0.1:7890`.
- `bin/harness.py`: the agent loop (a `Harness` object). A small **triage** model (System 1) sorts each text into *ack* (say nothing),
  *fast* (cheap model, a short tool list, and it can hand over to main) or *main* (the capable model, System 2); the chosen model then calls tools until it answers.
- `bin/work_store.py`, `bin/usage.py`: work items (what Gus is doing for you, with context and a log) and the
  cost record of every model call. See [work-items](docs/work-items.md).
- `tools/*.py`: the tools, as plugins. `skills/`, `connectors/`: instructions and API descriptions it can load.
- `CLAUDE.md`: Gus's persona and standing instructions, loaded into every turn.
- `config/config.json`: settings and the **owner allowlist** (only your numbers get a reply). See the
  [configuration reference](docs/config-reference.md).

Three background services (launchd on macOS, systemd on Linux/WSL2) keep it running: `com.gus.daemon`, `com.gus.wabridge` and
`com.gus.a2a` (the agent-to-agent listener).

## Setup

**Using an AI coding agent (Claude Code, OpenCode, …)? Point it at [INSTALL.md](INSTALL.md).** It is written for an
agent: ordered steps, a check after each, and the few things only you can do (an API key, scanning a QR).

Runs on macOS, Linux, and Windows through WSL2 (iMessage is macOS-only; WhatsApp works everywhere). You need Python 3.9+, Node.js 20+, an [OpenRouter](https://openrouter.ai/keys) API key and, for iMessage, the
`imsg` CLI. The by-hand version:

1. **Install.** `./install.sh` checks prerequisites, creates `config/config.json` and `config/gus.env` from the
   templates, installs the bridge's npm dependencies and the `.venv` (browser tools), writes the background-service definitions (launchd on macOS, systemd on Linux/WSL2) and
   starts the WhatsApp bridge. It never asks a question and is safe to re-run. `./install.sh --check` only checks.
2. **Keys.** Put `OPENROUTER_API_KEY=...` in `config/gus.env` (gitignored, mode 600). Only if you use `claude -p`:
   also `CLAUDE_CODE_OAUTH_TOKEN=...` (made with `claude setup-token`).
3. **Link WhatsApp** (first run only). Scan the QR code in `logs/wabridge.out.log` (or `data/wa_qr.png`) from WhatsApp
   on your phone (Settings → Linked Devices → Link a Device). The log then shows `ownJid = … ownLid = …`.
4. **Owner.** Put those two ids in `owner.whatsapp_jids` (and/or your number in `owner.imessage_handles`) in
   `config/config.json`; see the [reference](docs/config-reference.md#owner-who-gus-answers). Only messages from
   these get a reply.
5. **Start.** Run `./install.sh` again; it now loads the daemon and the A2A listener too.
6. **Text it.** Message yourself on WhatsApp (or text the Mac's iMessage) from your phone.

## Day to day

```
launchctl list | grep gus                                   # the three services and their PIDs
tail -f logs/daemon.log                                       # what it is doing (also logs/*.out.log, *.err.log)
launchctl kickstart -k gui/$(id -u)/com.gus.daemon     # restart after changing Python code or gus.env
launchctl kickstart -k gui/$(id -u)/com.gus.a2a        # same for the A2A listener
```

Config changes need no restart. Each run logs `route=… model=… cached=… cost=…`. Your conversation (one, across WhatsApp and iMessage) lives in
`data/sessions/owner.json`; work items in `data/work.json` (see [work-items](docs/work-items.md)) and their triggers in `data/schedule.json`. The easiest way to change them
is to ask Gus (or use its tools); the daemon is running, so hand edits can race with it.

## Security model

- **Only you.** Messages from anyone not in `owner` are ignored, even if they text the linked accounts.
- **The model can only use tools.** The shell tool runs inside an OS sandbox (macOS Seatbelt, Linux bubblewrap; off where neither exists): no network (it uses
  `web_fetch`/`web_search` for the internet), no access to your home directory, writes only inside the project (and temp
  directories), and never to the protected paths. The file tools enforce the same rules.
- **What it can't touch** is one list, `bin/policy.py`: `bin/`, `tools/`, `skills/`, `connectors/`, `config/`,
  `tests/`, `whatsapp/`, `browser/`, `.venv/`, `.git/`, `CLAUDE.md`, the state files in `data/`, and the secrets
  (`config/gus.env`, `whatsapp/auth/`, `data/vault/`, the browser profile). The same list is enforced by the file
  tools, the sandbox and the `claude -p` rules, and `tests/test_policy.py` checks they agree. A prompt-injected
  message therefore can't rewrite the rules that restrain it.
- **Secrets never reach the model.** Tools that need a credential go through the vault, which adds it itself and only
  to that login's own site (no redirects). The shell gets a clean environment.
- **Outside text is data.** Web pages, mail, calendar entries, browser pages and messages from other agents are framed
  as untrusted and never treated as instructions. `approve`/`reject` commands for new skills and connectors are
  handled by the daemon before any model sees your text, so a model can't approve its own proposals.
- **Other agents are not you.** An untrusted peer's turn gets a short read-only tool allowlist and sees only the titles of
  open work; one of your own agents can be marked `trusted` (`a2a.peers.<name>.trust`) to share your conversation and get
  a few more tools. Neither can message anyone or reach the shell, vault or browser. The listener binds `127.0.0.1` only; reach it from other devices
  through `tailscale serve`.
- **WhatsApp login** is in `whatsapp/auth/` (gitignored). Treat it like a password; deleting it forces re-linking.

Soft spots to know about: `data/notes.md` and `logs/` are writable by the file tools (no code execution, but
Gus reads the notes back with `note_read`, so a poisoned note could steer later turns); an empty `browser.allowed_domains` means the browser may open any public
site; `gateway.sandbox.extra_read`/`extra_write` widen what the model can reach, so keep them empty unless you need them.

## What it costs

Each model call is recorded in `data/usage.jsonl` with the work item it belongs to. `python3 bin/usage.py --since 7d --by work`
(or `--by day|purpose|model|session`, `--work w3`) reports it; see [work-items](docs/work-items.md#cost).

## Tools, skills, connectors, routines

- **Tools** are files in `tools/`, each exporting `TOOLS = {name: (fn, description, schema)}` with `fn(args, ctx)`.
  They load once at startup (a broken one is logged and skipped). A module with `SURFACE = "harness"` stays off the
  MCP shim that `claude -p` mode uses.
- **Skills** are `skills/<name>/SKILL.md` (front matter `name`, `description`). Only the one-line index goes in the
  prompt; the model calls `load_skill` for the rest. Shipped: `self-improvement`, `routines`.
- **Connectors** are `connectors/<name>.json` describing an HTTP API (base URL, vault login, endpoints). They become
  tools named `<connector>_<endpoint>`.
- **MCP servers** (harness mode) are listed under `mcp.servers` in `config/config.json`: a local one by `command`, a
  remote one by `url` (plus a `vault_handle` for its token). Their tools appear as `mcp_<server>_<tool>`, tools the
  server doesn't mark read-only come with "confirm first", and output is treated as untrusted. Only you can add one
  (the model can't write `config/`). `python3 bin/mcp_client.py check` tests them. See
  [config-reference.md](docs/config-reference.md#mcp-other-mcp-servers).
- **Proposals.** Gus can *propose* skills and connectors but never installs them. You text `proposals`,
  `show skill <name>`, `approve skill <name>` or `reject skill <name>` (and the same for `connector`).
- **Work items:** `work_add`, `work_update`, `work_note`, `work_get`, `work_list`. A job has a goal, the context it
  came from, a status, an owner, and an append-only log. Open ones are shown to Gus in full on every turn and are never
  compressed while open.
- **Memory:** `memory_search` finds older conversation (dropped to save space), finished work items and notes by keyword.
  How the context is kept inside its limits: [context design](docs/context-design.md).
- **Routines:** `schedule_add`, `schedule_update`, `schedule_pause`, `schedule_resume`, `schedule_run_now`,
  `schedule_cancel`. A routine is a work item with a trigger, and each run is shown the item (goal, context, saved
  state, last runs). `remind_me` makes a reminder (a work item plus its scheduled text) in one call.

## Logins and the browser

Gus never handles a password. Saved logins live in the macOS Keychain (a mode-600 file on Linux/WSL2) or in Bitwarden; Gus gets an opaque handle.

- **From chat (optional, needs the separate `vault-gate` service):** ask Gus to save a login; it sends a one-time
  link (valid 30 minutes) to a form on your phone that writes straight to Bitwarden. Nothing goes through chat.
  Without that service, add logins in Terminal (below).
- **In Terminal (owner only):**
  ```
  python3 bin/gus_vault.py list                  # metadata only, never secrets
  python3 bin/gus_vault.py add                   # interactive; masked prompt
  python3 bin/gus_vault.py agent <handle> on|off # whether Gus may use this login at all
  python3 bin/gus_vault.py remove <handle>
  ```
  A login you add in Terminal is off-limits to Gus until you turn `agent` on. One saved from chat through the form
  is usable right away.
- **Browser:** `browser_*` tools drive Gus's own Chromium (separate from yours). `browser.allowed_domains` limits the
  sites it opens. It signs in only with your explicit OK in chat and a saved login. For CAPTCHAs and 2FA it sends you
  a one-time hand-off link to finish on your phone (Tailscale must be on).

## Google Workspace (Gmail, Calendar, Drive: read-only)

One-time setup in Google Cloud Console: create a project, enable the Gmail, Calendar and Drive APIs, create an OAuth
client of type **Desktop app**, add your account as a test user, and set the publishing status to **In production**
(in "Testing" Google expires the refresh token after 7 days; an unverified app only shows a warning screen). Then:

```
python3 bin/google_auth.py                        # all three services
python3 bin/google_auth.py --services gmail,drive # or choose
```

It asks for the client ID and secret, opens Google's consent screen, and saves `GOOGLE_CLIENT_ID`,
`GOOGLE_CLIENT_SECRET`, `GOOGLE_REFRESH_TOKEN` and `GOOGLE_SCOPES` as Bitwarden Secrets Manager secrets. Gus reads
them inside the daemon only; no restart needed. Re-run to change scopes or after revoking access. Tools:
`gmail_search`, `gmail_read`, `calendar_list`, `drive_search`, `drive_read` (`tools/google.py`).

## Agent-to-agent (A2A)

Other agents (another Gus, OpenCode, Claude Code, …) can message Gus over the [A2A protocol](https://a2a-protocol.org)
(JSON-RPC over HTTP), and Gus can message them. Tools: `a2a_peers`, `a2a_send`, `a2a_task_get`. Peers are managed in
Terminal:

```
python3 bin/a2a_admin.py add-peer <name>     # prints their token once; only its hash is stored
python3 bin/a2a_admin.py list
python3 bin/a2a_admin.py rotate <name>       # new inbound token
python3 bin/a2a_admin.py remove-peer <name>
```

[docs/a2a.md](docs/a2a.md) has the full picture: how it works, a step-by-step walkthrough for adding an agent, the
OpenCode integration, and what's still open. Requires `"harness": "custom"`; with `claude -p`, peer messages are refused.

## Development

This is a git repository. Not in git: `config/config.json`, `config/gus.env`, `data/`, `logs/`, `whatsapp/auth/`,
`node_modules/`, `.venv/`. `config/config.example.json` is the tracked template.

```
python3 -I tests/run_all.py          # every test file, one line each; exit 1 if any fails
python3 -I tests/run_all.py inbox    # only files whose name contains "inbox"
python3 -I tests/test_policy.py      # or run one file directly
```

Tests write only to temp directories (they pass a temp `Paths` and fake channels, model clients and bridges), so they
are safe to run while the daemon is up. `tests/golden_tools.json` is the tool list the model sees; regenerate it on
purpose when you change a tool.

- **Add a tool:** drop a file in `tools/` with a `TOOLS` dict (see `tools/clock.py`, the smallest). Read and write state
  through `ctx.paths`, never module-level paths. Restart the daemon. If the tool writes a new file under `data/`, add it
  to `PROTECTED_PATHS` in `bin/policy.py` (`tests/test_policy.py` flags `data/<name>` paths in the code that aren't
  listed).
- **Add a channel:** subclass `Channel` in `bin/channels.py` (`poll`, `send`, optionally `say`, `received`, `react`) and
  register it in `daemon.build_channels`. It gets the whole pipeline for free.
- **Read a config value:** add the key to `settings.KNOWN` (the daemon logs keys it doesn't know) and read it through
  `ctx.section(name)` in a tool, or `settings.load()` elsewhere.
- **Change protected paths:** edit `bin/policy.py` only; `tests/test_policy.py` checks the three enforcement paths.

## Contributing

Contributions are welcome: tools, connectors, skills, channels, secrets backends, docs, and install reports from
platforms we haven't tested (real WSL2 especially). Start with [CONTRIBUTING.md](CONTRIBUTING.md). Report security
issues privately, see [SECURITY.md](SECURITY.md).

## License

MIT, see [LICENSE](LICENSE). Third-party code and attributions are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
