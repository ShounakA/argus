"""Long-term facts: save/replace/forget, validation, pinned into the owner's prompt only. Temp directories only.
Run: python3 -I tests/test_facts.py"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import facts as facts_tool  # noqa: E402  (tools/facts.py)
import policy  # noqa: E402
from facts_store import FactStore, PIN_CHARS  # noqa: E402
from tool_api import Ctx, Paths, ToolError  # noqa: E402
import toolkit  # noqa: E402

n = 0


def check(cond, what, got=""):
    global n
    assert cond, f"{what}: {str(got)[:500]}"
    n += 1


def refuses(fn, what):
    try:
        fn()
    except ToolError:
        check(True, what)
    else:
        check(False, what + " (no error)")


p = Paths(tempfile.mkdtemp(prefix="argus-test-"))
os.makedirs(p.data)
ctx = Ctx({}, "test:facts", paths=p)
st = FactStore(p)
check(st.list() == [] and st.pinned() == "", "empty to start")

r = facts_tool.fact_save({"category": "home", "subject": "Home address", "value": "Denver, CO"}, ctx)
check(r == {"saved": "f1"}, "first fact", r)
facts_tool.fact_save({"category": "person", "subject": "Priya (sister)", "value": "lives in Austin"}, ctx)
r = facts_tool.fact_save({"category": "home", "subject": "home  address", "value": "Toronto, ON"}, ctx)
check(r == {"saved": "f1", "replaced": "Denver, CO"}, "same category+subject replaces, whatever the spacing/case", r)
check(len(st.list()) == 2 and len(st.list("home")) == 1, "no duplicate")
pin = st.pinned()
check("[f1] home: home address: Toronto, ON" in pin and "Priya" in pin and "Denver" not in pin, "pinned text", pin)
check(pin.index("home:") < pin.index("person:"), "grouped in category order")

refuses(lambda: facts_tool.fact_save({"category": "pets", "subject": "a", "value": "b"}, ctx), "bad category")
refuses(lambda: facts_tool.fact_save({"category": "home", "subject": " ", "value": "b"}, ctx), "empty subject")
refuses(lambda: facts_tool.fact_save({"category": "home", "subject": "a", "value": "x" * 501}, ctx), "long value")
refuses(lambda: facts_tool.fact_list({"category": "pets"}, ctx), "bad list category")
refuses(lambda: facts_tool.fact_forget({"id": "f99"}, ctx), "unknown id")
r = facts_tool.fact_forget({"id": "f2"}, ctx)
check(r["forgot"] == "f2" and len(st.list()) == 1, "forget", r)
r = facts_tool.fact_save({"category": "work", "subject": "employer", "value": "Acme"}, ctx)
check(r == {"saved": "f2"}, "a freed top id is reused", r)

for i in range(300):
    try:
        st.save("other", f"thing {i}", "y" * 100)
    except ToolError:
        break
check(len(st.list()) == 200, "capped at 200", len(st.list()))
check(len(st.pinned()) <= PIN_CHARS + 30 and st.pinned().endswith("(more: fact_list)"), "pinned section is bounded")

# the prompt: owner sees facts, peers never do
import harness  # noqa: E402
h = harness.Harness.__new__(harness.Harness)
h.paths = p
check("What you know about him" in h.facts_index("owner"), "owner prompt has facts")
check(h.facts_index("untrusted") == "" and h.facts_index("trusted") == "", "peers get none")

# registered, and the file is only writable through the tools
tools = toolkit.registry(p).load_tools("harness", log=lambda m: None)
check({"fact_save", "fact_forget", "fact_list"} <= set(tools), "tools registered")
check("data/facts.json" in policy.PROTECTED_PATHS, "facts.json protected from file tools")
print(f"{n} checks ok")
