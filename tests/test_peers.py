"""Peer trust tiers: a trusted peer is one of your own agents (shares your conversation, gets a few more tools); anything
else is untrusted (its own thread, titles only). Neither tier is you. Temp directories and a fake model only.
Run: python3 -I tests/test_peers.py"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
import daemon  # noqa: E402
import harness  # noqa: E402
import settings  # noqa: E402
import toolkit  # noqa: E402
from reply import Reply  # noqa: E402
from sessions import SessionStore, peer_of, storage_key  # noqa: E402
from tool_api import Paths  # noqa: E402
from work_store import WorkStore  # noqa: E402

n = 0


def check(cond, what, got=""):
    global n
    assert cond, f"{what}: {str(got)[:500]}"
    n += 1


CFG = {"max_turns": 4, "openrouter": {"triage": False},
       "a2a": {"enabled": True, "peers": {"opencode": {"trust": "trusted"}, "stranger": {"trust": "untrusted"}, "bare": {},
                                          "typo": {"trust": "Trusted"}}}}

# --- who is trusted: only what config says, exactly ----------------------------------------------------------------------
check(settings.peer_trust(CFG, "opencode") == "trusted", "listed as trusted")
check(all(settings.peer_trust(CFG, x) == "untrusted" for x in ("stranger", "bare", "typo", "nobody", "")), "everything else is not")
check(settings.peer_trust({}, "opencode") == "untrusted" and settings.peer_trust({"a2a": {"peers": None}}, "x") == "untrusted", "no config: untrusted")
check(settings.trusted_peers(CFG) == frozenset({"opencode"}), "the trusted set")
check(settings.unknown_keys({"a2a": {"trusted_tools": [], "untrusted_tools": []}}) == [], "the new keys are known")

# --- where each is kept ---------------------------------------------------------------------------------------------------
check(peer_of("a2a:opencode:c1") == "opencode" and peer_of("a2a:x") == "x" and peer_of("whatsapp:1") == "" and peer_of("a2a") == "", "peer_of")
check(storage_key("a2a:opencode:c1", {"opencode"}) == "owner" and storage_key("a2a:opencode:c1") == "a2a:opencode:c1"
      and storage_key("a2a:stranger:c1", {"opencode"}) == "a2a:stranger:c1", "only a trusted peer shares the owner's session")
check(storage_key("a2a:opencode-evil:c1", {"opencode"}) == "a2a:opencode-evil:c1", "a name that merely starts the same is not trusted")

# --- tools ----------------------------------------------------------------------------------------------------------------
tools = toolkit.ToolRegistry(Paths(tempfile.mkdtemp(prefix="argus-test-"))).load_tools("harness", lambda m: None)
untrusted, trusted = set(harness.peer_tools(tools, {})), set(harness.peer_tools(tools, {}, "trusted"))
check(untrusted == set(harness.DEFAULT_PEER_TOOLS) & set(tools), "untrusted: the read-only defaults")
extra = trusted - untrusted
check(extra == {"memory_search", "work_get", "work_add", "work_note"}, "trusted: those, plus search, work_get and handing results back", extra)
NEVER = {"bash", "write", "edit", "read", "a2a_send", "remind_me", "schedule_add", "schedule_update", "schedule_cancel", "work_update",
         "note_append", "browser_open", "vault_request", "vault_add_login", "vault_list", "gmail_read", "send_message"}
check(not (NEVER & set(tools) & (trusted | untrusted)), "neither tier gets the shell, vault, browser, files, scheduling or messaging",
      NEVER & (trusted | untrusted))
check(set(harness.peer_tools(tools, {"a2a": {"peer_tools": ["current_time"]}})) == {"current_time"}
      and "work_get" in harness.peer_tools(tools, {"a2a": {"peer_tools": ["current_time"]}}, "trusted"), "the old peer_tools setting is the untrusted list")
check(set(harness.peer_tools(tools, {"a2a": {"untrusted_tools": ["note_read"], "peer_tools": ["current_time"]}})) == {"note_read"}
      and set(harness.peer_tools(tools, {"a2a": {"trusted_tools": ["work_list"]}}, "trusted")) == {"work_list"}, "each list is configurable")


# --- turns ------------------------------------------------------------------------------------------------------------------
class Fake:
    def __init__(self):
        self.chats = []

    def models(self, cfg):
        return {"main": "M", "fast": "F", "decide": "D"}

    def chat(self, cfg, model, messages, tools=None, last_usage=None, **kw):
        self.chats.append({"system": messages[0]["content"], "messages": messages[1:], "tools": sorted(t["function"]["name"] for t in tools or [])})
        if last_usage is not None:
            last_usage.update(prompt_tokens=10, cost=0.001)
        last = messages[-1]
        if last["role"] == "user" and "RECORD" in last["content"] and tools:
            return {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {
                "name": "work_add", "arguments": json.dumps({"title": "Venue shortlist", "goal": "three halls near a train"})}}]}
        return {"role": "assistant", "content": "ok"}


tmp = tempfile.mkdtemp(prefix="argus-test-")
paths = Paths(tmp)
os.makedirs(paths.data)
work = WorkStore(paths)
work.add("Plan the offsite", goal="PRIVATE-GOAL book the lodge", context="PRIVATE-CONTEXT budget is $3k, not for sharing")
fake = Fake()
hx = harness.Harness(client=fake, registry=toolkit.ToolRegistry(paths), log=lambda m: None)
hx.run("my code word is plum", "whatsapp:me", CFG)
owner_files = lambda: sorted(os.listdir(paths.sessions))  # noqa: E731
check(owner_files() == ["owner.json"], "the owner's conversation", owner_files())

# an untrusted peer: its own thread, titles only, nothing of the owner's
fake.chats.clear()
r = hx.run("hello, what is on?", "a2a:stranger:c1", CFG)
c = fake.chats[-1]
check(r.ok and owner_files() == ["a2a_stranger_c1.json", "owner.json"], "its own session file", owner_files())
check("Plan the offsite" in c["system"] and "PRIVATE-GOAL" not in c["system"] and "PRIVATE-CONTEXT" not in c["system"],
      "it is told a job exists, not what it is for", c["system"][-400:])
check(not any("plum" in str(m.get("content")) for m in c["messages"]), "it never sees the owner's conversation", c["messages"])
check("work_get" not in c["tools"] and "memory_search" not in c["tools"] and "work_add" not in c["tools"], "and has the small tool set", c["tools"])
check(len(SessionStore(paths).load("whatsapp:me")["messages"]) == 2, "the owner's conversation is unchanged by it")

# a trusted peer: your one conversation, the whole picture, a few more tools, and it writes back as itself
fake.chats.clear()
r = hx.run("how is the offsite going? RECORD a shortlist", "a2a:opencode:c9", CFG)
c = fake.chats[0]
check(r.ok and owner_files() == ["a2a_stranger_c1.json", "owner.json"], "no session of its own", owner_files())
check("PRIVATE-GOAL" in c["system"] and "PRIVATE-CONTEXT" in c["system"], "it is shown the open jobs in full", c["system"][-300:])
check(any("plum" in str(m.get("content")) for m in c["messages"]), "it is in the owner's conversation", c["messages"])
check({"work_get", "work_add", "work_note", "memory_search"} <= set(c["tools"]) and "bash" not in c["tools"] and "a2a_send" not in c["tools"],
      "trusted tools only", c["tools"])
owner = SessionStore(paths, log=lambda m: None)
owner.trusted = settings.trusted_peers(CFG)
msgs = owner.load("whatsapp:me")["messages"]
mine = [m for m in msgs if m.get("channel") == "agent opencode"]
check(len(mine) == 1 and "RECORD a shortlist" in mine[0]["content"], "its message is in the one timeline, tagged with where it came from", msgs)
made = next(i for i in work.list() if i["title"] == "Venue shortlist")
check(work.get(made["id"])["log"][0]["by"] == "agent opencode", "the job it added is attributed to it", work.get(made["id"])["log"])
fake.chats.clear()
hx.run("what did I say my code word was?", "whatsapp:me", CFG)
seen = fake.chats[-1]["messages"]
check(any("RECORD a shortlist" in str(m.get("content")) for m in seen), "and the owner's next turn sees what the agent said", seen)

# one-off messages from a trusted peer must not delete the owner's conversation
hx.sessions.trusted = settings.trusted_peers(CFG)
hx.delete_session("a2a:opencode:ctx")
check(os.path.exists(os.path.join(paths.sessions, "owner.json")), "deleting a trusted peer's one-off session leaves the owner's conversation")
hx.delete_session("a2a:stranger:c1")
check(not os.path.exists(os.path.join(paths.sessions, "a2a_stranger_c1.json")), "an untrusted peer's one-off session is deleted")
hx.delete_session("whatsapp:me")
check(os.path.exists(os.path.join(paths.sessions, "owner.json")), "the owner's conversation is never deleted this way")

# --- the daemon: framing, one-off handling, no duplicate note --------------------------------------------------------------
from a2a_store import A2AStore  # noqa: E402
dpaths = Paths(tempfile.mkdtemp(prefix="argus-test-"))
os.makedirs(dpaths.data)
prompts, notes = [], []
d = daemon.Daemon(dpaths, channels={}, run_turn=lambda p, k: Reply.of(prompts.append((p, k)) or "done"))
d.notify_owner = lambda text, source="note": notes.append((text, source)) or True
d.config = {"a2a": {"enabled": True, "notify_owner": True, "peers": {"opencode": {"trust": "trusted"}, "stranger": {}}}}
store = A2AStore(dpaths)
store.create("opencode", "status of the offsite?")
store.create("stranger", "hello")
d.poll_a2a()
by_key = {k.split(":")[1]: p for p, k in prompts}
check("the owner's own agents" in by_key["opencode"] and "cannot approve anything" in by_key["opencode"] and by_key["opencode"].endswith("status of the offsite?"),
      "trusted framing: his own agent, still not him", by_key["opencode"][:200])
check("untrusted data" in by_key["stranger"] and "own agents" not in by_key["stranger"], "untrusted framing is unchanged", by_key["stranger"][:200])
check({s for _, s in notes} == {None, "agent stranger"}, "a trusted peer's exchange is not noted twice; an untrusted one is", notes)

print(f"ALL OK ({n} checks)")
