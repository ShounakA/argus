"""Work items: jobs Argus is doing for him, with their context, state and history (bin/work_store.py).

work_list is the compact view and is safe for peers; work_get returns everything about one item (his words, the log)
and is not offered to other agents."""
from tool_api import S, ToolError, schema, text
from sessions import SessionStore
from usage import UsageLog
from work_store import STATUSES, WorkStore, actor

STATUS = {"type": "string", "enum": list(STATUSES)}
OWNER = {"type": "string", "description": "argus, user, or peer:<name>"}
NOTE_KINDS = {"type": "string", "enum": ["note", "said", "result"]}


def _clean(args, *keys):
    out = {}
    for k in keys:
        if k in ("status", "owner", "due"):
            v = text(args, k, required=False, max_len=100)
        else:
            v = text(args, k, required=False, max_len=4000)
        if v is not None:
            out[k] = v
    return out


def work_list(args, ctx):
    status = args.get("status")
    if status is not None and status not in STATUSES:
        raise ToolError(f"'status' must be one of {', '.join(STATUSES)}")
    keep = ("id", "title", "status", "owner", "due", "next_step", "routine")
    return [{k: i.get(k) for k in keep} for i in WorkStore(ctx.paths).list(status)]


def _routine_session(ctx, routine):
    """What the routine's own conversation holds: its summary and its last few exchanges, clipped. A routine runs in a
    session of its own; asking about the item is when that reaches the main conversation."""
    s = SessionStore(ctx.paths).load(f"schedule:{routine}")
    recent = [{"role": m["role"], "text": str(m.get("content") or "")[:600]} for m in s["messages"][-6:]
              if m.get("role") in ("user", "assistant") and m.get("content")]
    return {"summary": s["summary"], "recent": recent} if (s["summary"] or recent) else None


def work_get(args, ctx):
    item = WorkStore(ctx.paths).get(text(args, "id"))
    calls, cost = UsageLog(ctx.paths).spent(item["id"])
    out = {**item, "spent": {"model_calls": calls, "cost_usd": round(cost, 4)}} if calls else dict(item)
    if item.get("routine"):
        session = _routine_session(ctx, item["routine"])
        if session:
            out["routine_session"] = session
    return out


def work_add(args, ctx):
    fields = _clean(args, "goal", "context", "next_step", "due", "owner")
    item = WorkStore(ctx.paths).add(text(args, "title", max_len=200), by=actor(ctx.session_key), **fields)
    return {"id": item["id"], "title": item["title"], "status": item["status"]}


def work_update(args, ctx):
    wid = text(args, "id")
    fields = _clean(args, "title", "goal", "context", "status", "owner", "due", "next_step", "result")
    if isinstance(args.get("state"), dict):
        fields["state"] = args["state"]
    item = WorkStore(ctx.paths).update(wid, by=actor(ctx.session_key), **fields)
    return {k: v for k, v in item.items() if k != "log"}


def work_note(args, ctx):
    kind = args.get("kind") or "note"
    if kind not in NOTE_KINDS["enum"]:
        raise ToolError("'kind' must be note, said or result")
    return WorkStore(ctx.paths).note(text(args, "id"), text(args, "text", max_len=2000), by=actor(ctx.session_key), kind=kind)


TOOLS = {
    "work_list": (work_list, "List work items (id, title, status, owner, due, next step), optionally by status. "
                  "Use work_get for one item's full context and history.", schema({"status": STATUS})),
    "work_get": (work_get, "Everything about one work item: goal, the context it came from, state, result and the "
                 "full log of what happened.", schema({"id": S}, ["id"])),
    "work_add": (work_add, "Track a job. Put what he wants in `goal` and everything you know in `context` (quote him "
                 "where it matters): later you will have only this, not the conversation. `owner` is argus (you), "
                 "user (his to do) or peer:<name>. `due` is an ISO datetime with offset.",
                 schema({"title": S, "goal": S, "context": S, "next_step": S, "due": S, "owner": OWNER}, ["title"])),
    "work_update": (work_update, "Change a work item: status (open, waiting, snoozed, done, cancelled), next_step, "
                    "result, owner, due, title, goal or context. `state` replaces the item's small JSON object: what a "
                    "routine should remember between runs (e.g. the last price seen). Every change is logged.",
                    schema({"id": S, "title": S, "goal": S, "context": S, "status": STATUS, "owner": OWNER, "due": S,
                            "next_step": S, "result": S, "state": {"type": "object"}}, ["id"])),
    "work_note": (work_note, "Add a line to a work item's log: what you did or found (`note`), something he said "
                  "about it (`said`), or its outcome (`result`). The log is never overwritten.",
                  schema({"id": S, "text": S, "kind": NOTE_KINDS}, ["id", "text"])),
}
