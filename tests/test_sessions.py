"""One conversation for the owner: every channel shares it, messages carry their channel, old per-chat files are folded in,
routines and agents keep their own. Run: python3 -I tests/test_sessions.py"""
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
import sessions as S  # noqa: E402
from tool_api import Paths  # noqa: E402

n = 0


def check(cond, what, *detail):
    global n
    n += 1
    assert cond, (what,) + detail


paths = Paths(tempfile.mkdtemp(prefix="argus-sessions-"))
store = S.SessionStore(paths, log=lambda m: None)

# which key is kept where
check(S.storage_key("whatsapp:123@lid") == "owner" and S.storage_key("imessage:5") == "owner"
      and S.storage_key("cli:test") == "owner" and S.storage_key("owner") == "owner", "owner channels share one session")
check(S.storage_key("schedule:s2") == "schedule:s2" and S.storage_key("a2a:opencode:c1") == "a2a:opencode:c1"
      and S.storage_key("test:a") == "test:a", "routines, agents and other keys keep their own")
check(S.channel_of("whatsapp:1") == "whatsapp" and S.channel_of("schedule:s1") == "", "channel_of")

# two channels, one file
a = store.load("whatsapp:me")
a["messages"] += [{"role": "user", "content": "from whatsapp", "channel": "whatsapp"}, {"role": "assistant", "content": "ok"}]
store.save("whatsapp:me", a)
b = store.load("imessage:chat9")
check([m["content"] for m in b["messages"]] == ["from whatsapp", "ok"], "iMessage sees what was said on WhatsApp", b)
check(os.listdir(paths.sessions) == ["owner.json"], "one file", os.listdir(paths.sessions))
store.save("schedule:s2", {"messages": [{"role": "user", "content": "x"}], "summary": "", "prompt_tokens": 0})
check(store.load("schedule:s2")["messages"][0]["content"] == "x" and len(store.load("whatsapp:me")["messages"]) == 2,
      "a routine's session is separate")

# what the model sees: no bookkeeping keys, and a mark only when the channel changes
msgs = [{"role": "user", "content": "one", "channel": "whatsapp"}, {"role": "assistant", "content": "r1"},
        {"role": "user", "content": "two", "channel": "whatsapp"}, {"role": "assistant", "content": "r2"},
        {"role": "user", "content": "three", "channel": "imessage"}, {"role": "assistant", "content": "r3"},
        {"role": "user", "content": "four", "channel": "imessage"}, {"role": "user", "content": "five"}]
w = S.wire(msgs)
check(all("channel" not in m for m in w), "channel never reaches the model", w)
check([m["content"] for m in w if m["role"] == "user"] == ["one", "two", "[via imessage] three", "four", "five"],
      "marked only where the channel changed", w)
check("channel" in msgs[0], "wire does not change the stored messages")

# migration of per-chat files from before
paths2 = Paths(tempfile.mkdtemp(prefix="argus-sessions-"))
os.makedirs(paths2.sessions)
def put(name, msgs, summary, age):
    p = os.path.join(paths2.sessions, name)
    json.dump({"messages": msgs, "summary": summary, "prompt_tokens": 5}, open(p, "w"))
    t = time.time() - age
    os.utime(p, (t, t))
put("whatsapp_111@lid.json", [{"role": "user", "content": "w1"}, {"role": "assistant", "content": "a1"}], "wa summary", 300)
put("imessage_chat.json", [{"role": "user", "content": "i1"}, {"role": "assistant", "content": "a2"}], "im summary", 100)
put("schedule_s1.json", [{"role": "user", "content": "keep"}], "", 50)
st2 = S.SessionStore(paths2, log=lambda m: None)
o = st2.load("whatsapp:anything")
check([m["content"] for m in o["messages"]] == ["w1", "a1", "i1", "a2"], "oldest first", o)
check([m.get("channel") for m in o["messages"] if m["role"] == "user"] == ["whatsapp", "imessage"], "channels recovered", o)
check(o["summary"] == "wa summary\n\nim summary", "summaries joined", o)
left = sorted(os.listdir(paths2.sessions))
check(left == ["imessage_chat.json.migrated", "owner.json", "schedule_s1.json", "whatsapp_111@lid.json.migrated"],
      "old files kept as .migrated, routine sessions untouched", left)
st2.save("whatsapp:x", dict(o, messages=o["messages"] + [{"role": "user", "content": "new"}]))
check(len(S.SessionStore(paths2, log=lambda m: None).load("imessage:z")["messages"]) == 5, "migration runs once, not again")
check(S.SessionStore(Paths(tempfile.mkdtemp()), log=lambda m: None).load("whatsapp:q")["messages"] == [], "nothing to migrate: empty")

# outbound notes and the archive land in the owner conversation
store.record_outbound("whatsapp:me", "ping", "routine s1", when="Fri 09:00")
check(store.load("imessage:c")["messages"][-1]["content"].endswith("[routine s1, Fri 09:00] ping"), "outbound goes to the one conversation")
store.archive("whatsapp:me", [{"role": "user", "content": "gone"}])
check(os.listdir(paths.archive) == ["owner.jsonl"], "archive is one file for the owner", os.listdir(paths.archive))
store.delete("a2a:p:1")

print(f"ALL OK ({n} checks)")
