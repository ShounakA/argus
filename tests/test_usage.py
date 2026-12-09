"""Usage recording and the report: what each model call cost, which work item it belongs to, and how that is sliced.
Fake model client, temp directories. Run: python3 -I tests/test_usage.py"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import harness  # noqa: E402
import toolkit  # noqa: E402
import usage  # noqa: E402
from llm import LLMError  # noqa: E402
from tool_api import Paths  # noqa: E402
from usage import UsageLog, call_record, group, parse_since, render, select, touched_work  # noqa: E402
from work_store import WorkStore  # noqa: E402

n = 0


def check(cond, what, got=""):
    global n
    assert cond, f"{what}: {str(got)[:400]}"
    n += 1


def fresh(tools=None):
    p = Paths(tempfile.mkdtemp(prefix="argus-test-"), tools=tools)
    os.makedirs(p.data)
    return p


# --- reading the provider's numbers ----------------------------------------------------------------------------------
r = call_record("turn", "m", {"prompt_tokens": 100, "completion_tokens": 5, "cost": 0.002,
                              "prompt_tokens_details": {"cached_tokens": 80}})
check(r == {"purpose": "turn", "model": "m", "prompt_tokens": 100, "completion_tokens": 5, "cached": 80, "cost": 0.002}, "call_record", r)
check(call_record("triage", "m", {})["cost"] is None and call_record("triage", "m", None)["cost"] is None, "no cost reported is None, not 0")
check(call_record("turn", "m", {"cost": True})["cost"] is None, "a bool is not a cost")

# --- which work items a tool call was about ---------------------------------------------------------------------------
check(touched_work("work_update", '{"id": "w3", "status": "done"}', "{}") == {"w3"}, "work_* by id")
check(touched_work("work_get", '{"id": "nope"}', "{}") == set(), "an id that isn't one is ignored")
check(touched_work("work_add", '{"title": "x"}', '{"id": "w7", "title": "x", "status": "open"}') == {"w7"}, "work_add: the new item")
check(touched_work("remind_me", '{"text": "x"}', '{"work": "w2", "schedule": "s2"}') == {"w2"}, "remind_me: its item")
check(touched_work("schedule_add", '{"prompt": "p", "work": "w4"}', '{"id": "s9", "work": "w4"}') == {"w4"}, "a follow-up for an item")
check(touched_work("schedule_add", '{"prompt": "p"}', '{"id": "s9", "work": "w8", "closes": true}') == {"w8"}, "schedule_add: the item it made")
check(touched_work("work_add", "{}", "error: 'title' is required") == set(), "an error result attributes nothing")
check(touched_work("bash", '{"command": "echo w3"}', "w3") == set() and touched_work("work_list", "{bad", "") == set(), "other tools and bad JSON")

# --- a full turn through the harness ------------------------------------------------------------------------------------


class Client:
    """Scripted: triage says main; the turn adds a work item and then answers. Reports usage like OpenRouter does."""

    def __init__(self, fail_on=None):
        self.script, self.fail_on, self.calls = [], fail_on, 0

    def models(self, cfg):
        return {"main": "M", "fast": "F", "decide": "D"}

    def decide(self, cfg, model, state, questions, last_usage=None, **kw):
        if last_usage is not None:
            last_usage.update(prompt_tokens=50, cost=0.0002)
        return {"route": {"type": "choice", "choice": "main", "confidence": 0.99}}

    def chat(self, cfg, model, messages, tools=None, last_usage=None, **kw):
        self.calls += 1
        if self.fail_on == self.calls:
            raise LLMError("provider down")
        if last_usage is not None:
            last_usage.update(prompt_tokens=1000, completion_tokens=20, cost=0.001,
                              prompt_tokens_details={"cached_tokens": 900})
        if messages[-1]["role"] == "tool":
            return {"role": "assistant", "content": "tracked"}
        return {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "work_add", "arguments": json.dumps({"title": "Find a venue"})}}]}


p = fresh()
hx = harness.Harness(client=Client(), registry=toolkit.ToolRegistry(p), log=lambda m: None)
out = hx.run("track a venue search for me", "whatsapp:me", {"max_turns": 4, "openrouter": {}})
rows = UsageLog(p).read()
check(out.text == "tracked" and [r["purpose"] for r in rows] == ["triage", "turn", "turn"], "triage and both model calls recorded", rows)
check(all(r["work"] == ["w1"] and r["session"] == "whatsapp:me" for r in rows) and len({r["turn"] for r in rows}) == 1,
      "all attributed to the item the turn created, one turn id", rows)
check(rows[1]["cost"] == 0.001 and rows[1]["cached"] == 900 and rows[0]["model"] == "D" and rows[1]["model"] == "M",
      "numbers and models are right", rows[1])
check(UsageLog(p).spent("w1") == (3, 0.0022), "spent() for the item", UsageLog(p).spent("w1"))

# a turn that touches no item is unattributed; an error still records what was spent
p2 = fresh()
hx2 = harness.Harness(client=Client(fail_on=1), registry=toolkit.ToolRegistry(p2), log=lambda m: None)
out = hx2.run("hello there", "whatsapp:me", {"max_turns": 4, "openrouter": {}})
rows2 = UsageLog(p2).read()
check(not out.ok and [r["purpose"] for r in rows2] == ["triage"] and rows2[0]["work"] == [], "a failed turn still records the triage spend", rows2)

# a routine's run is attributed exactly, from its schedule entry
p3 = fresh()
item = WorkStore(p3).add("Watch TAP fares")
json.dump([{"id": "s4", "when": "09:00 daily", "prompt": "check", "chat": "whatsapp", "work": item["id"], "closes": True}],
          open(p3.schedule, "w"))


class Plain(Client):
    def chat(self, cfg, model, messages, tools=None, last_usage=None, **kw):
        if last_usage is not None:
            last_usage.update(prompt_tokens=500, cost=0.0005)
        return {"role": "assistant", "content": "$410"}


harness.Harness(client=Plain(), registry=toolkit.ToolRegistry(p3), log=lambda m: None).run(
    "check", "schedule:s4", {"max_turns": 3, "openrouter": {}})
rows3 = UsageLog(p3).read()
check([r["purpose"] for r in rows3] == ["turn"] and rows3[0]["work"] == [item["id"]], "routine run: exact item, no triage", rows3)

# a tool can report a model call it made (web_search does), and it lands in the same turn
tools_dir = tempfile.mkdtemp()
open(os.path.join(tools_dir, "searchy.py"), "w").write('''
from tool_api import S, schema
def searchy(args, ctx):
    ctx.usage({"purpose": "web_search", "model": "F", "prompt_tokens": 7, "completion_tokens": 1, "cached": None, "cost": 0.0003})
    return "found"
TOOLS = {"searchy": (searchy, "Search.", schema({}))}
''')
p4 = fresh(tools_dir)


class Searcher(Plain):
    def chat(self, cfg, model, messages, tools=None, last_usage=None, **kw):
        if last_usage is not None:
            last_usage.update(prompt_tokens=10, cost=0.001)
        if messages[-1]["role"] == "tool":
            return {"role": "assistant", "content": "done"}
        return {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "searchy", "arguments": "{}"}}]}


harness.Harness(client=Searcher(), registry=toolkit.ToolRegistry(p4), log=lambda m: None).run(
    "look it up", "whatsapp:me", {"max_turns": 4, "openrouter": {}})
check(sorted(r["purpose"] for r in UsageLog(p4).read()) == ["triage", "turn", "turn", "web_search"], "a tool's own spend is recorded in the turn")

# --- the report ----------------------------------------------------------------------------------------------------------
rows = [
    {"t": "2026-12-03T10:00:00", "session": "whatsapp:me", "work": ["w1"], "purpose": "turn", "model": "M", "prompt_tokens": 1000, "cached": 900, "cost": 0.010},
    {"t": "2026-12-03T10:00:01", "session": "whatsapp:me", "work": ["w1", "w2"], "purpose": "turn", "model": "M", "prompt_tokens": 1000, "cached": 0, "cost": 0.004},
    {"t": "2026-12-04T09:00:00", "session": "schedule:s2", "work": ["w2"], "purpose": "turn", "model": "F", "prompt_tokens": 500, "cached": 0, "cost": 0.001},
    {"t": "2026-12-04T09:00:02", "session": "whatsapp:me", "work": [], "purpose": "triage", "model": "D", "prompt_tokens": 50, "cached": None, "cost": None},
]
g = group(rows, "work", {"w1": "Venue", "w2": "Fares"})
check(round(g["w1  Venue"]["cost"], 6) == 0.012 and round(g["w2  Fares"]["cost"], 6) == 0.003, "a shared turn is split evenly", g)
check("(unattributed)" in g and g["(unattributed)"]["unpriced"] == 1, "unattributed calls are grouped, unpriced ones counted")
check(round(sum(a["cost"] for a in g.values()), 6) == 0.015, "splitting never changes the total")
check(sorted(group(rows, "day")) == ["2026-12-03", "2026-12-04"] and group(rows, "purpose")["triage"]["calls"] == 1, "by day and by purpose")
check([r["work"] for r in select(rows, work="w2")] == [["w1", "w2"], ["w2"]], "--work")
check(len(select(rows, session="schedule:*")) == 1 and len(select(rows, since="2026-12-04")) == 2
      and len(select(rows, model="M")) == 2 and len(select(rows, purpose="triage")) == 1, "session glob, since, model, purpose")
text = render(group(rows, "work", {"w1": "Venue", "w2": "Fares"}), "work")
check("w1  Venue" in text and "$0.0150" in text and "no cost from the provider" in text and "60%" in text, "rendered table", text)
check(parse_since("7d", now=1_000_000_000)[:4] == "2001" and parse_since("2026-12-01") == "2026-12-01" and parse_since(None) is None, "parse_since")
try:
    parse_since("last week")
    check(False, "bad --since is refused")
except SystemExit:
    check(True, "bad --since is refused")

# --- work_get shows what an item has cost -----------------------------------------------------------------------------------
import work as work_tools  # noqa: E402
from tool_api import Ctx  # noqa: E402
got = work_tools.work_get({"id": "w1"}, Ctx({}, "whatsapp:me", paths=p))
check(got["spent"] == {"model_calls": 3, "cost_usd": 0.0022}, "work_get reports spend", got.get("spent"))
p5 = fresh()
WorkStore(p5).add("Never ran")
check("spent" not in work_tools.work_get({"id": "w1"}, Ctx({}, "x", paths=p5)), "no spend, no field")
check(work_tools.work_get({"id": item["id"]}, Ctx({}, "x", paths=p3))["spent"]["model_calls"] == 1, "a routine's item shows its run")

print(f"ALL OK ({n} checks)")
