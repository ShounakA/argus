"""run_schedule must persist its changes (regression: `f.clear()` then `mine[f.get('id')]` raised KeyError(None),
so fired reminders were never marked done and re-fired every cycle). Run: python3 -I tests/test_daemon_schedule.py"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import daemon  # noqa: E402
from channels import IMessage, WhatsApp  # noqa: E402
from fakes import Bridge  # noqa: E402
from reply import Reply  # noqa: E402
from tool_api import Paths  # noqa: E402

tmp = tempfile.mkdtemp()
paths = Paths(tmp)
os.makedirs(paths.data)
path = paths.schedule
bridge = Bridge()
sent = bridge.sent
fired = []
config = {"owner": {"whatsapp_jids": ["j@s.whatsapp.net"]}}
d = daemon.Daemon(paths, config=config, run_turn=lambda prompt, key: Reply.of(fired.append(key) or f"reply for {key}"))
d.channels = {"whatsapp": WhatsApp("/nonexistent", log=d.log, urlopen=bridge.urlopen, sleep=lambda s: None),
              "imessage": IMessage(log=d.log)}


def write(items):
    json.dump(items, open(path, "w"))


def read():
    return json.load(open(path))


past = "2020-01-01T00:00:00-05:00"
write([{"id": "s1", "when": past, "prompt": "one-off", "chat": "whatsapp"},
       {"id": "s2", "when": "08:00 daily", "prompt": "routine", "chat": "whatsapp"},
       {"id": "s3", "when": "08:00 daily", "prompt": "paused routine", "chat": "whatsapp", "status": "paused",
        "next_when": past}])
d.run_schedule()
s = {i["id"]: i for i in read()}
assert s["s1"]["status"] == "done" and sent == ["🔷 Argus: reply for schedule:s1"], (s["s1"], sent)  # fired + saved
assert all(t.startswith(("☤", "🔷")) for t in sent)  # the prefix poll_whatsapp skips: no echo re-entering as input
assert s["s2"].get("next_when") and "status" not in s["s2"], s["s2"]                              # next_when persisted
assert fired == ["schedule:s1"], fired                                                           # paused s3 untouched
assert s["s3"]["status"] == "paused"
d.run_schedule()
assert fired == ["schedule:s1"], "a done one-off must not fire again"
s2 = read()[1]; s2["next_when"] = past; s2["last_run"] = None; write([read()[0], s2, read()[2]])
d.run_schedule()
s = {i["id"]: i for i in read()}
assert fired[-1] == "schedule:s2" and s["s2"]["status"] == "pending" and s["s2"]["next_when"] > past, s["s2"]

# An edit made by the owner while a run is in flight must survive (regression: the whole entry was overwritten).
def edit_during_run(change):
    def run(prompt, key):
        items = read()
        for i in items:
            if i["id"] == "e1":
                change(i)
        write(items)  # what a schedule_pause / schedule_update tool call does mid-run
        return Reply.of("reply")
    return run


for name, change, check in [
        ("pause", lambda i: i.update(status="paused"), lambda e: e["status"] == "paused"),
        ("update", lambda i: i.update(prompt="new prompt"), lambda e: e["prompt"] == "new prompt"),
        ("cancel", lambda i: i.update(status="done"), lambda e: e["status"] == "done")]:
    write([{"id": "e1", "when": "08:00 daily", "prompt": "p", "chat": "whatsapp", "next_when": past},
           {"id": "e2", "when": "08:00 daily", "prompt": "other", "chat": "whatsapp", "next_when": "2999-01-01T00:00:00+00:00"}])
    d.run_turn = edit_during_run(change)
    d.run_schedule()
    e = {i["id"]: i for i in read()}["e1"]
    assert check(e), (name, e)                      # the owner's change is still there
    assert e.get("next_when") == past or name == "update", (name, e)   # and our bookkeeping did not overwrite it
    assert "last_run" not in e, (name, e)

# An unedited entry is still saved normally, even while another entry is edited.
write([{"id": "a", "when": "08:00 daily", "prompt": "p", "chat": "whatsapp", "next_when": past},
       {"id": "b", "when": "08:00 daily", "prompt": "q", "chat": "whatsapp", "next_when": "2999-01-01T00:00:00+00:00"}])
def run_edit_b(prompt, key):
    items = read()
    items[1]["status"] = "paused"
    write(items)
    return Reply.of("reply")
d.run_turn = run_edit_b
d.run_schedule()
s = {i["id"]: i for i in read()}
assert s["a"]["next_when"] > past and s["a"]["status"] == "pending" and s["b"]["status"] == "paused", s
# A turn that did not finish is not the message: it is run again after a short wait, and the third failure tells him
# what the entry was meant to say (regression: "(timed out working on that ...)" went out as the birthday reminder).
fail = Reply.failure("(timed out working on that — try again or simplify the ask)")
runs = []
d.run_turn = lambda prompt, key: runs.append(key) or fail
sent.clear()
write([{"id": "f1", "when": past, "prompt": "Send the owner a short text reminder: Wish Sam happy birthday.", "chat": "whatsapp"}])
d.run_schedule()
e = read()[0]
assert sent == [] and e["run_failures"] == 1 and e.get("retry_at") and e.get("status") != "done" and len(runs) == 1, (e, sent)
d.run_schedule()
assert len(runs) == 1, "it must wait for retry_at"
e["retry_at"] = past; write([e]); d.run_schedule()
e = read()[0]
assert e["run_failures"] == 2 and sent == [] and len(runs) == 2, (e, sent)
e["retry_at"] = past; write([e]); d.run_schedule()
e = read()[0]
assert len(runs) == 3 and len(sent) == 1 and "Wish Sam happy birthday" in sent[0] and "timed out" in sent[0], sent
assert e["status"] == "done" and "run_failures" not in e and "retry_at" not in e, e
seq = [fail, Reply.of("Happy birthday, Sam!")]
d.run_turn = lambda prompt, key: seq.pop(0)
sent.clear()
write([{"id": "f2", "when": past, "prompt": "remind", "chat": "whatsapp"}])
d.run_schedule(); e = read()[0]; e["retry_at"] = past; write([e]); d.run_schedule()
e = read()[0]
assert len(sent) == 1 and "Happy birthday, Sam!" in sent[0] and e["status"] == "done" and "run_failures" not in e, (sent, e)
# schedule_run_now clears a pending retry
import importlib.util
sys.path.insert(0, os.path.join(ROOT, "tools"))
from tool_api import Ctx
spec = importlib.util.spec_from_file_location("tasks_tool2", os.path.join(ROOT, "tools", "tasks.py"))
tt = importlib.util.module_from_spec(spec); spec.loader.exec_module(tt)
write([{"id": "f3", "when": "08:00 daily", "prompt": "p", "chat": "whatsapp", "next_when": past, "run_failures": 2, "retry_at": "2999-01-01T00:00:00+00:00"}])
tt.schedule_run_now({"id": "f3"}, Ctx({}, "whatsapp:me", paths=paths))
e = read()[0]
assert "retry_at" not in e and "run_failures" not in e, e
print("ALL OK: schedule changes persist; done one-offs don't re-fire; paused routines are skipped; "
      "scheduled WhatsApp replies are prefixed; edits made during a run are not overwritten")
