"""Compaction: turns about an open job are folded into that job's digest, the rest into the rolling summary, unfinished
business becomes work items, nothing is written unless every model call worked, and a long task can be compacted between
model calls without losing its place. Temp directories and a fake model only. Run: python3 -I tests/test_compaction.py"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
import compaction  # noqa: E402
import harness  # noqa: E402
import settings  # noqa: E402
import toolkit  # noqa: E402
from llm import LLMError  # noqa: E402
from sessions import SessionStore  # noqa: E402
from tool_api import Paths  # noqa: E402
from work_store import WorkStore  # noqa: E402

n = 0


def check(cond, what, got=""):
    global n
    assert cond, f"{what}: {str(got)[:500]}"
    n += 1


def fresh():
    p = Paths(tempfile.mkdtemp(prefix="argus-test-"))
    os.makedirs(p.data)
    return p


class Model:
    """Answers the two compaction prompts, records them, and can be told to fail or to give a non-JSON summary."""

    def __init__(self):
        self.calls, self.fail_on, self.plain = [], None, False
        self.found = [{"title": "Call the dentist", "goal": "Book a cleaning", "context": "he said: next week, mornings"}]

    def models(self, cfg):
        return {"main": "M", "fast": "F", "decide": "D"}

    def chat(self, cfg, model, messages, tools=None, last_usage=None, **kw):
        system, user = messages[0]["content"], messages[-1]["content"]
        self.calls.append((system, user, kw.get("max_tokens")))
        if last_usage is not None:
            last_usage.update(prompt_tokens=10, cost=0.001)
        kind = "digest" if system.startswith("Summarise what has happened on this one job") else "summary"
        if self.fail_on == kind:
            raise LLMError("provider down")
        if kind == "digest":
            return {"role": "assistant", "content": "DIGEST: he wants a venue under $3k"}
        if self.plain:
            return {"role": "assistant", "content": "SUMMARY: he likes tea"}
        return {"role": "assistant", "content": json.dumps({"summary": "SUMMARY: he likes tea", "open_items": self.found})}


def convo(tag=None, extra=0):
    """Eight old turns: two tagged to the item, six not; then a recent one."""
    msgs = []
    for i in range(8):
        m = {"role": "user", "content": f"old question {i}"}
        if tag and i in (1, 4):
            m["work"] = [tag]
        msgs += [m, {"role": "assistant", "content": f"old answer {i}"}]
    return msgs + [{"role": "user", "content": "recent question"}, {"role": "assistant", "content": "recent answer"}]


LIM = dict(settings.context({}), context_tokens=1000, compact_at=0.5, keep_messages=2)

# --- the pieces ------------------------------------------------------------------------------------------------------
check(compaction.parse_summary('{"summary": "s", "open_items": [{"title": "t"}, {"nope": 1}]}') == ("s", [{"title": "t"}]), "json parsed")
check(compaction.parse_summary('```json\n{"summary": "s", "open_items": []}\n```') == ("s", []), "a code fence is fine")
check(compaction.parse_summary("just words") == ("just words", []), "not json: all of it is the summary, nothing flushed")
check(compaction.parse_summary('{"summary": 3}')[1] == [], "wrong shape: nothing flushed")
t = compaction.turns([{"role": "user", "content": "a", "work": ["w1"]}, {"role": "assistant", "content": "x"},
                      {"role": "tool", "content": "y"}, {"role": "user", "content": "b"}])
check(len(t) == 2 and t[0]["work"] == {"w1"} and len(t[0]["msgs"]) == 3 and t[1]["work"] == set(), "turns grouped by user message")
check(len(compaction.transcript([{"role": "tool", "content": "x" * 5000}])) < 500, "tool output is clipped hardest")

# --- a compaction: item turns to the item, the rest to the summary, unfinished business to new items ------------------------
p = fresh()
st = WorkStore(p)
w = st.add("Plan the offsite", goal="Book a venue for 12", context="under $3k, near a train, no Mondays", next_step="ask opencode")
st.update(w["id"], state={"quotes": 2})
sess = SessionStore(p, log=lambda m: None)
model = Model()
cx = compaction.Compactor(model, sess, p, log=lambda m: None)
s = {"messages": convo(w["id"]), "summary": "", "prompt_tokens": 900}
spend = []
dropped = cx.run(s, "whatsapp:me", {}, LIM, spend)
check(dropped == len(convo()) - 2 and [m["content"] for m in s["messages"]] == ["recent question", "recent answer"], "kept the newest two", s)
check(s["summary"] == "SUMMARY: he likes tea" and s["prompt_tokens"] == 0, "rolling summary set", s)
kinds = [c[0].split(".")[0][:40] for c in model.calls]
check(len(model.calls) == 2, "one call for the summary, one for the item", kinds)
summary_user = next(c[1] for c in model.calls if c[0].startswith("Summarise this conversation"))
digest_user = next(c[1] for c in model.calls if c[0].startswith("Summarise what has happened"))
check("old question 0" in summary_user and "old question 1" not in summary_user and "old question 4" not in summary_user,
      "the item's turns are not in the rolling summary", summary_user[:300])
check("old question 1" in digest_user and "old question 4" in digest_user and "old question 0" not in digest_user,
      "only the item's turns are in its digest", digest_user[:300])
check("Plan the offsite" in summary_user and "Jobs already open" in summary_user, "the summariser is told what is already open")
it = st.get(w["id"])
check(it["digest"] == "DIGEST: he wants a venue under $3k", "item digest written", it)
check(it["goal"] == "Book a venue for 12" and it["context"] == "under $3k, near a train, no Mondays" and it["state"] == {"quotes": 2}
      and it["next_step"] == "ask opencode", "goal, context, state and next step untouched")
check(len(it["log"]) == 2, "the digest adds no log line (created, state)", it["log"])
titles = [i["title"] for i in st.list()]
check("Call the dentist" in titles, "unfinished business became a work item", titles)
new = next(i for i in st.list() if i["title"] == "Call the dentist")
check(new["goal"] == "Book a cleaning" and "next week" in new["context"] and st.get(new["id"])["log"][0]["by"] == "compaction",
      "with his words, and a log line saying where it came from", st.get(new["id"]))
arch = [json.loads(line)["message"]["content"] for line in open(os.path.join(p.archive, "owner.jsonl"))]
check(len(arch) == dropped and "old question 1" in arch and "recent question" not in arch, "dropped messages archived verbatim")
check(all(c.get("model") == "F" for c in spend) and len(spend) == 2, "both calls recorded as spend", spend)
check(model.calls[0][2] == LIM["summary_tokens"] and model.calls[1][2] == LIM["item_thread_tokens"], "each call limited to its layer's size", model.calls)

# the pinned prompt now shows the digest, in full, with the goal
pin, full = st.pinned(100000)
check(full == 2 and "Earlier: DIGEST: he wants a venue under $3k" in pin and "Goal: Book a venue for 12" in pin, "digest shown with the pinned item", pin)

# a second compaction folds into the digest it already has, and does not create the same item twice
s = {"messages": convo(w["id"]), "summary": "SUMMARY: he likes tea", "prompt_tokens": 900}
cx.run(s, "whatsapp:me", {}, LIM, [])
check([i["title"] for i in st.list()].count("Call the dentist") == 1, "an item already open is not created again")
check("Digest so far:\nDIGEST: he wants a venue under $3k" in model.calls[-1][1], "the next digest builds on the last one", model.calls[-1][1][:200])

# --- not needed, or too short ----------------------------------------------------------------------------------------------
s = {"messages": convo(), "summary": "", "prompt_tokens": 10}
before = len(model.calls)
check(cx.run(s, "whatsapp:me", {}, LIM, []) == 0 and len(model.calls) == before and len(s["messages"]) == len(convo()), "under budget: nothing happens")
s = {"messages": [{"role": "user", "content": "only"}, {"role": "assistant", "content": "one"}], "summary": "", "prompt_tokens": 900}
check(cx.run(s, "whatsapp:me", {}, LIM, []) == 0, "nothing older than what is kept: nothing happens")

# --- a failure changes nothing --------------------------------------------------------------------------------------------
for failing in ("summary", "digest"):
    p2 = fresh()
    st2 = WorkStore(p2)
    w2 = st2.add("Plan", goal="g")
    m2 = Model()
    m2.fail_on = failing
    cx2 = compaction.Compactor(m2, SessionStore(p2, log=lambda m: None), p2, log=lambda m: None)
    s = {"messages": convo(w2["id"]), "summary": "old", "prompt_tokens": 900}
    check(cx2.run(s, "whatsapp:me", {}, LIM, []) == 0, f"{failing} call failed: nothing dropped")
    check(len(s["messages"]) == len(convo()) and s["summary"] == "old" and s["prompt_tokens"] == 900, "session untouched", s["summary"])
    check(not os.path.exists(p2.archive) and "digest" not in st2.get(w2["id"]) and len(st2.list()) == 1,
          "no archive, no digest, no new items", st2.list())

# --- a summary that is not JSON still works (and flushes nothing); a long one is held to its limit -------------------------
p3 = fresh()
m3 = Model()
m3.plain = True
cx3 = compaction.Compactor(m3, SessionStore(p3, log=lambda m: None), p3, log=lambda m: None)
s = {"messages": convo(), "summary": "", "prompt_tokens": 900}
cx3.run(s, "whatsapp:me", {}, LIM, [])
check(s["summary"] == "SUMMARY: he likes tea" and WorkStore(p3).list() == [], "plain-text summary accepted")
m3.plain = False
m3.found = [{"title": f"thing {i}"} for i in range(9)]
s = {"messages": convo(), "summary": "", "prompt_tokens": 900}
cx3.run(s, "whatsapp:me", {}, LIM, [])
check(len(WorkStore(p3).list()) == compaction.MAX_NEW_ITEMS, "at most a few new items per compaction", len(WorkStore(p3).list()))
big = Model()
big.calls = []
orig = big.chat
big.chat = lambda *a, **kw: {"role": "assistant", "content": json.dumps({"summary": "x" * 50000, "open_items": []})}
cx4 = compaction.Compactor(big, SessionStore(p3, log=lambda m: None), p3, log=lambda m: None)
s = {"messages": convo(), "summary": "", "prompt_tokens": 900}
cx4.run(s, "whatsapp:me", {}, dict(LIM, summary_tokens=100), [])
check(len(s["summary"]) == 400, "an over-long summary is cut to its limit", len(s["summary"]))

# --- mid-turn: a task that outgrows the budget is compacted between model calls and still finishes ----------------------------
tmp = tempfile.mkdtemp(prefix="argus-test-")
tools_dir = os.path.join(tmp, "tools")
os.makedirs(tools_dir)
open(os.path.join(tools_dir, "step.py"), "w").write('''
from tool_api import S, schema
def step(args, ctx):
    return "step " + args["n"] + " done"
TOOLS = {"step": (step, "Do one step.", schema({"n": S}, ["n"]))}
''')
p5 = Paths(tmp, tools=tools_dir)
os.makedirs(p5.data)
reg = toolkit.ToolRegistry(p5)
wk = WorkStore(p5).add("Plan the offsite", goal="Book a venue for 12", context="under $3k, no Mondays")


class Long(Model):
    """Does five tool steps, reporting a prompt that grows past the budget after the second; then answers."""

    def __init__(self):
        super().__init__()
        self.turn_calls, self.systems = 0, []

    def chat(self, cfg, model, messages, tools=None, last_usage=None, **kw):
        if not tools:
            return super().chat(cfg, model, messages, tools, last_usage, **kw)
        self.turn_calls += 1
        self.systems.append((messages[0]["content"], len(messages)))
        if last_usage is not None:
            last_usage.update(prompt_tokens=100 * self.turn_calls, cost=0.001)
        if self.turn_calls <= 5:
            return {"role": "assistant", "content": None, "tool_calls": [
                {"id": f"c{self.turn_calls}", "type": "function", "function": {"name": "step", "arguments": json.dumps({"n": str(self.turn_calls)})}}]}
        return {"role": "assistant", "content": "all five steps done"}


lm = Long()
hx = harness.Harness(client=lm, registry=reg, log=lambda m: None)
old = [m for i in range(10) for m in ({"role": "user", "content": f"older {i}"}, {"role": "assistant", "content": f"reply {i}"})]
hx.save_session("whatsapp:me", {"messages": old, "summary": "", "prompt_tokens": 0})
cfg = {"max_turns": 8, "context": {"context_tokens": 400, "compact_at": 0.5, "keep_messages": 4}, "openrouter": {"triage": False}}
r = hx.run("do the five steps for the offsite", "whatsapp:me", cfg)
check(r.ok and r.text == "all five steps done", "the task finished after being compacted mid-way", r)
check(len([c for c in lm.calls if c[0].startswith("Summarise")]) == 1, "compaction ran once, during the turn", [c[0][:30] for c in lm.calls])
sizes = [sz for _, sz in lm.systems]
check(sizes[2] < sizes[1] and sizes[3:] == [sizes[2] + 2, sizes[2] + 4, sizes[2] + 6], "the history shrank before the third call, then grew by this turn's steps", sizes)
check(all("Goal: Book a venue for 12" in sysm and "under $3k, no Mondays" in sysm for sysm, _ in lm.systems),
      "the open task's goal and context were in every call, before and after", lm.systems[-1][0][-300:])
final = hx.load_session("whatsapp:me")
check(final["messages"][-1]["content"] == "all five steps done" and any("do the five steps" in str(m.get("content")) for m in final["messages"]),
      "this turn's own messages survived", [m["role"] for m in final["messages"]])
check(sum(1 for m in final["messages"] if m["role"] == "tool") == 5, "all five of its tool results are intact")
check(final["summary"] and os.path.exists(os.path.join(p5.archive, "owner.jsonl")), "older messages were summarised and archived")

# an error after a mid-turn compaction does not undo it, nor keep the half-finished turn
class Dies(Long):
    def chat(self, cfg, model, messages, tools=None, last_usage=None, **kw):
        if tools and self.turn_calls >= 3:
            raise LLMError("provider down")
        return super().chat(cfg, model, messages, tools, last_usage, **kw)


p6 = Paths(tempfile.mkdtemp(prefix="argus-test-"), tools=tools_dir)
os.makedirs(p6.data)
hx2 = harness.Harness(client=Dies(), registry=toolkit.ToolRegistry(p6), log=lambda m: None)
hx2.save_session("whatsapp:me", {"messages": old, "summary": "", "prompt_tokens": 0})
r = hx2.run("do the five steps", "whatsapp:me", cfg)
after = hx2.load_session("whatsapp:me")
check(not r.ok and not any("do the five steps" in str(m.get("content")) for m in after["messages"]), "a failed turn is not kept", r)
check(after["summary"] and len(after["messages"]) < len(old), "but the compaction that already happened is", len(after["messages"]))

print(f"ALL OK ({n} checks)")
