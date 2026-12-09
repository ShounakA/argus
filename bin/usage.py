#!/usr/bin/env python3
"""
What the model calls cost, and what each was for.

Every model call (the turn itself, triage, compaction, web_search) is one line in data/usage.jsonl:

    {t, turn, session, work[], purpose, model, prompt_tokens, completion_tokens, cached, cost}

`work` lists the work items the call belongs to: exact for a routine run (its schedule entry names the item), and for a
chat turn the items the turn touched with work_* tools or by scheduling for them (a turn that touched none is
unattributed). When a turn touched several, `report` splits its cost evenly. `cost` is what OpenRouter reported; null
means the provider didn't say, and `report` counts those calls so the total is not read as complete.

Report (owner, in Terminal):
    python3 bin/usage.py --since 7d --by work
    python3 bin/usage.py --work w3
    python3 bin/usage.py --by purpose --since 2026-12-01
    python3 bin/usage.py --session 'schedule:*' --by day
"""
import argparse
import collections
import fnmatch
import json
import os
import re
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import argus_common as common  # noqa: E402
import tool_api  # noqa: E402

_WORK_ID = re.compile(r"\Aw\d+\Z")
_RESULT_WORK = re.compile(r'"(?:work|id)":\s*"(w\d+)"')


def usage_of(raw):
    """OpenRouter's usage block -> the numbers we keep. `cost` is None when the provider didn't report one."""
    raw = raw if isinstance(raw, dict) else {}
    cost = raw.get("cost")
    return {"prompt_tokens": raw.get("prompt_tokens"), "completion_tokens": raw.get("completion_tokens"),
            "cached": (raw.get("prompt_tokens_details") or {}).get("cached_tokens"),
            "cost": float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None}


def call_record(purpose, model, raw_usage):
    return {"purpose": purpose, "model": model, **usage_of(raw_usage)}


def touched_work(name, raw_args, result):
    """Work item ids a tool call was about: work_* by `id`, a new item from work_add/remind_me/schedule_add, a follow-up
    scheduled for an item by `work`."""
    ids = set()
    try:
        args = json.loads(raw_args) if isinstance(raw_args, str) and raw_args.strip() else {}
    except ValueError:
        args = {}
    args = args if isinstance(args, dict) else {}
    if name.startswith("work_") and isinstance(args.get("id"), str) and _WORK_ID.match(args["id"]):
        ids.add(args["id"])
    if name == "schedule_add" and isinstance(args.get("work"), str) and _WORK_ID.match(args["work"]):
        ids.add(args["work"])
    if name in ("work_add", "remind_me", "schedule_add", "schedule_update", "schedule_pause", "schedule_resume",
                "schedule_cancel", "schedule_run_now") and isinstance(result, str) and not result.startswith("error"):
        m = _RESULT_WORK.search(result)
        if m:
            ids.add(m.group(1))
    return ids


def routine_work(paths, session_key):
    """The work item a scheduled run is for (session key `schedule:<id>`), or None."""
    if not (session_key or "").startswith("schedule:"):
        return None
    sid = session_key.split(":", 1)[1]
    for e in common.load_json(paths.schedule, []):
        if e.get("id") == sid:
            return e.get("work")
    return None


class UsageLog:
    def __init__(self, paths=None):
        self.paths = paths or tool_api.PATHS

    def write(self, calls, session, work):
        """Append one turn's calls. `work`: ids of the items the turn belongs to (may be empty)."""
        if not calls:
            return
        os.makedirs(os.path.dirname(self.paths.usage), exist_ok=True)
        turn, t = uuid.uuid4().hex[:8], time.strftime("%Y-%m-%dT%H:%M:%S%z")
        with open(self.paths.usage, "a", encoding="utf-8") as f:
            for c in calls:
                f.write(json.dumps({"t": t, "turn": turn, "session": session, "work": sorted(work), **c}) + "\n")

    def read(self):
        out = []
        try:
            with open(self.paths.usage, encoding="utf-8") as f:
                for line in f:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass   # a half-written last line
        except OSError:
            pass
        return out

    def spent(self, work_id):
        """(calls, cost) attributed to one work item, a shared turn split evenly."""
        calls, cost = 0, 0.0
        for r in self.read():
            if work_id in (r.get("work") or []):
                calls += 1
                cost += (r.get("cost") or 0.0) / len(r["work"])
        return calls, cost


# --- the report --------------------------------------------------------------------------------------------------------

def parse_since(value, now=None):
    """'7d', '12h' or a date (2026-12-01) -> an ISO prefix to compare against, or None."""
    if not value:
        return None
    now = now or time.time()
    m = re.fullmatch(r"(\d+)([dh])", value)
    if m:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now - int(m[1]) * (86400 if m[2] == "d" else 3600)))
    if re.fullmatch(r"\d{4}-\d\d-\d\d", value):
        return value
    raise SystemExit(f"--since must look like 7d, 12h or 2026-12-01, not {value!r}")


def select(rows, since=None, work=None, session=None, model=None, purpose=None):
    out = []
    for r in rows:
        if since and (r.get("t") or "") < since:
            continue
        if work and work not in (r.get("work") or []):
            continue
        if session and not fnmatch.fnmatch(r.get("session") or "", session):
            continue
        if model and model not in (r.get("model") or ""):
            continue
        if purpose and r.get("purpose") != purpose:
            continue
        out.append(r)
    return out


def group(rows, by, titles=None):
    """{key: {calls, cost, tokens, cached, unpriced}}. Grouping by work splits a shared turn evenly; a call with no work
    is '(unattributed)'."""
    acc = collections.defaultdict(lambda: {"calls": 0, "cost": 0.0, "tokens": 0, "cached": 0, "unpriced": 0})

    def add(key, r, share):
        a = acc[key]
        a["calls"] += 1
        a["cost"] += (r.get("cost") or 0.0) * share
        a["tokens"] += (r.get("prompt_tokens") or 0) * share
        a["cached"] += (r.get("cached") or 0) * share
        a["unpriced"] += 1 if r.get("cost") is None else 0

    for r in rows:
        if by == "work":
            ids = r.get("work") or []
            for wid in ids or ["(unattributed)"]:
                label = f"{wid}  {titles[wid]}" if titles and wid in titles else wid
                add(label, r, 1 / max(len(ids), 1))
        else:
            key = {"day": (r.get("t") or "")[:10], "model": r.get("model"), "purpose": r.get("purpose"),
                   "session": r.get("session")}.get(by, "all")
            add(key or "(none)", r, 1)
    return dict(acc)


def render(acc, by):
    rows = sorted(acc.items(), key=lambda kv: -kv[1]["cost"])
    lines = [f"{by:<44} {'calls':>6} {'cost':>10} {'prompt tok':>11} {'cached':>7}"]
    for k, a in rows:
        pct = f"{100 * a['cached'] / a['tokens']:.0f}%" if a["tokens"] else "-"
        lines.append(f"{str(k)[:44]:<44} {a['calls']:>6} {'$%.4f' % a['cost']:>10} {int(a['tokens']):>11} {pct:>7}")
    total = sum(a["cost"] for a in acc.values())
    unpriced = sum(a["unpriced"] for a in acc.values())
    lines.append(f"{'total':<44} {sum(a['calls'] for a in acc.values()):>6} {'$%.4f' % total:>10}")
    if unpriced:
        lines.append(f"({unpriced} call(s) had no cost from the provider, so the total is not complete)")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", help="7d, 12h or 2026-12-01")
    ap.add_argument("--work", help="only calls attributed to this work item (e.g. w3)")
    ap.add_argument("--session", help="glob on the session key, e.g. 'schedule:*'")
    ap.add_argument("--model", help="substring of the model name")
    ap.add_argument("--purpose", choices=["turn", "triage", "compact", "web_search"])
    ap.add_argument("--by", default="day", choices=["day", "work", "purpose", "model", "session"])
    args = ap.parse_args(argv)
    rows = select(UsageLog().read(), parse_since(args.since), args.work, args.session, args.model, args.purpose)
    if not rows:
        print("no usage recorded for that selection (recording started after the work-item change)")
        return 0
    titles = None
    if args.by == "work":
        from work_store import WorkStore
        try:
            titles = {i["id"]: i["title"][:30] for i in WorkStore().list()}
        except Exception:  # noqa: BLE001
            titles = None
    print(render(group(rows, args.by, titles), args.by))
    return 0


if __name__ == "__main__":
    sys.exit(main())
