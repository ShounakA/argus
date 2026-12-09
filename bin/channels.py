"""
Chat channels: how the owner's messages reach Argus and how Argus answers.

Each channel (WhatsApp, iMessage) implements the same small interface, so the daemon has ONE pipeline for an incoming
message instead of a copy per channel (daemon.handle_inbound):

    poll(state, config) -> Batch      new messages from the owner, plus a commit() that records how far we got
    received(msg, config)             optional "got it" feedback (WhatsApp shows 👀)
    react(msg, emoji, config)         optional result feedback (WhatsApp shows ✅ or ❌)
    send(to, text, config) -> bool    raw send
    say(to, text, config) -> bool     Argus's own words. WhatsApp prefixes them so the echo isn't read as input.

Everything that touches the outside world is passed in (`urlopen`, `sleep`, `run`), so tests drive a channel with fakes
and no patching. Only the owner's own messages are ever returned by poll().
"""
import json
import os
import subprocess
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime

LATE_AFTER_SEC = 120
WA_PREFIX = "🔷 Argus: "  # every WhatsApp text Argus sends starts with this; poll() skips such texts as echoes
WA_ECHO_MARKS = ("☤", "🔷")  # other assistants' and Argus's own replies landing in the same self-chat
DEFAULT_WA_BRIDGE = "http://127.0.0.1:7890"
SEEN_IDS_KEPT = 300


@dataclass
class Inbound:
    """One message from the owner, in channel-neutral form."""
    channel: str       # "whatsapp" / "imessage"
    reply_to: str      # where the answer goes (a WhatsApp jid, an iMessage handle)
    text: str          # what the owner wrote
    session_key: str   # one conversation: "whatsapp:<jid>", "imessage:<chat id>"
    prompt: str = ""   # what the model sees: the text, plus a note if it arrived late
    label: str = ""    # who to name in the log
    raw: dict = field(default_factory=dict)  # channel-specific record (WhatsApp needs it to react)

    def __post_init__(self):
        self.prompt = self.prompt or self.text
        self.label = self.label or self.reply_to


@dataclass
class Batch:
    """What poll() found. commit() is called once all messages are handled, and records how far the channel got."""
    messages: list
    commit: object = None

    def finish(self):
        if self.commit:
            self.commit()


class Channel:
    name = ""

    def __init__(self, log=print):
        self.log = log

    def owner_ids(self, config):
        return []

    def owner_target(self, config):
        ids = self.owner_ids(config)
        return ids[0] if ids else None

    def enabled(self, config):
        return bool((config.get("channels") or {}).get(self.name, True))

    def poll(self, state, config):
        return Batch([])

    def received(self, msg, config):
        pass

    def react(self, msg, emoji, config):
        pass

    def send(self, to, text, config):
        raise NotImplementedError

    def say(self, to, text, config):
        return self.send(to, text, config)


def with_age_note(text, rec):
    """A message that reached us long after he sent it (the bridge was offline, the Mac asleep) is passed to the
    model with when it was sent, so "in 2 minutes" or "tomorrow" aren't read against the wrong moment."""
    ts = rec.get("timestamp")
    if not isinstance(ts, (int, float)):
        return text
    age = time.time() - ts
    if age < LATE_AFTER_SEC:
        return text
    sent = datetime.fromtimestamp(ts).astimezone()
    ago = f"{int(age // 60)} min" if age < 7200 else f"{age / 3600:.1f} h"
    return (f"[He sent this at {sent.strftime('%a %b %d %I:%M %p %Z')}, {ago} ago; it only reached you now. "
            f"Judge any relative times from when he sent it.]\n{text}")


class WhatsApp(Channel):
    """Talks to the Node bridge (whatsapp/bridge.js): incoming messages are lines in a JSONL inbox it appends to;
    outgoing ones are HTTP posts to it."""
    name = "whatsapp"

    def __init__(self, inbox_path, log=print, urlopen=None, sleep=None):
        super().__init__(log)
        self.inbox_path = inbox_path
        self._urlopen = urlopen or urllib.request.urlopen
        self._sleep = sleep or time.sleep

    def owner_ids(self, config):
        return (config.get("owner") or {}).get("whatsapp_jids") or []

    def poll(self, state, config):
        if not self.enabled(config):
            return Batch([])
        owner_jids = self.owner_ids(config)
        if not owner_jids:
            self.log("[whatsapp] owner.whatsapp_jids is empty in config.json — skipping (no one authorized yet)")
            return Batch([])
        if not os.path.exists(self.inbox_path):
            return Batch([])
        offset = state.get("wa_offset", 0)
        with open(self.inbox_path) as f:
            lines = f.readlines()
        if lines and not lines[-1].endswith("\n"):
            lines.pop()  # the bridge is mid-write: leave that line for the next pass instead of skipping it forever
        seen_ids = state.setdefault("wa_seen_ids", [])  # recent message ids already handled (capped on commit)

        pending = []
        for i in range(offset, len(lines)):
            line = lines[i].strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            text = rec.get("text") or ""
            if rec.get("jid") not in owner_jids or not text.strip():
                continue
            if text.lstrip().startswith(WA_ECHO_MARKS):
                continue  # our own reply landing in the same self-chat: not a message from the owner (reply loop)
            if rec.get("id") and rec["id"] in seen_ids:
                continue  # WhatsApp can deliver the same message twice (live and again after a reconnect)
            if rec.get("id"):
                seen_ids.append(rec["id"])
            pending.append(Inbound("whatsapp", rec["jid"], text, f"whatsapp:{rec['jid']}",
                                   prompt=with_age_note(text, rec), raw=rec))

        def commit():
            del seen_ids[:-SEEN_IDS_KEPT]
            state["wa_offset"] = len(lines)

        return Batch(pending, commit)

    def _post(self, path, payload, config, timeout):
        url = config.get("wa_bridge_url", DEFAULT_WA_BRIDGE) + path
        req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
        self._urlopen(req, timeout=timeout)

    def send(self, to, text, config):
        # The bridge drops and re-opens its WhatsApp connection many times a day (usually back within seconds),
        # and a send during that window returns HTTP 500. Retry a few times before giving up.
        for attempt in range(1, 4):
            try:
                self._post("/send", {"to": to, "text": text}, config, 15)
                return True
            except Exception as e:
                self.log(f"wa_send failed (try {attempt}/3): {e}")
                if attempt < 3:
                    self._sleep(3 * attempt)
        return False

    def say(self, to, text, config):
        """Argus's own words. The prefix is what stops poll() reading the echo (self-chat messages come back as
        fromMe) as a new message from the owner."""
        return self.send(to, WA_PREFIX + text, config)

    def received(self, msg, config):
        self.react(msg, "👀", config)

    def react(self, msg, emoji, config):
        """React to an incoming message. Best-effort; never raises."""
        rec = msg.raw
        if not rec.get("id") or "fromMe" not in rec:
            return False  # older inbox records lack the info a reaction needs
        try:
            self._post("/react", {"to": rec["jid"], "id": rec["id"], "fromMe": rec["fromMe"],
                                  "participant": rec.get("participant"), "emoji": emoji}, config, 10)
            return True
        except Exception as e:
            self.log(f"wa_react {emoji} failed: {e}")
            return False


class IMessage(Channel):
    """Reads and sends through the `imsg` command-line tool."""
    name = "imessage"

    def __init__(self, log=print, run=None):
        super().__init__(log)
        self._run = run or subprocess.run

    def owner_ids(self, config):
        return (config.get("owner") or {}).get("imessage_handles") or []

    def _json_lines(self, cmd):
        out = self._run(cmd, capture_output=True, text=True, timeout=30)
        rows = []
        for ln in out.stdout.splitlines():  # imsg prints one JSON object per line (not a JSON array)
            ln = ln.strip()
            if ln:
                try:
                    rows.append(json.loads(ln))
                except json.JSONDecodeError:
                    pass
        return rows

    def poll(self, state, config):
        owner_handles = self.owner_ids(config)
        if not self.enabled(config):
            return Batch([])
        if not owner_handles:
            self.log("[imessage] owner.imessage_handles is empty in config.json — skipping (no one authorized yet)")
            return Batch([])
        try:
            chats = self._json_lines(["imsg", "chats", "--limit", "20", "--json"])
        except Exception as e:
            self.log(f"imsg chats failed: {e}")
            return Batch([])

        last_seen = state.setdefault("imessage_last_rowid_by_chat", {})
        pending, highest = [], {}
        for chat in chats:
            chat_id = chat.get("id")
            identifier = chat.get("identifier") or chat.get("name")
            if chat_id is None or not identifier:
                continue
            # Exact match only — do NOT substring-match the whole chat dict, since the owner's own number appears
            # in every chat's metadata (as account holder) and would otherwise make this filter match everything.
            if identifier not in owner_handles:
                continue
            try:
                msgs = self._json_lines(["imsg", "history", "--chat-id", str(chat_id), "--limit", "5", "--json"])
            except Exception as e:
                self.log(f"imsg history failed for {chat_id}: {e}")
                continue
            last_rowid = last_seen.get(str(chat_id), 0)
            for m in sorted(msgs, key=lambda x: x.get("id", 0)):  # newest-first from imsg; handle oldest first
                rowid = m.get("id") or 0
                if rowid <= last_rowid:
                    continue
                highest[chat_id] = max(highest.get(chat_id, last_rowid), rowid)
                text = m.get("text") or ""
                if m.get("is_from_me") or not text.strip():
                    continue
                pending.append(Inbound("imessage", identifier, text, f"imessage:{chat_id}",
                                       label=f"chat={chat_id}", raw={"rowid": rowid, "chat_id": chat_id}))

        def commit():
            for chat_id, rowid in highest.items():
                last_seen[str(chat_id)] = max(last_seen.get(str(chat_id), 0), rowid)

        return Batch(pending, commit)

    def send(self, to, text, config):
        r = self._run(["imsg", "send", "--to", to, "--text", text], check=False)
        if r.returncode != 0:
            self.log(f"imsg_send failed rc={r.returncode}")
        return r.returncode == 0
