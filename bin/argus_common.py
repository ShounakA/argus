"""Shared helpers for the Argus daemon and the tool gateway (argus_mcp.py)."""
import contextlib
import fcntl
import json
import os
from datetime import datetime, timedelta

DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def parse_iso(value):
    """ISO datetime -> aware datetime (naive input is treated as local time)."""
    d = datetime.fromisoformat(value)
    if d.tzinfo is None:
        d = d.astimezone()
    return d


def is_iso(value):
    try:
        datetime.fromisoformat(value)
        return True
    except (TypeError, ValueError):
        return False


def next_occurrence(spec, after):
    """Next local datetime strictly after `after` matching a recurring spec like
    "08:00 daily", "08:00 weekdays", "18:30 weekends", or "09:00 mon,wed,fri".
    Returns None if the spec can't be parsed."""
    try:
        parts = spec.split()
        hh, mm = (int(x) for x in parts[0].split(":"))
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            return None
        rule = parts[1].lower() if len(parts) > 1 else "daily"
        if rule == "daily":
            days = set(range(7))
        elif rule == "weekdays":
            days = set(range(5))
        elif rule == "weekends":
            days = {5, 6}
        else:
            days = {DAY_NAMES.index(d.strip()[:3]) for d in rule.split(",")}
        for i in range(8):
            cand = (after + timedelta(days=i)).replace(hour=hh, minute=mm, second=0, microsecond=0)
            if cand > after and cand.weekday() in days:
                return cand
    except (ValueError, IndexError, AttributeError):
        pass
    return None


@contextlib.contextmanager
def file_lock(root):
    """Cross-process lock for read-modify-write of data/*.json (daemon + gateway)."""
    os.makedirs(os.path.join(root, "data"), exist_ok=True)
    with open(os.path.join(root, "data", ".lock"), "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def clip(s, n=20000):
    """Cut long tool/command output so one result can't flood the model's context."""
    return s if len(s) <= n else s[:n] + f"\n...[truncated, {len(s) - n} more characters]"


def load_env_file(path, override=True):
    """Load KEY=VALUE lines (blank lines and # comments skipped) into os.environ. override=False keeps variables
    that are already set, which is what a manual run wants; the daemon overrides so the file always wins."""
    if not os.path.exists(path):
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            if override:
                os.environ[key.strip()] = val.strip()
            else:
                os.environ.setdefault(key.strip(), val.strip())


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path) as f:
        return json.load(f)


def save_json(path, data):
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


@contextlib.contextmanager
def locked_json(root, path, default):
    """Read-modify-write of a JSON file under the cross-process lock:

        with locked_json(ROOT, PATH, []) as items:
            items.append(...)          # mutate in place

    The file is saved when the block ends normally AND the data changed. If the block raises, nothing is written, so
    a refused action can never leave half an update behind. Do not nest it (the lock is not re-entrant) and do not
    do slow work (network, model calls) inside it."""
    with file_lock(root):
        data = load_json(path, default)
        before = json.dumps(data, sort_keys=True)
        yield data
        if json.dumps(data, sort_keys=True) != before:
            save_json(path, data)
