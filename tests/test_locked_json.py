"""locked_json: save-on-change, nothing on error, and no lost updates across processes. Also the vault index, which
used to have no lock. Run: python3 -I tests/test_locked_json.py"""
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
import argus_common as common  # noqa: E402

n = 0


def check(cond, what):
    global n
    assert cond, what
    n += 1


tmp = tempfile.mkdtemp()
path = os.path.join(tmp, "x.json")

# missing file: yields the default; an untouched default writes nothing
with common.locked_json(tmp, path, []) as items:
    check(items == [], "missing file yields the default")
check(not os.path.exists(path), "no change, no file")

with common.locked_json(tmp, path, []) as items:
    items.append(1)
check(json.load(open(path)) == [1], "a change is saved")

mtime = os.stat(path).st_mtime_ns
with common.locked_json(tmp, path, []) as items:
    pass
check(os.stat(path).st_mtime_ns == mtime, "an unchanged block does not rewrite the file")

try:
    with common.locked_json(tmp, path, []) as items:
        items.append(2)
        raise ValueError("refused")
except ValueError:
    pass
check(json.load(open(path)) == [1], "an error inside the block saves nothing")

with common.locked_json(tmp, path, []) as items:  # early return from a function = clean exit
    items.append(3)
check(json.load(open(path)) == [1, 3], "second change saved")

# many processes appending at once: every item must survive
WORKER = r"""
import sys
sys.path.insert(0, sys.argv[1]); import argus_common as c
root, path, who, k = sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5])
for i in range(k):
    with c.locked_json(root, path, []) as items:
        items.append(f"{who}-{i}")
"""
wpath = os.path.join(tempfile.mkdtemp(), "worker.py")
open(wpath, "w").write(WORKER)
shared = os.path.join(tmp, "shared.json")
procs = [subprocess.Popen([sys.executable, "-I", wpath, os.path.join(ROOT, "bin"), tmp, shared, f"p{w}", "25"])
         for w in range(6)]
check(all(p.wait() == 0 for p in procs), "workers finished")
got = json.load(open(shared))
check(len(got) == 150 and len(set(got)) == 150, f"6 processes x 25 appends all kept ({len(got)}/150)")

# the vault index: concurrent add + toggle must not lose handles
VW = r"""
import sys
sys.path.insert(0, sys.argv[1]); import argus_vault as v
tmp, who, k = sys.argv[2], sys.argv[3], int(sys.argv[4])
v.ROOT = tmp; v.VAULT_DIR = tmp + "/vault"; v.INDEX_PATH = tmp + "/vault/index.json"
for i in range(k):
    v.add_gate_item(f"{who}-{i}", "https://x.test", "token", {"token": "id"}, "SVC")
"""
vtmp = tempfile.mkdtemp()
vpath = os.path.join(tempfile.mkdtemp(), "vworker.py")
open(vpath, "w").write(VW)
procs = [subprocess.Popen([sys.executable, "-I", vpath, os.path.join(ROOT, "bin"), vtmp, f"w{w}", "15"]) for w in range(5)]
check(all(p.wait() == 0 for p in procs), "vault workers finished")
idx = json.load(open(os.path.join(vtmp, "vault", "index.json")))
check(len(idx) == 75, f"5 processes x 15 vault logins all kept ({len(idx)}/75)")
check(oct(os.stat(os.path.join(vtmp, "vault", "index.json")).st_mode & 0o777) == "0o600", "index file stays mode 600")

import argus_vault as v  # noqa: E402
v.ROOT, v.VAULT_DIR, v.INDEX_PATH = vtmp, os.path.join(vtmp, "vault"), os.path.join(vtmp, "vault", "index.json")
h = next(iter(idx))
v.set_agent_use(h, False)
check(v.get_item(h)["agent_use"] is False and len(v._load_index()) == 75, "set_agent_use changes one entry only")
try:
    v.set_agent_use("b_nope", True)
    check(False, "unknown handle raises")
except v.VaultError:
    check(len(v._load_index()) == 75, "unknown handle raises and changes nothing")
v.remove_item(h)
check(h not in v._load_index() and len(v._load_index()) == 74, "remove_item removes just that handle")

# remind_me: if the schedule half fails, the work item is undone (no orphan item)
import importlib.util  # noqa: E402
sys.path.insert(0, os.path.join(ROOT, "tools"))
from tool_api import Ctx, Paths  # noqa: E402
spec = importlib.util.spec_from_file_location("tasks_tool", os.path.join(ROOT, "tools", "tasks.py"))
tt = importlib.util.module_from_spec(spec); spec.loader.exec_module(tt)
dd = Paths(tempfile.mkdtemp())
ctx = Ctx({}, "whatsapp:me", paths=dd)
ok = tt.remind_me({"text": "first", "in_minutes": 5}, ctx)
sched0 = json.load(open(dd.schedule))[0]
check(json.load(open(dd.work))[0]["id"] == ok["work"] and sched0["id"] == ok["schedule"] and sched0["work"] == ok["work"]
      and json.load(open(dd.work))[0]["routine"] == ok["schedule"], "remind_me makes a work item and a linked trigger")
real = tt._add_schedule
def boom(*a):
    raise OSError("disk full")
tt._add_schedule = boom
try:
    tt.remind_me({"text": "second", "in_minutes": 5}, ctx)
    check(False, "failure propagates")
except OSError:
    check([t["title"] for t in json.load(open(dd.work))] == ["first"], "failed remind_me leaves no orphan work item")
tt._add_schedule = real

print(f"ALL OK ({n} checks)")
