"""Work items: the store, the migration from tasks.json, the tools, and how routines use them (the brief a scheduled run
is given, the run log, closing a one-off). Temp directories only. Run: python3 -I tests/test_work.py"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import daemon  # noqa: E402
import harness  # noqa: E402
import tasks as sched_tools  # noqa: E402  (tools/tasks.py: reminders and routines)
import toolkit  # noqa: E402
import work as work_tools  # noqa: E402  (tools/work.py)
from channels import WhatsApp  # noqa: E402
from fakes import Bridge  # noqa: E402
from reply import Reply  # noqa: E402
from tool_api import Ctx, Paths, ToolError  # noqa: E402
from work_store import WorkStore, actor, strip_legacy_mark  # noqa: E402

n = 0


def check(cond, what, got=""):
    global n
    assert cond, f"{what}: {str(got)[:400]}"
    n += 1


def raises(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except ToolError as e:
        return str(e)
    return None


def fresh():
    p = Paths(tempfile.mkdtemp(prefix="argus-test-"))
    os.makedirs(p.data)
    return p


# --- the store ------------------------------------------------------------------------------------------------------
p = fresh()
st = WorkStore(p)
check(st.list() == [] and st.index() == [], "empty store")
w = st.add("Book flights to Lisbon", by="chat", goal="Under $500, June", context="He said: 'anything after the 10th'",
           due="2026-12-20T09:00:00-05:00")
check(w["id"] == "w1" and w["status"] == "open" and w["owner"] == "argus" and w["log"][0]["kind"] == "created", "add", w)
check(raises(st.add, "") and raises(st.add, "x", status="bogus") and raises(st.add, "x", owner="someone")
      and raises(st.add, "x", due="tomorrow") and raises(st.add, "x" * 300) and raises(st.add, "x", state=[1]),
      "bad input is refused")
st.update("w1", status="waiting", next_step="wait for opencode", state={"best": 430}, by="chat")
w = st.get("w1")
check(w["status"] == "waiting" and w["state"] == {"best": 430} and w["log"][-1]["text"] == "status open -> waiting; next_step changed; state changed",
      "update changes fields and logs it", w["log"][-1])
n_before = len(w["log"])
st.update("w1", status="waiting")
check(len(st.get("w1")["log"]) == n_before, "a change that changes nothing isn't logged")
check(raises(st.update, "w1") and raises(st.update, "w9", status="done"), "empty update and unknown id refused")
st.note("w1", "peer says $430 on TAP", by="agent opencode", kind="result")
check(st.get("w1")["log"][-1]["kind"] == "result" and "log" not in st.list()[0], "note appends; list omits the log")
check(st.index() == ["- w1 [waiting] | Book flights to Lisbon | due 2026-12-20 09:00 | next: wait for opencode"], "index line", st.index())
st.update("w1", status="done")
check(st.index() == [], "done items leave the index")
for i in range(130):
    st.note("w1", f"n{i}")
w = st.get("w1")
check(len(w["log"]) == 100 and w["log_dropped"] > 0 and w["log"][-1]["text"] == "n129", "the log is capped, newest kept, drops counted")
check(st.finish_if_open("w1", "x") is None, "finish_if_open leaves a closed item alone")
check(actor("schedule:s2") == "routine s2" and actor("a2a:opencode:1") == "agent opencode"
      and actor("whatsapp:x") == "chat" and actor("") == "argus", "actor names")

# --- migration from tasks.json ---------------------------------------------------------------------------------------
p = fresh()
json.dump([{"id": "t1", "created": "2026-12-02T19:34:09-05:00", "due": "2026-12-02T19:36:09-05:00", "text": "Turn off the lights", "status": "done"},
           {"id": "t2", "created": "2026-12-04T10:00:00-05:00", "due": "2026-12-04T23:55:00-05:00", "text": "Wish Sam happy birthday", "status": "open"}],
          open(p.tasks, "w"))
json.dump([{"id": "s1", "when": "2026-12-02T19:36:09-05:00", "prompt": "Send the owner a short text reminder: Turn off the lights", "chat": "whatsapp", "status": "done"},
           {"id": "s2", "when": "2026-12-04T23:55:00-05:00", "chat": "whatsapp",
            "prompt": "Send the owner a short text reminder: Wish Sam happy birthday. Then mark task t2 done."},
           {"id": "s5", "when": "08:00 daily", "prompt": "Check the weather and tell him if it will rain.", "chat": "whatsapp"}],
          open(p.schedule, "w"))
st = WorkStore(p)
items = {i["id"]: i for i in st.list()}
check(len(items) == 3 and items["w1"]["title"] == "Turn off the lights" and items["w1"]["status"] == "done"
      and items["w2"]["due"] == "2026-12-04T23:55:00-05:00" and items["w2"]["legacy_id"] == "t2", "tasks imported", items)
sched = {e["id"]: e for e in json.load(open(p.schedule))}
check(sched["s2"]["work"] == "w2" and sched["s2"]["prompt"] == "Send the owner a short text reminder: Wish Sam happy birthday."
      and items["w2"]["routine"] == "s2", "the open reminder is linked to its task's item and its old instruction is stripped", sched["s2"])
check("work" not in sched["s1"], "a finished reminder is left alone")
check(sched["s5"]["work"] == "w3" and items["w3"]["goal"].startswith("Check the weather"), "a routine with no task gets an item", items["w3"])
check(len(WorkStore(p).list()) == 3 and st.migrate() == 0, "migrating again changes nothing")
check(strip_legacy_mark("Remind him. Then mark task t9 done.") == "Remind him.", "strip_legacy_mark")

# --- tools: reminders and routines ------------------------------------------------------------------------------------
p = fresh()
ctx = Ctx({}, "whatsapp:me", paths=p)
r = sched_tools.remind_me({"text": "call mum", "in_minutes": 5}, ctx)
sch = json.load(open(p.schedule))[0]
item = WorkStore(p).get(r["work"])
check(sch["work"] == item["id"] and sch["closes"] is True and item["routine"] == sch["id"] and item["context"] == "call mum"
      and item["log"][0]["by"] == "chat", "remind_me: an item and a trigger linked both ways", (sch, item))
e = sched_tools.schedule_add({"prompt": "Check the TAP fare to LIS", "when": "09:00 daily", "title": "Watch TAP fares",
                              "context": "He wants under $500."}, ctx)
it = WorkStore(p).get(e["work"])
check(it["title"] == "Watch TAP fares" and it["goal"] == "Check the TAP fare to LIS" and it["context"] == "He wants under $500."
      and e["closes"] is True, "schedule_add makes the item", it)
f = sched_tools.schedule_add({"prompt": "Check on this", "in_minutes": 60, "work": it["id"]}, ctx)
check(f["work"] == it["id"] and f["closes"] is False and "follow-up" in WorkStore(p).get(it["id"])["log"][-1]["text"], "follow-up on an existing item", f)
check(raises(sched_tools.schedule_add, {"prompt": "x", "in_minutes": 5, "work": "w99"}, ctx), "follow-up on an unknown item refused")
sched_tools.schedule_cancel({"id": e["id"]}, ctx)
check(WorkStore(p).get(it["id"])["status"] == "cancelled", "cancelling the routine cancels the job it created")
sched_tools.schedule_cancel({"id": f["id"]}, ctx)
check(WorkStore(p).get(it["id"])["status"] == "cancelled" and WorkStore(p).get(r["work"])["status"] == "open", "cancelling a follow-up leaves other items alone")

# --- tools: work_* -----------------------------------------------------------------------------------------------------
p = fresh()
ctx = Ctx({}, "whatsapp:me", paths=p)
a = work_tools.work_add({"title": "Find a venue", "goal": "A quiet place for 6", "context": "his words: 'not too loud'", "owner": "argus"}, ctx)
check(a["id"] == "w1", "work_add", a)
work_tools.work_update({"id": "w1", "status": "waiting", "next_step": "ask opencode", "state": {"asked": True}}, ctx)
work_tools.work_note({"id": "w1", "text": "he prefers Yonge St", "kind": "said"}, ctx)
g = work_tools.work_get({"id": "w1"}, ctx)
check(g["state"] == {"asked": True} and g["context"].startswith("his words") and [e["kind"] for e in g["log"]] == ["created", "update", "said"]
      and g["log"][-1]["by"] == "chat", "work_get returns everything", g)
check(set(work_tools.work_list({}, ctx)[0]) == {"id", "title", "status", "owner", "due", "next_step", "routine"}
      and "context" not in work_tools.work_list({}, ctx)[0], "work_list is the compact view (safe for peers)")
check(raises(work_tools.work_list, {"status": "bogus"}, ctx) and raises(work_tools.work_note, {"id": "w1", "text": "x", "kind": "weird"}, ctx),
      "bad status and bad note kind refused")
check(toolkit.call_tool("work_update", json.dumps({"id": "w1", "bogus": 1}), ctx, toolkit.ToolRegistry(p).load_tools("harness", log=lambda m: None)).startswith("error"),
      "unknown arguments are rejected by the loader")
check("work_get" not in harness.peer_tools(toolkit.ToolRegistry(p).load_tools("harness", log=lambda m: None), {})
      and "work_list" in harness.peer_tools(toolkit.ToolRegistry(p).load_tools("harness", log=lambda m: None), {}),
      "peers get work_list, never work_get")

# --- the prompt index ------------------------------------------------------------------------------------------------
hx = harness.Harness(registry=toolkit.ToolRegistry(p), log=lambda m: None)
sp = hx.system_prompt({"summary": ""}, {})
check("## Work in flight" in sp and "### w1 [waiting] Find a venue" in sp and "Goal: A quiet place for 6" in sp
      and "his words: 'not too loud'" in sp, "open work is in the system prompt, in full", sp[-400:])
check("## Work in flight" not in harness.Harness(registry=toolkit.ToolRegistry(fresh()), log=lambda m: None).system_prompt({"summary": ""}, {}),
      "no section when nothing is open")

# --- pinned items: in full while they fit, a line each after that, never shortened ----------------------------------------
p3 = fresh()
st3 = WorkStore(p3)
st3.add("Plan the offsite", goal="Book a venue for 12 people in March", context="He said: under $3k, near a train station, "
        "no Mondays. " + "detail " * 200, due="2026-12-20T09:00:00-05:00")
st3.add("Watch the TAP fare", goal="Tell him if under $500", state={"best": 430})
st3.add("Old thing", goal="g", status="open")
for k in range(6):
    st3.note("w2", f"checked {k}", by="routine s9", kind="run")
txt, full = st3.pinned(100000, log_lines=2)
check(full == 3 and "Book a venue for 12 people in March" in txt and "no Mondays" in txt, "all three in full", txt[:200])
check(txt.index("w1") < txt.index("w2"), "nearest due first")
check("State: {\"best\": 430}" in txt and "checked 5" in txt and "checked 4" in txt and "checked 3" not in txt, "state and the last log lines only")
w1len = len(st3._block(st3.get("w1"), 4))
txt, full = st3.pinned(w1len + 10, log_lines=4)
check(full == 1 and "no Mondays" in txt and ("detail " * 199 + "detail") in txt, "what fits is whole, never cut", full)
check("Others (work_get for the full item):\n- w2 [open] | Watch the TAP fare" in txt and "Book a venue" not in txt.split("Others")[1],
      "the rest are one line each", txt[-300:])
txt, full = st3.pinned(0)
check(full == 0 and txt.startswith("- w1") and "###" not in txt, "no room: lines only", txt[:80])
st3.update("w2", status="done")
check("w2" not in st3.pinned(100000)[0], "a finished item is no longer pinned")
check(harness.Harness(registry=toolkit.ToolRegistry(p3), log=lambda m: None).work_index({"context_tokens": 10, "pinned_fraction": 0.5,
      "pinned_log_lines": 4}).count("### ") == 0, "a tiny budget puts everything on lines")
import settings  # noqa: E402
check(settings.context({})["pinned_fraction"] == 0.25 and settings.context({"openrouter": {"keep_messages": 4}})["keep_messages"] == 4
      and settings.context({"openrouter": {"keep_messages": 4}, "context": {"keep_messages": 6}})["keep_messages"] == 6
      and settings.context({"context": {"bogus": 1}}).get("bogus") is None, "context settings: defaults, legacy spelling, new section wins")
check(settings.unknown_keys({"context": {"pinned_fraction": 0.3, "pinned_fractoin": 1}}) == ["context.pinned_fractoin"], "typos are flagged")

# --- the daemon: routine brief, run log, closing -----------------------------------------------------------------------
p = fresh()
bridge = Bridge()
turns = []
d = daemon.Daemon(paths=p, config={"owner": {"whatsapp_jids": ["j@s.whatsapp.net"]}},
                  run_turn=lambda prompt, key: Reply.of(turns.append((key, prompt)) or "Fare is $410, down from $430."))
d.channels = {"whatsapp": WhatsApp("/nonexistent", log=d.log, urlopen=bridge.urlopen, sleep=lambda s: None),
              "imessage": daemon.channels_mod.IMessage(log=d.log)}
ctx = Ctx({}, "whatsapp:me", paths=p)
past = "2020-01-01T00:00:00-05:00"
rt = sched_tools.schedule_add({"prompt": "Check the TAP fare", "when": "09:00 daily", "title": "Watch TAP fares",
                               "context": "Under $500, June."}, ctx)
WorkStore(p).update(rt["work"], state={"last_price": 430}, next_step="tell him if it drops", by="routine")
WorkStore(p).note(rt["work"], "first look: $430", by="routine s1", kind="run")
sched = json.load(open(p.schedule)); sched[0]["next_when"] = past; json.dump(sched, open(p.schedule, "w"))
d.run_schedule()
brief = turns[0][1]
check(turns[0][0] == f"schedule:{rt['id']}" and "Watch TAP fares" in brief and "Under $500, June." in brief
      and '"last_price": 430' in brief and "first look: $430" in brief and "tell him if it drops" in brief
      and brief.endswith("This run: Check the TAP fare") and "NO_REPLY" in brief, "the run is given the work item", brief)
w = WorkStore(p).get(rt["work"])
check(w["log"][-1]["kind"] == "run" and w["log"][-1]["text"] == "Fare is $410, down from $430." and w["status"] == "open",
      "the run is logged; a recurring item stays open", w["log"][-1])

one = sched_tools.remind_me({"text": "stretch", "in_minutes": 1}, ctx)
fu = sched_tools.schedule_add({"prompt": "Check on the fares", "in_minutes": 1, "work": rt["work"]}, ctx)
sched = json.load(open(p.schedule))
for e in sched:
    if e["id"] in (one["schedule"], fu["id"]):
        e["when"] = past
json.dump(sched, open(p.schedule, "w"))
d.run_schedule()
check(WorkStore(p).get(one["work"])["status"] == "done" and WorkStore(p).get(one["work"])["result"].startswith("sent:"),
      "a fired one-off reminder closes its item")
check(WorkStore(p).get(rt["work"])["status"] == "open", "a follow-up firing does not close the item it checks on")

# a model that parks the item during its run keeps it parked
two = sched_tools.remind_me({"text": "ask the landlord", "in_minutes": 1}, ctx)
sched = json.load(open(p.schedule))
for e in sched:
    if e["id"] == two["schedule"]:
        e["when"] = past
json.dump(sched, open(p.schedule, "w"))


def parks(prompt, key):
    WorkStore(p).update(two["work"], status="waiting")
    return Reply.of("asked")


d.run_turn = parks
d.run_schedule()
check(WorkStore(p).get(two["work"])["status"] == "waiting", "an item the turn set to waiting is not closed")

# legacy prompt text never reaches the model
check("Then mark task" not in d.routine_prompt({"id": "sX", "prompt": "Remind him. Then mark task t5 done."}), "legacy instruction stripped")
check(d.routine_prompt({"id": "sY"}) == "Check in with the owner.", "no prompt, no item: the old default")

# --- routines and the main conversation: changes show on the item, asking about it reaches the routine's own session ------------
import usage as usage_log  # noqa: E402
from sessions import SessionStore  # noqa: E402
p = fresh()
ctx = Ctx({}, "whatsapp:me", paths=p)
rt = sched_tools.schedule_add({"prompt": "Check the TAP fare", "when": "09:00 daily", "title": "Watch TAP fares", "context": "under $500"}, ctx)
wid, sid = rt["work"], rt["id"]
def logged(): return [e["text"] for e in WorkStore(p).get(wid)["log"] if e["kind"] == "note"]
res = sched_tools.schedule_update({"id": sid, "when": "10:00 daily", "prompt": "Check TAP and Iberia"}, ctx)
check(res["work"] == wid and logged()[-1] == f"{sid}: changed: when, prompt", "changing a routine is written on its item", logged())
for fn, args, what in ((sched_tools.schedule_pause, {"id": sid}, "paused"), (sched_tools.schedule_resume, {"id": sid}, "resumed"),
                       (sched_tools.schedule_run_now, {"id": sid}, "run now"), (sched_tools.schedule_cancel, {"id": sid}, "cancelled")):
    res = fn(args, ctx)
    check(res["work"] == wid and logged()[-1] == f"{sid}: {what}", f"{what}: noted on the item and the result names it", (res, logged()))
    check(usage_log.touched_work(fn.__name__, json.dumps(args), json.dumps(res)) == {wid}, f"{what}: the turn counts as about that item", res)
check(WorkStore(p).get(wid)["log"][-1]["by"] == "chat", "attributed to who did it")
# a routine's own session: tagged with its item, readable through the item
p = fresh()
ctx = Ctx({}, "whatsapp:me", paths=p)
rt = sched_tools.schedule_add({"prompt": "Check the TAP fare", "when": "09:00 daily", "title": "Watch TAP fares"}, ctx)
check(work_tools.work_get({"id": rt["work"]}, ctx).get("routine_session") is None, "no routine conversation yet: nothing extra")
class OneShot:
    def models(self, cfg): return {"main": "M", "fast": "F", "decide": "D"}
    def chat(self, cfg, model, messages, tools=None, last_usage=None, **kw):
        return {"role": "assistant", "content": "Fare is $410 today."}
hxr = harness.Harness(client=OneShot(), registry=toolkit.ToolRegistry(p), log=lambda m: None)
hxr.run("This run: check the fare", f"schedule:{rt['id']}", {"openrouter": {"triage": False}})
sess = SessionStore(p).load(f"schedule:{rt['id']}")
check(sess["messages"][0].get("work") == [rt["work"]], "a routine's turn is tagged with its item from the start", sess["messages"][0])
sess["summary"] = "Fares have been $410-$450 all week."
SessionStore(p).save(f"schedule:{rt['id']}", sess)
got = work_tools.work_get({"id": rt["work"]}, ctx)
check(got["routine_session"]["summary"].startswith("Fares have been") and got["routine_session"]["recent"][-1] ==
      {"role": "assistant", "text": "Fare is $410 today."}, "work_get shows the routine's own summary and last exchanges", got.get("routine_session"))
check("routine_session" not in work_tools.work_list({}, ctx)[0], "the compact list does not")

print(f"ALL OK ({n} checks)")
