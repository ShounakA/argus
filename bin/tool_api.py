"""
Shared pieces for tool modules (tools/*.py), the loader (toolkit.py) and the harness: the one ToolError,
argument/schema helpers and small path helpers. What the model may read or write (the protected-path lists and the
guards built on them) lives in policy.py.
"""
import os
from datetime import datetime

ROOT = os.path.realpath(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA = os.path.join(ROOT, "data")
MAX_TEXT = 2000

class ToolError(Exception):
    """Bad input or a refused action; reported to the model as a tool error."""


class Paths:
    """Where Argus keeps its files, all derived from one root. Production uses PATHS (the project); a test builds
    Paths(tmpdir) and passes it in, so nothing has to patch module globals and nothing can touch the real data/."""

    def __init__(self, root=ROOT, tools=None):
        self.root = root
        j = lambda *p: os.path.join(root, *p)  # noqa: E731
        self.data = j("data")
        self.tasks, self.schedule = j("data", "tasks.json"), j("data", "schedule.json")   # tasks.json: legacy, imported once
        self.work, self.usage = j("data", "work.json"), j("data", "usage.jsonl")
        self.notes, self.location = j("data", "notes.md"), j("data", "location.json")
        self.a2a_tasks = j("data", "a2a_tasks.json")
        self.facts = j("data", "facts.json")
        self.state, self.wa_inbox, self.turn = j("data", "state.json"), j("data", "wa_inbox.jsonl"), j("data", ".turn.json")
        self.daemon_log = j("logs", "daemon.log")
        self.sessions, self.archive = j("data", "sessions"), j("data", "archive")
        self.skill_proposals, self.connector_proposals = j("data", "skill_proposals"), j("data", "connector_proposals")
        # tools/ is code, so it comes from the project even when `root` is a test's temp dir; skills and connectors
        # are owner-approved content and live under `root`.
        self.tools = tools or os.path.join(ROOT, "tools")
        self.skills, self.connectors = j("skills"), j("connectors")
        self.persona = j("CLAUDE.md")
        self.config, self.env = j("config", "config.json"), j("config", "argus.env")


PATHS = Paths(ROOT)  # the real project; code takes `paths=None` and falls back to this at call time


class Ctx:
    """What a tool gets besides its arguments: the config, who started this turn (`session_key`), the approved skills,
    and `paths` (every file and directory, so a test can point a turn at a temp dir)."""

    def __init__(self, config=None, session_key="", *, skills=None, paths=None, usage=None):
        self.config = config or {}
        self.usage = usage   # callable(record) a tool uses to report a model call it made; None = not recorded
        self.session_key = session_key
        self.skills = skills or {}
        self.paths = paths or PATHS

    def section(self, name):
        """One top-level config section as a dict ({} if it is missing or not an object)."""
        value = self.config.get(name)
        return value if isinstance(value, dict) else {}

    @property
    def openrouter(self):
        return self.section("openrouter")


S = {"type": "string"}


def schema(props, required=()):
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


def now():
    return datetime.now().astimezone()


def text(args, key, required=True, max_len=MAX_TEXT):
    v = args.get(key)
    if v is None or v == "":
        if required:
            raise ToolError(f"'{key}' is required")
        return None
    if not isinstance(v, str):
        raise ToolError(f"'{key}' must be a string")
    v = v.strip()
    if len(v) > max_len:
        raise ToolError(f"'{key}' is too long (max {max_len} characters)")
    return v


def next_id(items, prefix):
    nums = [int(i["id"][len(prefix):]) for i in items
            if isinstance(i.get("id"), str) and i["id"].startswith(prefix) and i["id"][len(prefix):].isdigit()]
    return f"{prefix}{max(nums, default=0) + 1}"


# --- path guards ------------------------------------------------------------------

def within(path, base):
    return path == base or path.startswith(base + os.sep)


def abs_(rel, root):
    return os.path.join(root, rel)


def extra_paths(ctx, key):
    """gateway.sandbox.extra_read / extra_write from config.json."""
    sb = ctx.section("gateway").get("sandbox") or {}
    return [os.path.realpath(os.path.expanduser(x)) for x in sb.get(key, [])]


def resolve(p, root):
    """A path from the model, made absolute against `root` (the project, or a test's temp dir) with symlinks resolved."""
    if not isinstance(p, str) or not p.strip():
        raise ToolError("'path' is required")
    p = os.path.expanduser(p.strip())
    return os.path.realpath(p if os.path.isabs(p) else os.path.join(root, p))
