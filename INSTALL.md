# Installing Argus (instructions for an AI agent)

You are an AI coding agent helping a human install Argus from a fresh clone. Follow the steps in order. Each step
has a **check**; do not move on until it passes. Steps marked **HUMAN** need the person (an account, a key, a phone
scan, a text from their phone), so stop, tell them exactly what to do, and wait.

**What Argus is.** A personal assistant that runs as background services on the person's own computer and talks to
them by text message over WhatsApp and/or iMessage. One incoming text is one turn: a model (through OpenRouter) reads
it, uses tools (web, files, reminders, optionally Gmail, Calendar, a browser, saved logins), and texts back. Three
services make it up:

| Service | What it is |
|---|---|
| `wabridge` | The **WhatsApp connector** (`whatsapp/bridge.js`, Node). It logs in as a *linked device* on the person's own WhatsApp (like WhatsApp Web), receives their texts and sends replies. No Meta/WhatsApp API key or business account is involved. |
| `daemon` | The brain (`bin/daemon.py`, Python). Reads texts, runs the model and tools, sends the reply. |
| `a2a` | Optional listener (`bin/a2a_server.py`) so other AI agents can message Argus. Safe to leave running; localhost only. |

Everything lives in this folder; nothing is installed system-wide. No personal data ships in the repo: the person's
keys, WhatsApp session, owner id, and chat history are created on their machine and gitignored.

**Supported platforms:** macOS, Linux, and Windows **through WSL2**. Native Windows (cmd/PowerShell) is not
supported. iMessage works on macOS only; WhatsApp works everywhere. The `bash` tool is sandboxed with the OS's own
mechanism (macOS Seatbelt, Linux bubblewrap) and is disabled, never unsandboxed, where that is missing.

Minimum viable install = steps 0 to 6. Secrets (step 7) and the rest are optional; only do them if the person asks.

## Rules while installing

- Run everything from the repository root.
- **Never print, log, echo or commit the contents of `config/argus.env`.** To check a key is set, test that the line
  has a value (`grep -q '^OPENROUTER_API_KEY=.\+' config/argus.env`), don't `cat` the file.
- Never ask the human to paste a key into chat if you can have them edit `config/argus.env` themselves.
- `config/config.json`, `config/argus.env`, `data/`, `logs/` and `whatsapp/auth/` are personal and gitignored.
  Don't `git add -f` them.
- `./install.sh` is non-interactive and safe to re-run. It never overwrites an existing `config.json` or `argus.env`.

## 0. Platform and prerequisites

### Windows: set up WSL2 first (skip on macOS and Linux)

Everything below then runs **inside the Ubuntu shell**, not in PowerShell. In an *administrator* PowerShell:

```
wsl --install -d Ubuntu
```

Reboot if asked and finish creating the Linux user. Then, inside Ubuntu, turn on systemd (Argus runs as systemd
user services):

```
printf '[boot]\nsystemd=true\n' | sudo tee /etc/wsl.conf
```

and from PowerShell run `wsl --shutdown`, then reopen Ubuntu. **Check:** `systemctl --user show-environment` prints
variables instead of an error. Clone the repo inside the Linux filesystem (`~/argus`), not under `/mnt/c`.
WSL2 stops when no Ubuntu window is open unless something keeps it alive; tell the person Argus only answers while
WSL is running (a Windows Task Scheduler entry running `wsl -d Ubuntu sleep infinity` at logon keeps it up).

### Everyone

| Need | Why | Install / check |
|---|---|---|
| macOS, Linux, or WSL2 | see above | `uname -s` prints `Darwin` or `Linux` |
| `git` and `curl` | clone; saved-login requests | `git --version` |
| Python 3.9+ with `venv` | the daemon and browser tools | `python3 --version`; Debian/Ubuntu also `apt install python3-venv` |
| Node.js **20+** and npm | the WhatsApp connector | `node --version`. macOS `brew install node`; Linux/WSL `apt install nodejs npm` if it is 20+, else https://nodejs.org or `nvm` |
| `bubblewrap` (Linux/WSL) | sandbox for the `bash` tool; without it that one tool stays off | `sudo apt install bubblewrap` |
| An OpenRouter account with credit and an API key | the model (every text is a paid model call) | **HUMAN**: https://openrouter.ai/keys, and add credit |
| A phone with WhatsApp (and/or iMessage on a Mac) | the chat channel | **HUMAN** |
| `imsg` CLI (macOS, iMessage only) | iMessage channel | `command -v imsg`; skip for WhatsApp-only |
| Tailscale (optional) | phone hand-off links for the browser, remote A2A | step 7d |
| Bitwarden Secrets Manager (optional) | Google access, secrets in Bitwarden | step 7b |

Get the code, then run the preflight (it changes nothing):

```
git clone <repo-url> argus && cd argus
./install.sh --check
```

If it prints `MISSING: ...`, install that and run it again. `WARN:` lines are optional components.

## 1. Run the installer

```
./install.sh
```

It will: create `config/config.json` from the example, create an empty `config/argus.env` (mode 600), run
`npm install` for the WhatsApp connector, create `.venv` with `aiohttp` for the browser tools, write the service
definitions (launchd plists on macOS, systemd user units on Linux/WSL), and start the WhatsApp connector.

**Exit code:** `0` everything started; `2` installed, but the daemon is not started because config still needs
filling in (expected on a first run) or there is no systemd; `1` a prerequisite is missing.

**Service commands** (used throughout):

| | macOS | Linux / WSL2 |
|---|---|---|
| status | `launchctl list \| grep argus` | `systemctl --user status 'com.argus.*'` |
| restart daemon | `launchctl kickstart -k gui/$(id -u)/com.argus.daemon` | `systemctl --user restart com.argus.daemon` |
| restart WhatsApp | `launchctl kickstart -k gui/$(id -u)/com.argus.wabridge` | `systemctl --user restart com.argus.wabridge` |

**Check:** the status command shows `com.argus.wabridge` running (macOS: a PID in the first column).

**No systemd** (a Linux box or WSL without it): the installer prints three commands instead and exits 2. Run them
in three terminals or `tmux` panes (`node whatsapp/bridge.js` from `whatsapp/`, `python3 bin/daemon.py`,
`python3 bin/a2a_server.py`), or enable systemd and re-run the installer.

## 2. Add the model key (HUMAN)

Ask the person to open `config/argus.env` in an editor and set one line, with no quotes:

```
OPENROUTER_API_KEY=sk-or-...
```

**Check (without showing the key):** `grep -q '^OPENROUTER_API_KEY=.\+' config/argus.env && echo set`

Optional: to run on a Claude subscription through `claude -p` instead of OpenRouter, set `"harness": "claude"` in
`config/config.json` and add `CLAUDE_CODE_OAUTH_TOKEN=` to `argus.env` (made with `claude setup-token`). Skip this
unless the person asks. Cost per text is logged in `logs/daemon.log`; `python3 bin/usage.py` summarizes spend.

## 3. Link the WhatsApp connector (HUMAN)

Skip to step 4 if they only want iMessage. The connector (`wabridge`) was started by step 1 and is waiting for a
login. It uses the unofficial WhatsApp Web protocol, so tell the person plainly that this is a linked device on their
own account, that WhatsApp could in principle object to unofficial clients, and that a spare or secondary number is
a reasonable choice. Their messages stay on their machine and go to OpenRouter only as model input.

1. Tell the person: "On your phone open WhatsApp, Settings, Linked Devices, Link a Device, then scan the QR code."
2. The QR is drawn in the connector log, `logs/wabridge.out.log`, and saved as an image at `data/wa_qr.png`.
   Show them: macOS `open data/wa_qr.png`; Linux `xdg-open data/wa_qr.png`; **WSL2** `explorer.exe "$(wslpath -w data/wa_qr.png)"`.
   If no GUI is available, `tail -n 60 logs/wabridge.out.log` shows the QR as text blocks to scan from the terminal.
3. Wait for the link to complete. The session is saved in `whatsapp/auth/` (a secret; never commit or share it).

**Check:** `grep "WhatsApp connection open" logs/wabridge.out.log` prints a line like
`ownJid = 14155551212@s.whatsapp.net ownLid = 123456789@lid`. Keep that line; you need it next. The connector's local
control port is `127.0.0.1:7890` (`curl -s http://127.0.0.1:7890/health`).

If the QR expired, restart the WhatsApp service (service commands above) for a new one. If linking keeps failing,
delete `whatsapp/auth/` and restart it to link from scratch.

## 4. Set the owner (who Argus will answer)

Only messages from the owner get a reply; everything else is ignored. This is the main safety control, so don't skip it.

Edit `config/config.json`. Replace the placeholder values under `owner`:

- `owner.whatsapp_jids`: **both** values from the `ownJid` / `ownLid` log line in step 3, e.g.
  `["14155551212@s.whatsapp.net", "123456789@lid"]`. The first is where Argus sends its own notes and reminders.
- `owner.imessage_handles` (iMessage, macOS only): the person's number or Apple ID, as in `imsg chats --json`
  (field `identifier`), e.g. `["+14155551212"]`.

If they use only one channel, set the other under `channels` to `false` (for example `"imessage": false`, which is
required on Linux/WSL).

**Check:** `python3 -c "import json;print(json.load(open('config/config.json'))['owner'])"` shows their real
values and not `5555550100`.

Everything else in the config has working defaults. The full list is in
[docs/config-reference.md](docs/config-reference.md). Don't change `openrouter.models` unless a model name is
rejected by OpenRouter (see Troubleshooting).

## 5. Start the daemon

```
./install.sh
```

It now passes the readiness check (real owner, key set), so it starts the `daemon` and `a2a` services as well.

**Check:** the status command shows all three services running with no restart loop, and
`tail -n 20 logs/daemon.log` shows poll cycles with no traceback.

## 6. Test it end to end (HUMAN)

Tell the person to send **"ping"** to Argus from their phone. For WhatsApp that means messaging themselves (the
"Message yourself" chat); for iMessage, text the Mac's account.

**Pass:** the message gets a 👀 reaction, then a short reply, then ✅. `tail -n 20 logs/daemon.log` shows a line like
`route=... model=... cost=...`.

## 7. Secrets and saved logins (optional)

Argus never needs a password in chat and the model never sees one. Anything secret is stored outside the model's
reach and injected by the program at request time. Nothing here is required for a working assistant. If the person
wants Argus to use secrets, there are exactly two supported kinds of store. Ask which they want:

| Store | Needed for | Install |
|---|---|---|
| **Local store** (built in: macOS Keychain; on Linux/WSL a mode-600 file under `data/vault/`, or libsecret if `ARGUS_VAULT_BACKEND=secret-tool`) | logins and API tokens Argus uses on the person's behalf (`vault_request`, the browser sign-in) | nothing |
| **Bitwarden Secrets Manager** (`bws`) | Google (Gmail/Calendar/Drive) access, and any secret kept in Bitwarden instead of the local store | `bws` CLI + a machine account token |

No other secret manager (1Password, etc.) is supported. If the person only uses another one, use the local store.

### 7a. Local logins (no setup)

```
python3 bin/argus_vault.py add                    # interactive, masked prompt: HUMAN types the secret
python3 bin/argus_vault.py list                   # metadata only, never secrets
python3 bin/argus_vault.py agent <handle> on      # a login is off-limits to Argus until this is set
```

**HUMAN** step: the person must type the password or token themselves; never accept it in chat or put it on a
command line. **Check:** `python3 bin/argus_vault.py list` shows the handle with `agent_use` true.

### 7b. Bitwarden Secrets Manager (needed for Google)

Bitwarden's *Secrets Manager* is a separate product from the normal Bitwarden password vault. Skip this section
unless the person wants Google access or wants secrets in Bitwarden.

1. Install the CLI: `brew install bws` on macOS (or download from https://github.com/bitwarden/sdk-sm/releases and put it on
   PATH). **Check:** `command -v bws`.
2. **HUMAN:** in the Bitwarden web app, enable Secrets Manager, create a **project**, then a **machine account** with
   *read and write* access to that project, then an **access token** for it. (Copy the project's UUID too.)
3. **HUMAN:** have them add one line to `config/argus.env`, no quotes: `BWS_ACCESS_TOKEN=0.xxxx...`
   **Check:** `grep -q '^BWS_ACCESS_TOKEN=.\+' config/argus.env && echo set`
4. Edit `config/config.json`: under `vault_gate` set `"enabled": true` and `"project_id": "<project uuid>"`. (The
   section is named `vault_gate` for historical reasons; it is also what Google and the Bitwarden login backend
   read. Leave `dir` empty.) If the account is on the EU or a self-hosted server, also set `bitwarden.server_url`.
5. Also set `bitwarden.project_id` to the same UUID (leave `bitwarden.enabled` false). **Check:**
   `python3 bin/bws_secrets.py status` shows `token set: True`, the `bws` path, and a successful fetch. A `FAILED`
   line means the token, project id or `server_url` is wrong.
6. Restart so the daemon sees the new token: the daemon restart command from step 1.

Notes: `bitwarden.enabled` is only for `"harness": "claude"` mode (it passes a project's secrets to the `claude`
process); leave it `false` otherwise. The "save a login from chat" feature needs a separate one-time-form
service (`vault-gate`) that is **not** part of this repo; without it, saving logins is done in Terminal (7a).

### 7c. Google Mail, Calendar, Drive (needs 7b)

1. **HUMAN**, in Google Cloud Console: create a project, enable the Gmail, Calendar and Drive APIs, create an OAuth
   client of type **Desktop app**, add their Google account as a test user, and set publishing status to
   **In production** (in "Testing" the token expires after 7 days; the unverified-app warning is fine).
2. Run `python3 bin/google_auth.py` (or `--services gmail,drive`). **HUMAN:** they paste the client ID and secret at
   its masked prompts and approve Google's consent screen in the browser that opens.
3. **Check:** it prints `Saved to Bitwarden. Connected scopes:`. Then ask Argus by text: "what's on my calendar
   today?".

### 7d. Tailscale (only for phone hand-offs or remote A2A)

Tailscale gives the Mac a private https address that only the person's own devices can reach. Argus uses it so the
person can finish a CAPTCHA/2FA the browser hits, from their phone.

1. **HUMAN:** install Tailscale on the Mac and the phone and sign in to the same account.
   **Check:** `tailscale status` lists both devices (the CLI may be at `/Applications/Tailscale.app/Contents/MacOS/Tailscale`).
2. The browser is on by default (`browser.enabled`); set `browser.allowed_domains` to the sites it may open. The
   hand-off link is generated when a site shows a bot check, and Tailscale must be on when the person opens it.
3. Only if they also want other agents on other devices to reach the A2A listener (port 7891, bound to localhost):
   run `tailscale serve --bg 7891` and set `a2a.public_url` to the https address it prints; see
   [docs/a2a.md](docs/a2a.md).

## 8. Make it yours (optional)

- `CLAUDE.md` is Argus's persona and standing instructions, loaded into every turn. Edit the name and style to
  suit the person. (It's in the protected set, so Argus itself cannot change it.)
- The browser, other agents (A2A) and MCP servers are optional and documented in [README.md](README.md) and
  [docs/](docs/). Don't set them up unless asked.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `./install.sh` exits 2 | Expected until steps 2 and 4 are done, or no systemd. Read the `NOT READY:` / `WARN:` lines. |
| No reply, no 👀 | The sender isn't in `owner`. Re-check step 4. For WhatsApp the id may be the `@lid` form. |
| 👀 then ❌ | Look at `logs/daemon.log` and `logs/daemon.err.log`. `OPENROUTER_API_KEY is not set` means step 2 isn't done; restart the daemon after fixing. A 402 or "insufficient credits" means the OpenRouter account needs credit. |
| OpenRouter says a model doesn't exist | Set `openrouter.models.main`, `.fast`, `.decide` in `config/config.json` to model ids from https://openrouter.ai/models (any chat model works for `main` and `fast`; `decide` is the small triage model). No restart needed. |
| No QR in the log | The WhatsApp service should be running (status command). See `logs/wabridge.err.log`. If it was linked before and is stuck, delete `whatsapp/auth/` and restart it to re-link. |
| `npm` error about Node 20 | The connector needs Node.js 20+. Upgrade Node and re-run `./install.sh`. |
| `bash` tool says bwrap/sandbox unavailable | Linux/WSL: `sudo apt install bubblewrap`. In some containers and hardened hosts unprivileged user namespaces are off; the tool stays disabled rather than running unsandboxed. Everything else works. |
| `python3 -m venv` fails | Debian/Ubuntu: `sudo apt install python3-venv`, re-run the installer. |
| Services stop when you log out (Linux) | `sudo loginctl enable-linger $USER`. |
| WSL: services die when the window closes | WSL2 shuts down when idle. Keep a session alive (see step 0) or run Argus on an always-on machine. |
| `vault-gate is turned off` | A Bitwarden-backed feature (Google, a Bitwarden login) was used without step 7b step 4. |
| `bws failed` / token rejected | Wrong or expired `BWS_ACCESS_TOKEN`, machine account lacks access to the project, or EU/self-hosted `server_url` missing. Run `python3 bin/bws_secrets.py status`. |
| Browser tools fail | `.venv` is missing `aiohttp`: re-run `./install.sh`. The browser also needs Chrome or Chromium installed (Linux/WSL: `sudo apt install chromium`). |
| Changed Python code or `argus.env` | Restart the daemon. Config JSON changes need no restart. |

## Uninstall

macOS:

```
for s in daemon wabridge a2a; do
  launchctl bootout gui/$(id -u)/com.argus.$s 2>/dev/null
  rm -f ~/Library/LaunchAgents/com.argus.$s.plist
done
```

Linux / WSL2:

```
for s in daemon wabridge a2a; do
  systemctl --user disable --now com.argus.$s.service 2>/dev/null
  rm -f ~/.config/systemd/user/com.argus.$s.service
done
systemctl --user daemon-reload
```

Then delete the folder. In WhatsApp, remove the device under Linked Devices.
