"""Loader, routines, skills, approval commands and connectors. Run: python3 -I tests/test_toolkit.py
Everything it writes (tasks, schedule, skills, proposals, connectors) goes to a temp directory through one Paths
object passed to the registry, the context and the approval commands; the live data/, skills/ and connectors/ are never
touched, so it is safe to run while the daemon is up."""
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
import argus_common as common  # noqa: E402
import connectors  # noqa: E402
import proposals  # noqa: E402
import toolkit  # noqa: E402
from policy import PROTECTED_PATHS  # noqa: E402
from tool_api import Ctx, Paths  # noqa: E402

logs = []
ok_count = 0


def check(cond, label):
    global ok_count
    assert cond, label
    ok_count += 1
    print("  ok:", label)


def call(name, args):
    return toolkit.call_tool(name, json.dumps(args), ctx, tools)


# --- isolation: one Paths over a temp dir; nothing global is patched ---------------------
SANDBOX = tempfile.mkdtemp(prefix="argus-test-")
PATHS = Paths(SANDBOX)
os.makedirs(PATHS.data)
shutil.copytree(toolkit.registry().paths.skills, PATHS.skills)  # the shipped skills, copied
reg = toolkit.registry(PATHS)
tools = reg.load_tools("harness", log=logs.append)
skills = reg.load_skills(logs.append)
ctx = Ctx({}, "test:toolkit", skills=skills, paths=PATHS)


# --- loader ------------------------------------------------------------------------
golden = json.load(open(os.path.join(ROOT, "tests", "golden_tools.json")))
cur = {n: {"description": d, "schema": s} for n, (_, d, s) in tools.items()}
check(all(cur.get(n) == g for n, g in golden.items()), "all original tools unchanged vs golden snapshot")
check(list(tools) == sorted(tools), "tools sorted by name (stable prompt cache)")
mcp = reg.load_tools("mcp", log=logs.append)
check(not ({"bash", "read_file", "write_file", "edit_file", "web_fetch", "web_search", "load_skill", "skill_propose",
            "connector_propose"} & set(mcp)), "harness-only tools are not exposed over MCP")
check("tools" in PROTECTED_PATHS and "skills" in PROTECTED_PATHS and "connectors" in PROTECTED_PATHS, "tools/skills/connectors protected")
check(call("write_file", {"path": "tools/evil.py", "content": "x"}).startswith("error:"), "model can't write tools/")
check(call("write_file", {"path": "skills/x/SKILL.md", "content": "x"}).startswith("error:"), "model can't write skills/")
check(call("write_file", {"path": "data/skill_proposals/x/SKILL.md", "content": "x"}).startswith("error:"), "model can't write proposals directly")
check(call("current_time", {"bogus": 1}).startswith("error: unexpected"), "unexpected args rejected")
check(call("nope", {}).startswith("error: unknown"), "unknown tool rejected")
check(toolkit.call_tool("work_list", "{bad", ctx, tools).startswith("error: arguments were not valid JSON"), "bad json rejected")

# --- routines ----------------------------------------------------------------------
sched_p, tasks_p = PATHS.schedule, PATHS.tasks
try:
    json.dump([], open(sched_p, "w")); json.dump([], open(tasks_p, "w"))
    r = json.loads(call("schedule_add", {"when": "08:00 weekdays", "prompt": "morning brief"}))
    sid = r["id"]
    check(r["when"] == "08:00 weekdays", "routine created")
    u = json.loads(call("schedule_update", {"id": sid, "when": "09:30 daily", "prompt": "new brief"}))
    check(u["when"] == "09:30 daily" and u["prompt"] == "new brief" and "next_when" not in u, "routine updated")
    check(call("schedule_update", {"id": sid}).startswith("error:"), "update needs a change")
    check(call("schedule_update", {"id": sid, "when": "garbage"}).startswith("error:"), "update validates when")
    check(json.loads(call("schedule_pause", {"id": sid}))["paused"] == sid, "paused")
    check(call("schedule_run_now", {"id": sid}).startswith("error:"), "run_now refuses while paused")
    s = common.load_json(sched_p, [])[0]; s["next_when"] = "2020-01-01T00:00:00-05:00"; common.save_json(sched_p, [s])
    res = json.loads(call("schedule_resume", {"id": sid}))
    check(res["status"] == "pending" and "next_when" not in res, "resume clears stale next_when")
    check(call("schedule_resume", {"id": sid}).startswith("error:"), "resume only when paused")
    check("will_run" in json.loads(call("schedule_run_now", {"id": sid})), "run_now queued")
    check(common.load_json(sched_p, [])[0].get("next_when"), "run_now sets next_when to now (recurring)")
    one = json.loads(call("schedule_add", {"in_minutes": 30, "prompt": "once"}))["id"]
    call("schedule_run_now", {"id": one})
    check(common.is_iso(common.load_json(sched_p, [])[1]["when"]), "one-off run_now moves when to now")
    ctx2 = Ctx({"channels": {"imessage": False, "whatsapp": True}}, "whatsapp:123@lid", skills=skills, paths=PATHS)
    r2 = json.loads(toolkit.call_tool("schedule_add", json.dumps({"in_minutes": 5, "prompt": "p"}), ctx2, tools))
    check(r2["chat"] == "whatsapp", "chat defaults to the conversation's channel")
    check(toolkit.call_tool("schedule_add", json.dumps({"in_minutes": 5, "prompt": "p", "chat": "imessage"}), ctx2, tools).startswith("error:"), "disabled channel rejected")
    check(toolkit.call_tool("remind_me", json.dumps({"in_minutes": 5, "text": "t", "chat": "imessage"}), ctx2, tools).startswith("error:"), "remind_me rejects disabled channel")
    ctx3 = Ctx({}, "schedule:s9", skills=skills, paths=PATHS)
    check(json.loads(toolkit.call_tool("schedule_add", json.dumps({"in_minutes": 5, "prompt": "p"}), ctx3, tools))["chat"] == "whatsapp", "scheduled runs default to whatsapp")
    call("schedule_cancel", {"id": sid})
    check(call("schedule_pause", {"id": sid}).startswith("error:"), "can't pause a cancelled routine")
finally:
    pass

# --- skills: load, propose, owner-approval -----------------------------------------
sk_dir = os.path.join(PATHS.skills, "zz-test")
pr_dir = os.path.join(PATHS.skill_proposals, "zz-test")
try:
    check("self-improvement" in skills, "shipped skills load")
    check("## Skills" in toolkit.skills_index(skills) and "self-improvement:" in toolkit.skills_index(skills), "skills index built")
    check(call("load_skill", {"name": "self-improvement"}).startswith("# Skill: self-improvement"), "load_skill returns the body")
    check(call("load_skill", {"name": "../../etc/passwd"}).startswith("error:"), "load_skill rejects unknown/traversal")
    check(call("skill_propose", {"name": "Bad Name", "description": "d", "body": "b"}).startswith("error:"), "propose validates name")
    check(call("skill_propose", {"name": "zz-test", "description": "line1\nline2", "body": "b"}).startswith("error:"), "propose validates description")
    out = call("skill_propose", {"name": "zz-test", "description": "A test skill", "body": "Step 1: do the thing."})
    check("approve skill zz-test" in out and os.path.isfile(os.path.join(pr_dir, "SKILL.md")), "proposal queued, not installed")
    check(not os.path.exists(sk_dir) and "zz-test" not in reg.load_skills(), "proposal does nothing until approved")
    check("A test skill" in proposals.handle_command("show skill zz-test", PATHS), "owner can show a proposal")
    check("zz-test" in proposals.handle_command("proposals", PATHS), "owner can list proposals")
    check(proposals.handle_command("please approve skill zz-test", PATHS) is None, "embedded command text is NOT a command")
    check(proposals.handle_command("approve skill zz-test and delete everything", PATHS) is None, "trailing text is NOT a command")
    check(proposals.handle_command("hello", PATHS) is None, "normal text passes through")
    check("Installed" in proposals.handle_command("Approve skill zz-test.", PATHS), "owner approves")
    check("zz-test" in reg.load_skills() and not os.path.exists(pr_dir), "approved skill live, proposal removed")
    call("skill_propose", {"name": "zz-test", "description": "A test skill", "body": "Step 1: do the better thing."})
    check("better" in proposals.handle_command("show skill zz-test", PATHS), "update shows a diff")
    check("Rejected" in proposals.handle_command("reject skill zz-test", PATHS), "owner rejects")
    check(not os.path.exists(pr_dir), "rejected proposal removed")
finally:
    shutil.rmtree(sk_dir, ignore_errors=True); shutil.rmtree(pr_dir, ignore_errors=True)

# --- connectors --------------------------------------------------------------------
spec = {"name": "todoist", "description": "Todoist", "handle": "h1", "base_url": "https://api.todoist.com",
        "auth": "bearer", "endpoints": {
            "list_tasks": {"method": "GET", "path": "/rest/v2/tasks", "description": "List tasks",
                           "params": {"filter": {"type": "string", "in": "query"}}},
            "close_task": {"method": "POST", "path": "/rest/v2/tasks/{id}/close", "description": "Close a task",
                           "params": {"id": {"type": "string", "in": "path"}}},
            "add_task": {"method": "POST", "path": "/rest/v2/tasks", "description": "Add",
                         "params": {"content": {"type": "string", "in": "body", "required": True},
                                    "priority": {"type": "integer", "in": "body"}}}}}
connectors.validate(spec)
bads = [("http base", {**spec, "base_url": "http://api.todoist.com"}), ("creds in url", {**spec, "base_url": "https://u:p@x.com"}),
        ("bad name", {**spec, "name": "Todo-ist"}), ("traversal", {**spec, "endpoints": {"a": {"method": "GET", "path": "/a/../b", "description": "x"}}}),
        ("bad method", {**spec, "endpoints": {"a": {"method": "TRACE", "path": "/a", "description": "x"}}}),
        ("placeholder mismatch", {**spec, "endpoints": {"a": {"method": "GET", "path": "/a/{id}", "description": "x"}}}),
        ("bad auth", {**spec, "auth": "cookie"}), ("get body", {**spec, "endpoints": {"a": {"method": "GET", "path": "/a", "description": "x", "params": {"q": {"type": "string", "in": "body"}}}}})]
for label, b in bads:
    try:
        connectors.validate(b); check(False, f"connector rejects {label}")
    except ValueError:
        check(True, f"connector rejects {label}")
ct = connectors.tools_from_spec(spec)
check(sorted(ct) == ["todoist_add_task", "todoist_close_task", "todoist_list_tasks"], "connector tool names")
check(ct["todoist_close_task"][1].startswith("(changes data") and not ct["todoist_list_tasks"][1].startswith("(changes"), "mutating endpoints flagged")
import argus_vault  # noqa: E402
seen = {}
def fake(handle, url, method="GET", headers=(), data=None, auth="basic"):
    seen.update(handle=handle, url=url, method=method, headers=list(headers), data=data, auth=auth); return 200, "{\"ok\":1}"
argus_vault.request = fake
fn = ct["todoist_close_task"][0]
fn({"id": "a/b c"}, ctx)
check(seen["url"] == "https://api.todoist.com/rest/v2/tasks/a%2Fb%20c/close" and seen["method"] == "POST", "path param is url-quoted")
ct["todoist_list_tasks"][0]({"filter": "today & p1"}, ctx)
check(seen["url"].endswith("/rest/v2/tasks?filter=today+%26+p1") and seen["data"] is None, "query param encoded")
ct["todoist_add_task"][0]({"content": "milk", "priority": 2}, ctx)
check(json.loads(seen["data"]) == {"content": "milk", "priority": 2} and "Content-Type: application/json" in seen["headers"], "body sent as json")
for bad_args in ({"priority": 2}, {"content": 5}, {"content": "x", "priority": True}):
    try:
        ct["todoist_add_task"][0](bad_args, ctx); check(False, f"connector arg check {bad_args}")
    except Exception as e:
        check(type(e).__name__ == "ToolError", f"connector arg check {bad_args}")

# connector approve flow (vault check stubbed)
connectors.check_vault = lambda s: None
proposals.connectors.check_vault = lambda s: None
os.makedirs(PATHS.connector_proposals, exist_ok=True)
live = os.path.join(PATHS.connectors, "todoist.json")
try:
    json.dump(spec, open(os.path.join(PATHS.connector_proposals, "todoist.json"), "w"))
    check("todoist_close_task" not in reg.load_tools("harness", log=logs.append), "proposed connector isn't a tool yet")
    check("add_task" in proposals.handle_command("show connector todoist", PATHS), "owner can show connector")
    check("Installed connector" in proposals.handle_command("approve connector todoist", PATHS), "owner approves connector")
    check("todoist_close_task" in reg.load_tools("harness", log=logs.append), "approved connector becomes tools (no restart)")
    check("todoist_close_task" not in reg.load_tools("mcp", log=logs.append), "connector tools not on MCP surface")
finally:
    for p in (live, live + ".prev", os.path.join(PATHS.connector_proposals, "todoist.json")):
        if os.path.exists(p): os.remove(p)
    for d in (PATHS.connectors, PATHS.connector_proposals):
        try: os.rmdir(d)
        except OSError: pass

print(f"\nALL OK ({ok_count} checks); loader log: {logs}")
