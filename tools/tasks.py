"""Reminders and routines. data/schedule.json is only the trigger table (when, chat, a link to a work item); what a
reminder or routine IS (goal, context, state, what happened) lives in its work item (bin/work_store.py, tools/work.py).
All writes go through the file lock.

Routines: schedule_add makes one (a recurring `when`), schedule_update edits, schedule_pause / schedule_resume
stop and restart, schedule_run_now fires it on the daemon's next cycle, schedule_cancel retires it."""
from datetime import timedelta

import argus_common as common
from tool_api import S, ToolError, next_id, now, schema, text
from work_store import WorkStore, actor

CHATS = {"type": "string", "enum": ["whatsapp", "imessage"]}


def _validate_when(when):
    """One-off ISO datetime in the future, or a recurring spec. Returns a normalised string."""
    n = now()
    if common.is_iso(when):
        due = common.parse_iso(when)
        if due < n - timedelta(minutes=1):
            raise ToolError(f"'when' is in the past ({when}); it's now {n.isoformat(timespec='seconds')}")
        return due.isoformat(timespec="seconds")
    if common.next_occurrence(when, n) is None:
        raise ToolError("'when' must be an ISO datetime with offset (e.g. 2026-11-26T09:00:00-05:00) or a "
                        "recurring spec: 'HH:MM daily|weekdays|weekends|mon,wed,fri'")
    return when.strip()


def _resolve_when(args):
    """`in_minutes` (relative, computed here from the real clock) or `when` (absolute/recurring)."""
    mins, when = args.get("in_minutes"), text(args, "when", required=False)
    if mins is not None and when:
        raise ToolError("give either 'in_minutes' or 'when', not both")
    if mins is not None:
        if isinstance(mins, bool) or not isinstance(mins, int) or not (1 <= mins <= 60 * 24 * 14):
            raise ToolError("'in_minutes' must be a whole number between 1 and 20160 (14 days)")
        return (now() + timedelta(minutes=mins)).isoformat(timespec="seconds")
    if not when:
        raise ToolError("give 'in_minutes' (e.g. 10) or 'when'")
    return _validate_when(when)


def _chat(args, ctx):
    """Where the text goes: the channel this conversation is on (else whatsapp), never a channel that's turned off."""
    chat = args.get("chat") or (ctx.session_key.split(":", 1)[0] if ctx.session_key.split(":", 1)[0]
                                in ("whatsapp", "imessage") else "whatsapp")
    if chat not in ("whatsapp", "imessage"):
        raise ToolError("'chat' must be whatsapp or imessage")
    if ctx.section("channels").get(chat) is False:
        raise ToolError(f"{chat} is turned off; use the channel he's texting on")
    return chat


def _add_schedule(paths, when, prompt, chat, work, closes):
    """`work`: the item this trigger belongs to. `closes`: firing a one-off finishes that item (true when the entry
    created it; false for a follow-up check on an item that has other business)."""
    with common.locked_json(paths.root, paths.schedule, []) as sched:
        entry = {"id": next_id(sched, "s"), "when": when, "prompt": prompt, "chat": chat, "work": work,
                 "closes": closes}
        sched.append(entry)
    return entry


def remind_me(args, ctx):
    paths, store = ctx.paths, WorkStore(ctx.paths)
    t = text(args, "text", max_len=500)
    when = _resolve_when(args)
    chat = _chat(args, ctx)
    recurring = not common.is_iso(when)
    item = store.add(t[:200], by=actor(ctx.session_key), goal=f"Remind him: {t}", context=t,
                     due=None if recurring else when)
    try:
        entry = _add_schedule(paths, when, f"Send the owner a short text reminder: {t}.", chat, item["id"], True)
    except Exception:
        store.discard(item["id"])  # no orphan item without its reminder
        raise
    store.update(item["id"], routine=entry["id"], by="argus")
    return {"work": item["id"], "schedule": entry["id"], "when": when, "recurring": recurring}


def schedule_list(args, ctx):
    return common.load_json(ctx.paths.schedule, [])


def schedule_add(args, ctx):
    """Without `work`: a new job of its own (a work item is made from `title`/`prompt`/`context`). With `work`: a
    follow-up check on an item that already exists; firing it doesn't close that item."""
    paths, store = ctx.paths, WorkStore(ctx.paths)
    when, prompt, chat = _resolve_when(args), text(args, "prompt"), _chat(args, ctx)
    wid = text(args, "work", required=False)
    if wid:
        store.get(wid)  # must exist
        entry = _add_schedule(paths, when, prompt, chat, wid, False)
        store.note(wid, f"follow-up {entry['id']} scheduled for {when}: {prompt[:200]}", by=actor(ctx.session_key))
        return entry
    title = text(args, "title", required=False, max_len=200) or prompt[:80]
    item = store.add(title, by=actor(ctx.session_key), goal=prompt, context=text(args, "context", required=False, max_len=4000) or "",
                     due=None if not common.is_iso(when) else when)
    try:
        entry = _add_schedule(paths, when, prompt, chat, item["id"], True)
    except Exception:
        store.discard(item["id"])
        raise
    store.update(item["id"], routine=entry["id"], by="argus")
    return entry


def _entry(sched, sid):
    e = next((s for s in sched if s.get("id") == sid), None)
    if e is None:
        raise ToolError(f"no schedule entry {sid!r}")
    return e


def _reset(e):
    for k in ("attempts", "pending_reply", "run_failures", "retry_at"):
        e.pop(k, None)


def _noted(ctx, e, what):
    """Say on the routine's work item what was done to its trigger, so the item (which the next run reads, and which he
    sees when he asks about it) shows the change. Returns {"work": id} for the tool result: that is also how the harness
    knows the turn was about that item."""
    wid = e.get("work")
    if not wid:
        return {}
    try:
        WorkStore(ctx.paths).note(wid, f"{e.get('id')}: {what}", by=actor(ctx.session_key), kind="note")
    except ToolError:
        pass
    return {"work": wid}


def schedule_cancel(args, ctx):
    paths = ctx.paths
    sid = text(args, "id")
    with common.locked_json(paths.root, paths.schedule, []) as sched:
        e = _entry(sched, sid)
        e["status"] = "done"
        wid, closes, entry = e.get("work"), e.get("closes"), dict(e)
    link = _noted(ctx, entry, "cancelled")    # after the schedule lock is released: both files share one lock
    if wid and closes:   # the job went with its trigger
        store = WorkStore(ctx.paths)
        try:
            if store.get(wid).get("status") in ("open", "waiting", "snoozed"):
                store.update(wid, status="cancelled", by=actor(ctx.session_key))
        except ToolError:
            pass
    return {"cancelled": sid, **link}


def schedule_update(args, ctx):
    paths = ctx.paths
    sid = text(args, "id")
    changing_time = args.get("in_minutes") is not None or text(args, "when", required=False)
    prompt, chat = text(args, "prompt", required=False), args.get("chat")
    if not (changing_time or prompt or chat):
        raise ToolError("give at least one of 'when'/'in_minutes', 'prompt' or 'chat' to change")
    when = _resolve_when(args) if changing_time else None
    if chat:
        chat = _chat(args, ctx)
    with common.locked_json(paths.root, paths.schedule, []) as sched:
        e = _entry(sched, sid)
        if when:
            e["when"] = when
            e.pop("next_when", None)       # the daemon recomputes the next run from the new spec
            e["status"] = "pending"
            _reset(e)
        if prompt:
            e["prompt"] = prompt
        if chat:
            e["chat"] = chat
        entry = dict(e)
    link = _noted(ctx, entry, "changed: " + ", ".join(k for k, v in (("when", when), ("prompt", prompt), ("chat", chat)) if v))
    return {**entry, **link}


def schedule_pause(args, ctx):
    paths = ctx.paths
    sid = text(args, "id")
    with common.locked_json(paths.root, paths.schedule, []) as sched:
        e = _entry(sched, sid)
        if e.get("status") in ("done", "failed"):
            raise ToolError(f"{sid} is already {e['status']}")
        e["status"] = "paused"
        entry = dict(e)
    return {"paused": sid, **_noted(ctx, entry, "paused")}


def schedule_resume(args, ctx):
    paths = ctx.paths
    sid = text(args, "id")
    with common.locked_json(paths.root, paths.schedule, []) as sched:
        e = _entry(sched, sid)
        if e.get("status") != "paused":
            raise ToolError(f"{sid} isn't paused")
        e["status"] = "pending"
        e.pop("next_when", None)           # recurring: next run is recomputed from now
        _reset(e)
        entry = dict(e)
    return {**entry, **_noted(ctx, entry, "resumed")}


def schedule_run_now(args, ctx):
    """Fire an entry on the daemon's next cycle (within ~15s), whatever its normal time is."""
    paths = ctx.paths
    sid = text(args, "id")
    with common.locked_json(paths.root, paths.schedule, []) as sched:
        e = _entry(sched, sid)
        if e.get("status") == "paused":
            raise ToolError(f"{sid} is paused; resume it first")
        n = now().isoformat(timespec="seconds")
        if common.is_iso(e.get("when")):
            e["when"] = n
        else:
            e["next_when"] = n
        e["status"] = "pending"
        _reset(e)
        entry = dict(e)
    return {"will_run": sid, "within": "about 15 seconds", **_noted(ctx, entry, "run now")}


TOOLS = {
    "remind_me": (remind_me, "Set a reminder (creates a work item AND the scheduled text). For 'in 10 minutes' use "
                  "`in_minutes` (preferred for relative times). Otherwise `when`: an ISO datetime with timezone offset "
                  "for one-off, or 'HH:MM daily|weekdays|weekends|mon,wed,fri' for a routine.",
                  schema({"text": S, "in_minutes": {"type": "integer"}, "when": S, "chat": CHATS}, ["text"])),
    "schedule_list": (schedule_list, "List scheduled check-ins and routines.", schema({})),
    "schedule_add": (schedule_add, "Schedule a check-in or routine. It becomes a work item (give `title`, and `context` "
                     "with what you know and why he wants it); on each run you are shown that item, so you pick up "
                     "where the last run left off. `prompt` is the instruction for each run. To schedule a follow-up "
                     "on a work item that already exists, pass `work` (its id) instead.",
                     schema({"in_minutes": {"type": "integer"}, "when": S, "prompt": S, "chat": CHATS, "title": S,
                             "context": S, "work": S}, ["prompt"])),
    "schedule_cancel": (schedule_cancel, "Cancel a scheduled entry or routine by id.", schema({"id": S}, ["id"])),
    "schedule_update": (schedule_update, "Change a routine/check-in: its time (`when` or `in_minutes`), its `prompt` "
                        "or its `chat`. Only the fields you give are changed.",
                        schema({"id": S, "in_minutes": {"type": "integer"}, "when": S, "prompt": S, "chat": CHATS},
                               ["id"])),
    "schedule_pause": (schedule_pause, "Pause a routine without losing it. Use schedule_resume to restart it.",
                       schema({"id": S}, ["id"])),
    "schedule_resume": (schedule_resume, "Resume a paused routine; its next run is computed from now.",
                        schema({"id": S}, ["id"])),
    "schedule_run_now": (schedule_run_now, "Run a routine/check-in on the next daemon cycle (about 15 seconds), "
                         "regardless of its normal time. Its normal schedule is unchanged.", schema({"id": S}, ["id"])),
}
