#!/usr/bin/env python3
"""Conversation storage: what Argus remembers of talking to its owner.

There is ONE conversation per owner, however he reaches Argus: WhatsApp, iMessage and the command line all read and
write the session called "owner". Each user message in it carries the channel it came from. Scheduled runs
(`schedule:<id>`) and agents (`a2a:<peer>:<ctx>`) keep sessions of their own.

A session is data/sessions/<key>.json: {"messages": [...], "summary": str, "prompt_tokens": int}. Messages are the
OpenAI chat shape plus optional bookkeeping keys that never go to the model (see META_KEYS and `wire`).
"""
import glob
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import argus_common as common  # noqa: E402

OWNER = "owner"
OWNER_CHANNELS = ("whatsapp", "imessage", "cli")  # session keys that start "<one of these>:" are the owner
META_KEYS = ("channel", "work")                   # bookkeeping on a message; stripped before it is sent to a model


def peer_of(key):
    """'opencode' for 'a2a:opencode:<context>', else ''."""
    parts = key.split(":")
    return parts[1] if parts[0] == "a2a" and len(parts) > 1 else ""


def storage_key(key, trusted=()):
    """The session a conversation key is kept in: every owner channel shares "owner", and so does a TRUSTED peer (your own
    agent works in your one conversation); anything else keeps its own."""
    if key == OWNER or key.split(":", 1)[0] in OWNER_CHANNELS or (peer_of(key) and peer_of(key) in trusted):
        return OWNER
    return key


def channel_of(key):
    """'whatsapp' for 'whatsapp:<jid>', else ''. Which channel a message arrived on."""
    head = key.split(":", 1)[0]
    return head if head in OWNER_CHANNELS else ""


def safe(key):
    return re.sub(r"[^A-Za-z0-9_.@-]", "_", key)


def wire(messages):
    """Messages as a model should see them: bookkeeping keys removed, and a "[via imessage]" mark on a user message
    whenever the channel changed since the previous one, so the model knows he moved."""
    out, current = [], None
    for m in messages:
        m2 = {k: v for k, v in m.items() if k not in META_KEYS}
        ch = m.get("channel")
        if m.get("role") == "user" and ch:
            if current is not None and ch != current and isinstance(m2.get("content"), str):
                m2["content"] = f"[via {ch}] {m2['content']}"
            current = ch
        out.append(m2)
    return out


class SessionStore:
    def __init__(self, paths, log=print):
        self.paths, self.log = paths, log
        self.trusted = frozenset()   # names of trusted peers (settings.trusted_peers); the harness refreshes it every turn

    def path(self, key):
        return os.path.join(self.paths.sessions, safe(storage_key(key, self.trusted)) + ".json")

    def load(self, key):
        if storage_key(key, self.trusted) == OWNER and not os.path.exists(self.path(OWNER)):
            self.migrate_owner()
        s = common.load_json(self.path(key), None) or {}
        s.setdefault("messages", [])
        s.setdefault("summary", "")
        s.setdefault("prompt_tokens", 0)
        return s

    def save(self, key, s):
        os.makedirs(self.paths.sessions, exist_ok=True)
        common.save_json(self.path(key), s)

    def delete(self, key):
        """Forget a conversation (used for one-off messages that don't need a history kept). Never the owner's: a
        trusted peer's one-off message shares that conversation and must not take it away."""
        if storage_key(key, self.trusted) == OWNER:
            return
        try:
            os.remove(self.path(key))
        except OSError:
            pass

    def migrate_owner(self):
        """Before there was one conversation, each chat had its own file (whatsapp_<id>.json). Fold them into
        owner.json, oldest first, tagging each user message with its channel. The old files are renamed *.migrated
        (kept, not read). Does nothing if there are none."""
        old = []
        for ch in OWNER_CHANNELS:
            old += glob.glob(os.path.join(self.paths.sessions, f"{ch}_*.json"))
        old.sort(key=os.path.getmtime)
        if not old:
            return False
        merged = {"messages": [], "summary": "", "prompt_tokens": 0}
        for p in old:
            s = common.load_json(p, None) or {}
            ch = os.path.basename(p).split("_", 1)[0]
            for m in s.get("messages") or []:
                if m.get("role") == "user" and "channel" not in m:
                    m = dict(m, channel=ch)
                merged["messages"].append(m)
            if s.get("summary"):
                merged["summary"] = (merged["summary"] + "\n\n" if merged["summary"] else "") + s["summary"]
        self.save(OWNER, merged)
        for p in old:
            os.replace(p, p + ".migrated")
        self.log(f"[sessions] folded {len(old)} chat session(s) into one owner conversation")
        return True

    def record_outbound(self, key, text, source, when=None):
        """Put something Argus said on its own (a routine's check-in, a note about an agent) into the conversation it
        was sent to, so his reply ("yes, book it") has the message it answers. Merged into the last reply if that was a
        plain one, so the history keeps alternating roles."""
        s = self.load(key)
        when = when or time.strftime("%a %H:%M")
        note = f"[{source}, {when}] {text}"
        msgs = s["messages"]
        if not msgs:
            msgs.append({"role": "user", "content": "[conversation started by Argus]"})
        last = msgs[-1]
        if last.get("role") == "assistant" and not last.get("tool_calls"):
            last["content"] = (last.get("content") or "") + "\n\n" + note
        else:
            msgs.append({"role": "assistant", "content": note})
        self.save(key, s)

    def archive(self, key, messages):
        """Append messages that are about to be dropped to data/archive/<key>.jsonl, so a summary is a view of the
        conversation and not the only copy of it."""
        os.makedirs(self.paths.archive, exist_ok=True)
        path = os.path.join(self.paths.archive, safe(storage_key(key, self.trusted)) + ".jsonl")
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        with open(path, "a", encoding="utf-8") as f:
            for m in messages:
                f.write(json.dumps({"archived": stamp, "message": m}, ensure_ascii=False) + "\n")
