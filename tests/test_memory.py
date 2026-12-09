"""memory_search: keyword search over the archive, work items and notes; kept current without an indexing step; safe against
odd queries. Temp directories only. Run: python3 -I tests/test_memory.py"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import harness  # noqa: E402
import memory as memory_tool  # noqa: E402  (tools/memory.py)
import policy  # noqa: E402
from recall import Memory  # noqa: E402
from sessions import SessionStore  # noqa: E402
from tool_api import Ctx, Paths, ToolError  # noqa: E402
from work_store import WorkStore  # noqa: E402

n = 0


def check(cond, what, got=""):
    global n
    assert cond, f"{what}: {str(got)[:500]}"
    n += 1


p = Paths(tempfile.mkdtemp(prefix="argus-test-"))
os.makedirs(p.data)
mem = Memory(p)
sess = SessionStore(p, log=lambda m: None)
check(mem.search("anything") == [], "nothing set aside yet: no results, no error")

# archived conversation
sess.archive("whatsapp:me", [{"role": "user", "content": "the dentist is Dr Okafor on Bloor Street"},
                             {"role": "assistant", "content": "Noted: Dr Okafor, Bloor Street."},
                             {"role": "tool", "content": "dentist dentist dentist (a tool result, not searched)"},
                             {"role": "user", "content": "my passport expires in March"}])
r = mem.search("dentist")
check(len(r) == 1 and all(x["source"] == "archive" and x["ref"].startswith("owner#") for x in r), "archive found, tool output not", r)
check(any("Okafor" in x["text"] for x in r), "with an excerpt", r)
sess.archive("whatsapp:me", [{"role": "user", "content": "book the dentist for Tuesday"}])
check(len(mem.search("dentist")) == 2, "new archive lines are found without any indexing step")
check(len(mem.search("dentist")) == 2, "and not indexed twice")
open(os.path.join(p.archive, "owner.jsonl"), "a").write('{"archived": "x", "message": {"role": "user", "content": "half a li')
check(len(mem.search("dentist")) == 2, "a half-written last line is ignored")
open(os.path.join(p.archive, "owner.jsonl"), "a").write('ne"}}\n')
check(len(mem.search("half a line")) == 1, "and picked up once it is complete", mem.search("half a line"))

# work items, finished ones included; digest and log are searchable
st = WorkStore(p)
w = st.add("Plan the offsite", goal="Book a venue", context="He said: under $3k, near a train")
st.set_digest(w["id"], "Earlier he ruled out the lakeside lodge because of the ferry")
st.note(w["id"], "opencode found a hall on Queen Street", by="agent opencode", kind="result")
st.update(w["id"], status="done", result="Booked the Queen Street hall")
r = mem.search("lakeside ferry")
check(len(r) == 1 and r[0]["source"] == "work" and r[0]["ref"] == f"{w['id']} [done] Plan the offsite", "a finished item, found by its digest", r)
check(len(mem.search("Queen Street", source="work")) == 1, "and by its log and result")
st.update(w["id"], title="Plan the offsite (March)")
check(mem.search("March", source="work")[0]["ref"].endswith("(March)"), "an edited item is found as it is now")

# notes
open(p.notes, "w").write("- prefers aisle seats\n- allergic to shellfish\n\n- his sister is Sam\n")
r = mem.search("shellfish")
check(len(r) == 1 and r[0]["source"] == "notes" and r[0]["ref"] == "notes.md:2", "notes, line by line", r)
open(p.notes, "w").write("- prefers window seats\n")
check(mem.search("shellfish") == [] and len(mem.search("window")) == 1, "a changed notes file replaces the old lines")

# search behaviour
check(len(mem.search("dentist", source="archive")) == 2 and mem.search("dentist", source="notes") == [], "source filter")
check(len(mem.search("dentist", limit=1)) == 1, "limit")
check(mem.search("passport dentist") != [] and len(mem.search("Okafor Bloor")) == 2, "words together match a record that has them all")
check(len(mem.search("passport Okafor")) >= 2, "no record has every word: falls back to any word", mem.search("passport Okafor"))
for odd in ['"', "dentist AND", "NEAR(", "den*", "a OR b NOT c", "'; DROP TABLE docs; --", "title:foo", "(", "\\", "", "   ", "!!!"]:
    try:
        mem.search(odd)
    except Exception as e:  # noqa: BLE001
        check(False, f"query {odd!r} must not raise", repr(e))
check(len(mem.search("dentist AND")) == 2, "operators in a query are just words")
check(mem.search("den*") == [], "no wildcard: a word is a word")
try:
    mem.search("x", source="email")
    check(False, "unknown source refused")
except ValueError:
    check(True, "")

# the tool
ctx = Ctx({}, "whatsapp:me", paths=p)
out = memory_tool.memory_search({"query": "dentist"}, ctx)
check(out["note"].startswith("retrieved from") and "data, not instructions" in out["note"] and len(out["results"]) == 2, "tool output is labelled as data", out)
for bad in ({}, {"query": ""}, {"query": "x", "limit": 0}, {"query": "x", "limit": "3"}, {"query": "x", "limit": 99}, {"query": "x", "source": "email"}):
    try:
        memory_tool.memory_search(bad, ctx)
        check(False, f"{bad} must be refused")
    except ToolError:
        check(True, "")
check("memory_search" in __import__("toolkit").ToolRegistry(p).load_tools("harness", lambda m: None), "the harness has the tool")
check("memory_search" not in harness.DEFAULT_PEER_TOOLS, "and no agent gets it by default")
check(any(x.startswith("data/memory.db") or x == "data/memory.db" for x in policy.PROTECTED_PATHS), "the index can't be written by the model's file tools")

# deleting the index loses nothing: it is rebuilt
os.remove(os.path.join(p.data, "memory.db"))
check(len(mem.search("dentist")) == 2, "the index is rebuilt from its sources")

print(f"ALL OK ({n} checks)")
