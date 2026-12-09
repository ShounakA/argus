"""settings: one config loader, and a warning for keys nobody reads."""
import json, os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin"))
import settings
from tool_api import Ctx, Paths, ROOT

ok = fail = 0
def check(name, cond):
    global ok, fail
    if cond: ok += 1
    else: fail += 1; print("FAIL", name)

tmp = tempfile.mkdtemp()
os.makedirs(os.path.join(tmp, "config"))
p = Paths(tmp)
check("paths.config", p.config == os.path.join(tmp, "config", "config.json"))
check("paths.env", p.env == os.path.join(tmp, "config", "argus.env"))
check("missing file is {}", settings.load(p) == {})
json.dump({"a2a": {"port": 1}}, open(p.config, "w"))
check("loads from the injected root", settings.load(p) == {"a2a": {"port": 1}})
open(p.config, "w").write("{oops")
try: settings.load(p); check("corrupt raises", False)
except ValueError: check("corrupt raises", True)

check("typo at top level", settings.unknown_keys({"harnes": "custom"}) == ["harnes"])
check("typo in a section", settings.unknown_keys({"a2a": {"peer_tool": []}}) == ["a2a.peer_tool"])
check("free-form peers are fine", settings.unknown_keys({"a2a": {"peers": {"x": {"anything": 1}}}}) == [])
check("known keys pass", settings.unknown_keys({"openrouter": {"models": {"main": "x"}}, "owner": {}}) == [])
ex = json.load(open(os.path.join(ROOT, "config", "config.example.json")))
check("example config has no unknown keys", settings.unknown_keys(ex) == [])
c = Ctx({"a2a": {"port": 1}, "owner": "oops", "openrouter": {"cache": True}}, "x")
check("ctx.section returns the section", c.section("a2a") == {"port": 1})
check("ctx.section is {} when missing or not an object", c.section("nope") == {} and c.section("owner") == {})
check("ctx.openrouter", c.openrouter == {"cache": True} and Ctx().openrouter == {})
try: Ctx({}, "x", {}); check("skills is keyword-only", False)
except TypeError: check("skills is keyword-only", True)
print(f"settings: {ok} passed, {fail} failed"); sys.exit(1 if fail else 0)
