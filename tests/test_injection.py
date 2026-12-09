"""The harness with everything injected: a fake model client, a ToolRegistry over a temp tools directory, and a temp
Paths. No network, no patched module globals, and nothing outside the temp dir is read or written.
Run: python3 -I tests/test_injection.py"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
import harness  # noqa: E402
import toolkit  # noqa: E402
from llm import LLMError  # noqa: E402
from tool_api import Paths  # noqa: E402

n = 0


def check(cond, what, got=""):
    global n
    assert cond, f"{what}: {str(got)[:300]}"
    n += 1


tmp = tempfile.mkdtemp(prefix="argus-test-")
tools_dir = os.path.join(tmp, "tools")
os.makedirs(tools_dir)
open(os.path.join(tools_dir, "shout.py"), "w").write('''
from tool_api import S, schema
def shout(args, ctx):
    return args["word"].upper() + "! (data dir: " + ctx.paths.data.split("/")[-2] + ")"
TOOLS = {"shout": (shout, "Shout a word.", schema({"word": S}, ["word"]))}
''')
paths = Paths(tmp, tools=tools_dir)
registry = toolkit.ToolRegistry(paths)


class FakeClient:
    """Stands in for llm.py: scripted answers, and a record of every call."""

    def __init__(self):
        self.chats, self.decides, self.route = [], [], "main"
        self.fail = False

    def models(self, cfg):
        return {"main": "M", "fast": "F", "decide": "D"}

    def decide(self, cfg, model, state, questions, **kw):
        self.decides.append((model, state))
        return {"route": {"type": "choice", "choice": self.route, "confidence": 0.99}}

    def chat(self, cfg, model, messages, tools=None, last_usage=None, **kw):
        self.chats.append({"model": model, "tools": sorted(t["function"]["name"] for t in tools or []), "messages": messages})
        if self.fail:
            raise LLMError("provider down")
        if last_usage is not None:
            last_usage.update(prompt_tokens=10, cost=0.001)
        last = messages[-1]
        if last["role"] == "user" and "shout" in last["content"]:
            return {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "shout", "arguments": json.dumps({"word": "hello"})}}]}
        if last["role"] == "tool":
            return {"role": "assistant", "content": "tool said: " + last["content"]}
        return {"role": "assistant", "content": "plain"}


def run(prompt, key, client, **kw):
    return harness.Harness(client=client, registry=registry, log=lambda m: None).run(
        prompt, key, {"max_turns": 4, "openrouter": {}}, **kw)


# --- a full turn: triage -> main model -> a tool from the injected registry -> answer -----------------------
c = FakeClient()
r = run("please shout something", "test:1", c)
check(r.ok and not r.silent and r.text == f"tool said: HELLO! (data dir: {os.path.basename(tmp)})", "tool from the temp tools dir ran", r)
check([m for m, _ in c.decides] == ["D"] and c.chats[0]["model"] == "M", "triage used the decide model, the turn the main model")
check(c.chats[0]["tools"] == ["shout"], "the model was offered only the injected registry's tools", c.chats[0]["tools"])
check(os.path.isfile(os.path.join(paths.sessions, "test_1.json")), "the session was saved under the temp Paths")
check(harness.Harness(registry=registry).load_session("test:1")["messages"][-1]["content"].startswith("tool said"), "history is readable back")
check(not os.path.exists(os.path.join(ROOT, "data", "sessions", "test_1.json")), "nothing leaked into the real data/sessions")

# --- routes ----------------------------------------------------------------------------------------------
c = FakeClient(); c.route = "ack"
r = run("thanks!", "test:2", c)
check(r.silent and not c.chats, "ack: silent, and no chat model was called")
c = FakeClient(); c.route = "fast"
run("hi there", "test:3", c)
check(c.chats[0]["model"] == "F", "fast route uses the fast model")

# --- peers get only the allowlist, scheduled turns skip triage ------------------------------------------------
c = FakeClient()
r = run("please shout", "a2a:peer:1", c)
check(not c.decides and c.chats[0]["tools"] == [], "a peer turn is not triaged and `shout` is not on the peer allowlist", c.chats[0]["tools"])
c = FakeClient()
run("go", "schedule:s1", c)
check(not c.decides, "a scheduled turn skips triage")

# --- failure: reported, not saved ----------------------------------------------------------------------------------
c = FakeClient(); c.fail = True
r = run("will fail", "test:4", c)
check(not r.ok and not r.silent and "error" in r.text, "a provider error is a failed Reply", r)
check(not os.path.exists(os.path.join(paths.sessions, "test_4.json")), "a failed turn saves no half-finished session")

# --- registries are per Paths -------------------------------------------------------------------------------------
check("shout" in registry.load_tools("harness", log=lambda m: None) and "bash" not in registry.load_tools("harness", log=lambda m: None),
      "the temp registry has its own tools only")
check("bash" in toolkit.registry().load_tools("harness", log=lambda m: None) and "shout" not in toolkit.registry().load_tools("harness", log=lambda m: None),
      "the project's registry is unaffected")
check(toolkit.registry(paths) is toolkit.registry(Paths(tmp, tools=tools_dir)), "same root, same shared registry")

# --- one conversation across channels: iMessage's turn sees the WhatsApp one, and is told he moved ------------------------
c = FakeClient()
run("remember the code word is plum", "whatsapp:me", c)
run("what was the code word?", "imessage:chat", c)
seen = c.chats[-1]["messages"]
check(any(m.get("content") == "remember the code word is plum" for m in seen), "the second channel sees the first one's history", seen)
check(any(m.get("content") == "[via imessage] what was the code word?" for m in seen), "and is told the channel changed", seen)
check(all("channel" not in m for m in seen), "bookkeeping never goes to the model")
os.remove(os.path.join(paths.sessions, "owner.json"))  # the next block starts empty

# --- Argus's own messages land in the conversation they were sent to ------------------------------------------------
hx = harness.Harness(client=FakeClient(), registry=registry, log=lambda m: None)
hx.record_outbound("whatsapp:me", "Flight dropped to $400. Book it?", "routine s2", when="Fri 09:00")
m = hx.load_session("whatsapp:me")["messages"]
check([x["role"] for x in m] == ["user", "assistant"] and m[1]["content"] == "[routine s2, Fri 09:00] Flight dropped to $400. Book it?",
      "into an empty conversation: a placeholder opener, then the message", m)
hx.save_session("whatsapp:me", {"messages": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}],
                                "summary": "", "prompt_tokens": 0})
hx.record_outbound("whatsapp:me", "check-in", "routine s3", when="Fri 10:00")
m = hx.load_session("whatsapp:me")["messages"]
check(len(m) == 2 and m[1]["content"] == "hello\n\n[routine s3, Fri 10:00] check-in", "after a plain reply: merged, roles keep alternating", m)
hx.save_session("whatsapp:me", {"messages": [{"role": "user", "content": "hi"}], "summary": "", "prompt_tokens": 0})
hx.record_outbound("whatsapp:me", "ping", "agent opencode", when="Fri 11:00")
check(hx.load_session("whatsapp:me")["messages"][-1] == {"role": "assistant", "content": "[agent opencode, Fri 11:00] ping"},
      "after a user message: its own assistant message")
hx.archive("a:b", [{"role": "user", "content": "x"}])
check(json.loads(open(os.path.join(paths.archive, "a_b.jsonl")).read())["message"] == {"role": "user", "content": "x"}, "archive writes jsonl")

# --- the turn timeout ignores time the Mac spent asleep, and still catches a turn that really is slow ------------------------------------
import time as _time  # noqa: E402


class Jumpy(FakeClient):
    """Moves a clock by 10000 s on its first call, as if the machine slept during the model request."""

    def __init__(self, jump):
        super().__init__()
        self.jump, self.jumped = jump, False

    def chat(self, *a, **kw):
        if not self.jumped:
            self.jumped = True
            self.jump()
        return super().chat(*a, **kw)


_wall, _mono, _off = _time.time, _time.monotonic, [0, 0]
try:
    _time.time, _time.monotonic = (lambda: _wall() + _off[0]), (lambda: _mono() + _off[1])
    r = harness.Harness(client=Jumpy(lambda: _off.__setitem__(0, 10000)), registry=registry, log=lambda m: None).run(
        "please shout something", "test:sleep1", {"max_turns": 4, "openrouter": {"triage": False}})
    check(r.ok and r.text.startswith("tool said"), "the wall clock jumping (sleep) is not a timeout", r)
    r = harness.Harness(client=Jumpy(lambda: _off.__setitem__(1, 10000)), registry=registry, log=lambda m: None).run(
        "please shout something", "test:sleep2", {"max_turns": 4, "openrouter": {"triage": False}})
    check(not r.ok and "timed out" in r.text, "a turn that really took too long still times out", r)
finally:
    _time.time, _time.monotonic = _wall, _mono

print(f"ALL OK ({n} checks)")
