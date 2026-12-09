"""
File-backed A2A task store, shared by the listener (a2a_server.py) and the daemon (Daemon.poll_a2a).

One JSON file, data/a2a_tasks.json (Paths.a2a_tasks): {task_id: task}. The store is an object, `A2AStore(paths)`, so a
test can have its own. Every read-modify-write holds the same cross-process lock the other state files use. The listener only ever *creates* tasks (state "submitted"); the daemon claims them, runs the
model, and records the reply. Task states follow the A2A spec: submitted, working, completed, failed, canceled.
"""
import contextlib
import time
import uuid

import argus_common as common
import tool_api

STUCK_AFTER_SEC = 900        # a task "working" this long means the daemon died mid-run
KEEP = 300                   # most recent tasks kept; oldest finished ones are dropped first
TERMINAL = ("completed", "failed", "canceled")


class Refused(Exception):
    """A peer hit a limit (rate or backlog)."""


def _prune(tasks):
    if len(tasks) > KEEP:
        done = sorted((t for t in tasks.values() if t["state"] in TERMINAL), key=lambda t: t["updated"])
        for t in done[:len(tasks) - KEEP]:
            del tasks[t["id"]]


class A2AStore:
    def __init__(self, paths=None):
        self.paths = paths or tool_api.PATHS

    def _load(self):
        return common.load_json(self.paths.a2a_tasks, {})

    @contextlib.contextmanager
    def _locked(self):
        """Every read-modify-write: the tasks dict under the lock, pruned and saved on a clean exit if it changed."""
        with common.locked_json(self.paths.root, self.paths.a2a_tasks, {}) as tasks:
            yield tasks
            _prune(tasks)

    def create(self, peer, text, *, context_id=None, message_id=None, hops=0, rate_per_min=10, max_pending=10):
        """Queue a task. Returns (task, created). A repeated (peer, message_id) returns the existing task."""
        with self._locked() as tasks:
            now = time.time()
            if message_id:
                for t in tasks.values():
                    if t["peer"] == peer and t.get("message_id") == message_id:
                        return dict(t), False
            mine = [t for t in tasks.values() if t["peer"] == peer]
            if sum(1 for t in mine if now - t["created"] < 60) >= rate_per_min:
                raise Refused("rate limit reached, slow down")
            if sum(1 for t in mine if t["state"] in ("submitted", "working")) >= max_pending:
                raise Refused("too many unfinished tasks for this peer")
            tid = uuid.uuid4().hex
            task = {"id": tid, "peer": peer, "text": text, "state": "submitted", "context_id": context_id or tid,
                    "client_context": bool(context_id), "message_id": message_id, "hops": hops, "reply": None,
                    "created": now, "updated": now}
            tasks[tid] = task
            return dict(task), True

    def get(self, task_id, peer=None):
        t = self._load().get(task_id)
        if t is None or (peer is not None and t["peer"] != peer):
            return None
        return dict(t)

    def claim(self, limit=5):
        """Daemon side: fail tasks stuck in 'working', then move the oldest 'submitted' ones to 'working'."""
        with self._locked() as tasks:
            now, out = time.time(), []
            for t in tasks.values():
                if t["state"] == "working" and now - t["updated"] > STUCK_AFTER_SEC:
                    t.update(state="failed", reply="(interrupted: the assistant restarted while working on this)",
                             updated=now)
            for t in sorted((t for t in tasks.values() if t["state"] == "submitted"), key=lambda t: t["created"])[:limit]:
                t.update(state="working", updated=now)
                out.append(dict(t))
            return out

    def finish(self, task_id, reply, ok=True):
        """Record the model's reply. A task canceled while it was running keeps its canceled state."""
        with self._locked() as tasks:
            t = tasks.get(task_id)
            if t is None or t["state"] != "working":
                return None
            t.update(state="completed" if ok else "failed", reply=reply, updated=time.time())
            return dict(t)

    def cancel(self, task_id, peer):
        with self._locked() as tasks:
            t = tasks.get(task_id)
            if t is None or t["peer"] != peer:
                return None
            if t["state"] not in TERMINAL:
                t.update(state="canceled", updated=time.time())
            return dict(t)
