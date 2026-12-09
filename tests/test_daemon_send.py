"""WhatsApp.send retries through short bridge outages and reports failure honestly. No patching: the bridge and the sleep
are passed in. Run: python3 -I tests/test_daemon_send.py"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from channels import WA_PREFIX, WhatsApp  # noqa: E402
from fakes import Bridge  # noqa: E402

logs, sleeps, bridge = [], [], Bridge()
wa = WhatsApp("/nonexistent", log=logs.append, urlopen=bridge.urlopen, sleep=sleeps.append)

bridge.fail = 2
assert wa.send("j", "hi", {}) is True and bridge.calls == 3 and sleeps == [3, 6], (bridge.calls, sleeps)   # 2 failures then OK
assert bridge.sent == ["hi"] and len(logs) == 2, (bridge.sent, logs)
bridge.calls, bridge.fail = 0, 99
sleeps.clear(); bridge.sent.clear()
assert wa.send("j", "hi", {}) is False and bridge.calls == 3 and sleeps == [3, 6] and not bridge.sent          # gives up after 3
bridge.calls, bridge.fail = 0, 0
sleeps.clear()
assert wa.send("j", "hi", {}) is True and bridge.calls == 1 and not sleeps                                     # no delay when healthy
assert wa.say("j", "hello", {}) is True and bridge.sent[-1] == WA_PREFIX + "hello"                              # say() prefixes
print("ALL OK: retries through a blip, gives up after 3, no delay when healthy, say() prefixes")
