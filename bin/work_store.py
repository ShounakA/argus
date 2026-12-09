"""
Work items: the one place Argus keeps what it is doing for the owner, and what came of it.

A work item is a job. A reminder, a routine, something delegated to another agent, a thing to look into: each is an
item with a goal, the context it came from (his words, kept verbatim), a status, a small `state` a routine can update
between runs, and an append-only `log` of what happened (created, ran, delegated, he said, result). Nothing is
overwritten without a log line, so nothing is lost when a conversation is summarised.

    {id, title, goal, context, status, owner, due, next_step, result, state{}, log[], routine, digest, created, updated}

status:  open | waiting (on someone or something) | snoozed | done | cancelled
owner:   argus | user | peer:<name>
routine: the id of the schedule.json entry that fires this item (the schedule file is only the trigger table)

data/work.json is a list of items. Every read-modify-write holds the same cross-process lock the other state files
use. If data/tasks.json exists from before this store, `migrate` imports it once.
"""
import contextlib
import json
import os
import re
import time

import argus_common as common
import tool_api
from tool_api import ToolError, next_id, now

STATUSES = ("open", "waiting", "snoozed", "done", "cancelled")
TERMINAL = ("done", "cancelled")
LIMITS = {"title": 200, "goal": 2000, "context": 4000, "next_step": 500, "result": 4000}
MAX_STATE_CHARS = 4000
MAX_LOG = 100          # newest entries kept; `log_dropped` counts the rest
MAX_LOG_TEXT = 2000
_LEGACY_MARK = re.compile(r"\s*Then mark task (t\d+) done\.?")


def strip_legacy_mark(prompt):
    """Old reminders told the model to 'mark task tN done' with a tool that no longer exists; the daemon does it now."""
    return _LEGACY_MARK.sub("", prompt or "").strip()


def actor(session_key):
    """Who is acting, for the log: 'chat' (he is talking), 'routine s2', 'agent opencode', or 'argus'."""
    kind, _, rest = (session_key or "").partition(":")
    if kind == "schedule":
        return f"routine {rest}"
    if kind == "a2a":
        return f"agent {rest.split(':')[0]}"
    return "chat" if kind in ("whatsapp", "imessage") else "argus"


class WorkStore:
    def __init__(self, paths=None):
        self.paths = paths or tool_api.PATHS

    # --- storage ---------------------------------------------------------------------------------------------------

    @contextlib.contextmanager
    def _locked(self):
        with common.locked_json(self.paths.root, self.paths.work, []) as items:
            yield items

    def _read(self):
        if not os.path.exists(self.paths.work) and os.path.exists(self.paths.tasks):
            self.migrate()
        return common.load_json(self.paths.work, [])

    @staticmethod
    def _find(items, wid):
        item = next((i for i in items if i.get("id") == wid), None)
        if item is None:
            raise ToolError(f"no work item {wid!r}")
        return item

    @staticmethod
    def _log(item, by, kind, text):
        item["log"].append({"t": now().isoformat(timespec="seconds"), "by": by, "kind": kind,
                            "text": (text or "")[:MAX_LOG_TEXT]})
        if len(item["log"]) > MAX_LOG:
            drop = len(item["log"]) - MAX_LOG
            del item["log"][:drop]
            item["log_dropped"] = item.get("log_dropped", 0) + drop
        item["updated"] = now().isoformat(timespec="seconds")

    # --- reading ---------------------------------------------------------------------------------------------------

    def get(self, wid):
        return self._find(self._read(), wid)

    def all(self):
        """Every item with its log, for the search index."""
        return self._read()

    def list(self, status=None):
        """Items without their log, newest last: the compact view."""
        return [{k: v for k, v in i.items() if k != "log"} for i in self._read()
                if not status or i.get("status") == status]

    @staticmethod
    def _line(i, width=170):
        bits = [f"{i['id']} [{i['status']}]", i["title"]]
        if i.get("due"):
            bits.append("due " + i["due"][:16].replace("T", " "))
        if i.get("routine"):
            bits.append(f"routine {i['routine']}")
        if i.get("next_step"):
            bits.append("next: " + i["next_step"])
        return ("- " + " | ".join(bits))[:width]

    def index(self, limit=20, width=170):
        """A few lines for the system prompt: what is open or waiting, so Argus knows without being asked."""
        live = [i for i in self._read() if i.get("status") in ("open", "waiting")]
        lines = [self._line(i, width) for i in live[:limit]]
        if len(live) > limit:
            lines.append(f"- ... and {len(live) - limit} more (work_list)")
        return lines

    @staticmethod
    def _block(i, log_lines):
        """One open item in full: what it is for, where it stands, what he said, how it last went."""
        head = f"### {i['id']} [{i['status']}] {i['title']}  (owner {i.get('owner', 'argus')}"
        head += f", due {i['due'][:16].replace('T', ' ')})" if i.get("due") else ")"
        out = [head]
        if i.get("routine"):
            out.append(f"Routine: {i['routine']}")
        for label, key in (("Goal", "goal"), ("Context", "context"), ("Next step", "next_step")):
            if i.get(key):
                out.append(f"{label}: {i[key]}")
        if i.get("state"):
            out.append("State: " + json.dumps(i["state"], ensure_ascii=False))
        if i.get("digest"):
            out.append("Earlier: " + i["digest"])
        recent = (i.get("log") or [])[-log_lines:] if log_lines else []
        if recent:
            out.append("Recent:")
            out += [f"- {e['t'][5:16].replace('T', ' ')} {e['by']} {e['kind']}: {e['text'][:300]}" for e in recent]
        return "\n".join(out)

    def pinned(self, max_chars, log_lines=4):
        """Open and waiting items for the system prompt: in full while they fit in `max_chars` (nearest due first, then
        most recently touched), and one line each for the rest. An open item's goal and context are never shortened;
        an item that does not fit is shown as a line and fetched with work_get. Returns (text, how many were in full)."""
        live = [i for i in self._read() if i.get("status") in ("open", "waiting")]
        live.sort(key=lambda i: i.get("updated") or "", reverse=True)
        live.sort(key=lambda i: i.get("due") or "9999")
        blocks, lines, used = [], [], 0
        for i in live:
            b = self._block(i, log_lines)
            if not lines and used + len(b) <= max_chars:   # once one is skipped, the rest are lines too, in order
                blocks.append(b)
                used += len(b)
            else:
                lines.append(self._line(i))
        text = "\n\n".join(blocks)
        if lines:
            text += ("\n\n" if text else "") + ("Others (work_get for the full item):\n" if blocks else "") + "\n".join(lines)
        return text, len(blocks)

    # --- writing ---------------------------------------------------------------------------------------------------

    @staticmethod
    def _clean(fields):
        out = {}
        for k, v in fields.items():
            if v is None:
                continue
            if k in LIMITS:
                if not isinstance(v, str):
                    raise ToolError(f"'{k}' must be a string")
                if len(v) > LIMITS[k]:
                    raise ToolError(f"'{k}' is too long (max {LIMITS[k]} characters)")
                out[k] = v.strip()
            elif k == "status":
                if v not in STATUSES:
                    raise ToolError(f"'status' must be one of {', '.join(STATUSES)}")
                out[k] = v
            elif k == "owner":
                if not (isinstance(v, str) and (v in ("argus", "user") or re.fullmatch(r"peer:[a-z0-9_-]{2,32}", v))):
                    raise ToolError("'owner' must be argus, user or peer:<name>")
                out[k] = v
            elif k == "due":
                if v and not common.is_iso(v):
                    raise ToolError("'due' must be an ISO datetime with offset")
                out[k] = v or None
            elif k == "state":
                if not isinstance(v, dict):
                    raise ToolError("'state' must be an object")
                if len(json.dumps(v)) > MAX_STATE_CHARS:
                    raise ToolError(f"'state' is too large (max {MAX_STATE_CHARS} characters of JSON)")
                out[k] = v
            elif k == "routine":
                out[k] = v
            else:
                raise ToolError(f"unknown field {k!r}")
        return out

    def add(self, title, *, by="argus", **fields):
        fields = self._clean({"title": title, **fields})
        if not fields.get("title"):
            raise ToolError("'title' is required")
        with self._locked() as items:
            stamp = now().isoformat(timespec="seconds")
            item = {"id": next_id(items, "w"), "title": "", "goal": "", "context": "", "status": "open",
                    "owner": "argus", "due": None, "next_step": "", "result": "", "state": {}, "routine": None,
                    "created": stamp, "updated": stamp, "log": []}
            item.update(fields)
            self._log(item, by, "created", item["title"])
            items.append(item)
            return json.loads(json.dumps(item))

    def update(self, wid, *, by="argus", **fields):
        fields = self._clean(fields)
        if not fields:
            raise ToolError("nothing to change")
        with self._locked() as items:
            item = self._find(items, wid)
            changes = []
            for k, v in fields.items():
                if item.get(k) != v:
                    shown = f"{item.get(k)} -> {v}" if k in ("status", "owner", "due") else "changed"
                    changes.append(f"{k} {shown}")
                    item[k] = v
            if changes:
                self._log(item, by, "update", "; ".join(changes))
            return json.loads(json.dumps(item))

    def note(self, wid, text, *, by="argus", kind="note"):
        """Append to the log. `kind`: note | run | said (he said something about it) | delegated | result."""
        if not (isinstance(text, str) and text.strip()):
            raise ToolError("'text' is required")
        with self._locked() as items:
            item = self._find(items, wid)
            self._log(item, by, kind, text.strip())
            return {"id": wid, "log_entries": len(item["log"])}

    def set_digest(self, wid, text):
        """The compressed account of an item's older conversation (compaction writes it; no log line, it is not news)."""
        with self._locked() as items:
            self._find(items, wid)["digest"] = (text or "").strip()

    def discard(self, wid):
        """Remove an item that was just created and whose partner write failed (no orphan item)."""
        with self._locked() as items:
            items[:] = [i for i in items if i.get("id") != wid]

    def finish_if_open(self, wid, result, by="daemon"):
        """A one-off routine sent its message. Close the item unless the turn parked it (waiting/snoozed) or closed it."""
        with self._locked() as items:
            item = next((i for i in items if i.get("id") == wid), None)
            if item is None or item.get("status") != "open":
                return None
            item["status"] = "done"
            item["result"] = (result or "")[:LIMITS["result"]]
            self._log(item, by, "update", "status open -> done (sent)")
            return json.loads(json.dumps(item))

    # --- bringing the old tasks across ------------------------------------------------------------------------------

    def migrate(self):
        """Import data/tasks.json (once), and link the schedule entries that belonged to them. Safe to call again."""
        tasks = common.load_json(self.paths.tasks, [])
        sched = common.load_json(self.paths.schedule, [])
        links = {}   # schedule id -> work id
        with self._locked() as items:
            if items or os.path.exists(self.paths.work):
                return 0
            by_legacy = {}
            for t in tasks:
                stamp = t.get("created") or now().isoformat(timespec="seconds")
                item = {"id": next_id(items, "w"), "title": (t.get("text") or "(untitled)")[:LIMITS["title"]], "goal": "",
                        "context": "", "status": t.get("status") if t.get("status") in STATUSES else "open",
                        "owner": "argus", "due": t.get("due"), "next_step": "", "result": "", "state": {},
                        "routine": None, "created": stamp, "updated": stamp, "legacy_id": t.get("id"), "log": []}
                self._log(item, "migration", "created", f"imported from task {t.get('id')}")
                item["updated"] = stamp
                items.append(item)
                by_legacy[t.get("id")] = item
            for e in sched:
                if e.get("work") or e.get("status") in ("done", "failed"):
                    continue
                m = _LEGACY_MARK.search(e.get("prompt") or "")
                item = by_legacy.get(m.group(1)) if m else None
                if item is None:   # a routine with no task of its own: give it an item
                    goal = strip_legacy_mark(e.get("prompt"))
                    item = {"id": next_id(items, "w"), "title": goal[:80] or f"routine {e.get('id')}", "goal": goal,
                            "context": "", "status": "open", "owner": "argus", "due": None, "next_step": "",
                            "result": "", "state": {}, "routine": None, "created": now().isoformat(timespec="seconds"),
                            "updated": now().isoformat(timespec="seconds"), "log": []}
                    self._log(item, "migration", "created", f"imported from routine {e.get('id')}")
                    items.append(item)
                item["routine"] = e.get("id")
                links[e.get("id")] = item["id"]
        if links:
            with common.locked_json(self.paths.root, self.paths.schedule, []) as live:
                for e in live:
                    if e.get("id") in links:
                        e["work"] = links[e["id"]]
                        e["prompt"] = strip_legacy_mark(e.get("prompt"))
        return len(tasks)
