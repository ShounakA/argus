"""Late (offline-delivered) and duplicate WhatsApp messages. Run: python3 -I tests/test_daemon_inbox.py"""
import json, os, sys, tempfile, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import daemon
from channels import WhatsApp
from fakes import Bridge
from reply import Reply
from tool_api import Paths

tmp = tempfile.mkdtemp()
paths = Paths(tmp)
os.makedirs(paths.data)
OWNER = "15555550100@lid"
config = {"owner": {"whatsapp_jids": [OWNER]}, "channels": {"whatsapp": True}}
prompts = []
bridge = Bridge()
sent, reacts = bridge.sent, bridge.reacts
d = daemon.Daemon(paths, config=config, run_turn=lambda p, k: Reply.of(prompts.append(p) or "ok reply"))
wa = WhatsApp(paths.wa_inbox, log=d.log, urlopen=bridge.urlopen, sleep=lambda s: None)
d.channels = {"whatsapp": wa}

def rec(i, text, age, jid=OWNER, late=False):
    return {"jid": jid, "text": text, "id": i, "fromMe": True, "timestamp": time.time() - age, "late": late}
def write(rs):
    open(paths.wa_inbox, "w").write("".join(json.dumps(r) + "\n" for r in rs))

state = d.state
write([rec("A", "live message", 5), rec("B", "remind me in 2 min to stretch", 3 * 3600, late=True),
       rec("A", "live message", 5), rec("C", "from someone else", 5, jid="999@lid"), rec("D", "", 5)])
d.poll_channel(wa)
assert len(prompts) == 2, prompts                                           # A once (dup skipped), B; stranger + empty ignored
assert prompts[0] == "live message", prompts[0]                              # fresh message untouched
assert prompts[1].startswith("[He sent this at ") and "3.0 h ago" in prompts[1] and prompts[1].endswith("remind me in 2 min to stretch"), prompts[1]
assert [r for r in reacts if r[1] == "✅"] == [("A", "✅"), ("B", "✅")], reacts
assert set(state["wa_seen_ids"]) == {"A", "B"}, state["wa_seen_ids"]
# a message redelivered after the bridge restarts (same id, new inbox line) is not answered twice
write([rec("A", "live message", 5), rec("E", "new one", 2)])
state["wa_offset"] = 0
prompts.clear(); d.poll_channel(wa)
assert prompts == ["new one"], prompts
for i in range(400):
    state["wa_seen_ids"].append(f"x{i}")
write([]); state["wa_offset"] = 0; d.poll_channel(wa)
assert len(state["wa_seen_ids"]) <= 300
# a half-written last line is left for the next pass (it used to be skipped for good)
write([]); state.update(wa_offset=0, wa_seen_ids=[]); prompts.clear()
full = json.dumps(rec("F", "complete one", 1)) + "\n"
half = json.dumps(rec("G", "arrives in two pieces", 1))
open(paths.wa_inbox, "w").write(full + half[:25])
d.poll_channel(wa)
assert prompts == ["complete one"] and state["wa_offset"] == 1, (prompts, state["wa_offset"])
open(paths.wa_inbox, "w").write(full + half + "\n")  # the bridge finishes the write
prompts.clear(); d.poll_channel(wa)
assert prompts == ["arrives in two pieces"] and state["wa_offset"] == 2, (prompts, state["wa_offset"])
# Reply.silent sends nothing but still acknowledges; a failed turn is reported and marked with a cross
write([]); state.update(wa_offset=0, wa_seen_ids=[]); sent.clear(); reacts.clear()
d.run_turn = lambda p, k: Reply.nothing()
write([rec("S1", "thanks", 1)]); d.poll_channel(wa)
assert sent == [] and reacts[-1] == ("S1", "✅"), (sent, reacts)
d.run_turn = lambda p, k: Reply.failure("(hit an error running that — check logs)")
write([rec("S1", "thanks", 1), rec("S2", "do a thing", 1)]); state["wa_offset"] = 1; d.poll_channel(wa)
assert sent == ["🔷 Argus: (hit an error running that — check logs)"] and reacts[-1] == ("S2", "❌"), (sent, reacts)
print("ALL OK: dup ids skipped, late messages carry their send time, fresh ones untouched, seen-id list capped")
