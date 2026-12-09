#!/usr/bin/env bash
# Argus installer. Non-interactive and safe to re-run. It never asks a question and never overwrites your
# config/config.json or config/argus.env. See INSTALL.md.
#
#   ./install.sh            install everything, start the background services if the config is ready
#                           (launchd on macOS, systemd --user on Linux and WSL2)
#   ./install.sh --check    only check prerequisites and report; change nothing
#
# Exit codes: 0 ok (services loaded), 2 installed but config still needs filling in, 1 a prerequisite is missing.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAUNCH_AGENTS="$HOME/Library/LaunchAgents"
SYSTEMD_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
OS="$(uname -s)"
SERVICES="com.argus.daemon com.argus.wabridge com.argus.a2a"
CHECK_ONLY=0
[ "${1:-}" = "--check" ] && CHECK_ONLY=1

say()  { printf '==> %s\n' "$*"; }
warn() { printf 'WARN: %s\n' "$*" >&2; }
fail() { printf 'MISSING: %s\n' "$*" >&2; MISSING=1; }
MISSING=0

# ---- prerequisites -----------------------------------------------------------------------------------------
say "Checking prerequisites"
case "$OS" in
  Darwin) PKG_HINT="brew install" ;;
  Linux)  PKG_HINT="apt install (or your distro's equivalent)"
          command -v systemctl >/dev/null 2>&1 || warn "systemctl not found: services can't be installed; you will have to run the three processes yourself (INSTALL.md, 'No systemd')"
          command -v bwrap >/dev/null 2>&1 || warn "bubblewrap (bwrap) not found: Argus's bash tool will stay disabled. Install it (apt install bubblewrap) to enable it."
          command -v curl >/dev/null 2>&1 || warn "curl not found: saved-login requests (vault_request) need it" ;;
  *)      fail "unsupported OS '$OS'. Use macOS, Linux, or Windows through WSL2 (see INSTALL.md)" ;;
esac

if command -v python3 >/dev/null 2>&1; then
  python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' || fail "python3 >= 3.9 (found $(python3 --version 2>&1))"
else
  fail "python3 (install with: $PKG_HINT python3)"
fi

NODE_BIN="$(command -v node || true)"
if [ -z "$NODE_BIN" ]; then
  fail "node >= 20 (install with: $PKG_HINT nodejs npm, or https://nodejs.org)"
else
  NODE_MAJOR="$("$NODE_BIN" -p 'process.versions.node.split(".")[0]')"
  [ "$NODE_MAJOR" -ge 20 ] || fail "node >= 20 (found $("$NODE_BIN" --version))"
fi
command -v npm >/dev/null 2>&1 || fail "npm (ships with node)"
[ -n "${NODE_BIN:-}" ] && NODE_DIR="$(dirname "$NODE_BIN")" || NODE_DIR="/usr/local/bin"

[ "$OS" != "Darwin" ] || command -v imsg >/dev/null 2>&1 || warn "imsg not found: iMessage will not work (WhatsApp is unaffected). Skip this if you only use WhatsApp."

if [ "$MISSING" = 1 ]; then echo "Fix the MISSING items above and re-run." >&2; exit 1; fi
if [ "$CHECK_ONLY" = 1 ]; then say "Prerequisites OK"; exit 0; fi

# ---- project files -----------------------------------------------------------------------------------------
mkdir -p "$ROOT/logs" "$ROOT/data"

if [ ! -f "$ROOT/config/config.json" ]; then
  say "Creating config/config.json from the example (owner is still a placeholder)"
  cp "$ROOT/config/config.example.json" "$ROOT/config/config.json"
fi

if [ ! -f "$ROOT/config/argus.env" ]; then
  say "Creating config/argus.env (empty template, mode 600)"
  ( umask 077; printf '%s\n' "OPENROUTER_API_KEY=" > "$ROOT/config/argus.env" )
fi
chmod 600 "$ROOT/config/argus.env"

# ---- dependencies ------------------------------------------------------------------------------------------
say "Installing npm dependencies for the WhatsApp bridge"
(cd "$ROOT/whatsapp" && npm install --no-audit --no-fund --loglevel=error)

if [ ! -x "$ROOT/.venv/bin/python" ]; then
  say "Creating .venv (needed by the browser tools)"
  python3 -m venv "$ROOT/.venv" || { echo "MISSING: python3 venv support (on Debian/Ubuntu: apt install python3-venv)" >&2; exit 1; }
fi
say "Installing aiohttp into .venv"
"$ROOT/.venv/bin/python" -m pip install --quiet --disable-pip-version-check aiohttp

# ---- is the config ready? ----------------------------------------------------------------------------------
READY=1
python3 - "$ROOT" <<'PY' || READY=0
import json, sys, pathlib
root = pathlib.Path(sys.argv[1])
problems = []
try:
    cfg = json.loads((root / "config/config.json").read_text())
except Exception as e:
    problems.append(f"config/config.json is not valid JSON ({e})")
    cfg = {}
owner = cfg.get("owner", {})
real = lambda xs: [x for x in xs if "5555550100" not in x]
if not real(owner.get("whatsapp_jids", [])) and not real(owner.get("imessage_handles", [])):
    problems.append("config/config.json: owner.whatsapp_jids / owner.imessage_handles are still the placeholder")
env = (root / "config/argus.env").read_text() if (root / "config/argus.env").exists() else ""
if not any(l.startswith("OPENROUTER_API_KEY=") and l.split("=", 1)[1].strip() for l in env.splitlines()):
    if cfg.get("harness", "custom") == "custom":
        problems.append("config/argus.env: OPENROUTER_API_KEY is empty")
for p in problems:
    print("NOT READY: " + p, file=sys.stderr)
sys.exit(1 if problems else 0)
PY

# ---- background services -----------------------------------------------------------------------------------
render() {  # render <template> <dest>
  sed -e "s#__ROOT__#$ROOT#g" -e "s#__HOME__#$HOME#g" -e "s#__NODE_BIN__#$NODE_BIN#g" -e "s#__NODE_DIR__#$NODE_DIR#g" "$1" > "$2"
}

if [ "$OS" = "Darwin" ]; then
  say "Writing launchd plists"
  mkdir -p "$LAUNCH_AGENTS"
  for name in $SERVICES; do render "$ROOT/config/$name.plist" "$LAUNCH_AGENTS/$name.plist"; done
  load() {
    launchctl bootout "gui/$(id -u)/$1" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$LAUNCH_AGENTS/$1.plist"
  }
  STATUS_CMD="launchctl list | grep argus"
elif command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
  say "Writing systemd user units"
  mkdir -p "$SYSTEMD_DIR"
  for name in $SERVICES; do render "$ROOT/config/systemd/$name.service" "$SYSTEMD_DIR/$name.service"; done
  systemctl --user daemon-reload
  load() { systemctl --user enable "$1.service" >/dev/null 2>&1 || true; systemctl --user restart "$1.service"; }
  STATUS_CMD="systemctl --user status 'com.argus.*'"
  # Without linger the services stop when you log out (and never start at boot on a headless box).
  loginctl enable-linger "$USER" 2>/dev/null || warn "could not enable linger: run 'sudo loginctl enable-linger $USER' so Argus survives logout"
else
  warn "no systemd user session (on WSL2, enable it: INSTALL.md, 'No systemd'). Nothing was started."
  echo "    Run these in three terminals/tmux panes instead:" >&2
  echo "      cd $ROOT/whatsapp && node bridge.js" >&2
  echo "      cd $ROOT && python3 bin/daemon.py" >&2
  echo "      cd $ROOT && python3 bin/a2a_server.py" >&2
  exit 2
fi

# The WhatsApp bridge always starts: you must link it and text it once before your WhatsApp id is known.
say "Starting the WhatsApp bridge"
load com.argus.wabridge

if [ "$READY" = 0 ]; then
  say "Bridge running. Daemon and A2A listener NOT started: fix the NOT READY items above, then run ./install.sh again."
  echo "    Link WhatsApp: scan the QR in $ROOT/logs/wabridge.out.log"
  exit 2
fi

say "Starting the daemon and A2A listener"
load com.argus.daemon
load com.argus.a2a

say "Done."
echo "    $STATUS_CMD"
echo "    tail -f $ROOT/logs/daemon.log"
echo "First run only: link WhatsApp by scanning the QR in:  $ROOT/logs/wabridge.out.log"
