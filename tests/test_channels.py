"""Channels: iMessage polling and sending (which had no tests), the one shared pipeline for every channel, and who gets
told what. Fakes are passed in; the daemon is built with a temp Paths, these channels and a fake run_turn.
Run: python3 -I tests/test_channels.py"""
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import daemon  # noqa: E402
from channels import WA_PREFIX, Batch, Channel, IMessage, Inbound, WhatsApp  # noqa: E402
from fakes import Bridge  # noqa: E402
from reply import Reply  # noqa: E402
from tool_api import Paths  # noqa: E402

n = 0


def check(cond, what, got=""):
    global n
    assert cond, f"{what}: {str(got)[:300]}"
    n += 1


tmp = tempfile.mkdtemp()
paths = Paths(tmp)
os.makedirs(paths.data)


class Imsg:
    """Stands in for the `imsg` command-line tool."""

    def __init__(self):
        self.chats, self.history, self.sent, self.fail_send, self.boom = [], {}, [], False, False

    def run(self, cmd, capture_output=False, text=False, timeout=0, check=False):
        if self.boom:
            raise OSError("imsg not installed")
        if cmd[1] == "chats":
            return subprocess.CompletedProcess(cmd, 0, "\n".join(json.dumps(c) for c in self.chats) + "\nnot json\n", "")
        if cmd[1] == "history":
            cid = int(cmd[cmd.index("--chat-id") + 1])
            return subprocess.CompletedProcess(cmd, 0, "\n".join(json.dumps(m) for m in self.history.get(cid, [])), "")
        self.sent.append((cmd[cmd.index("--to") + 1], cmd[cmd.index("--text") + 1]))
        return subprocess.CompletedProcess(cmd, 1 if self.fail_send else 0, "", "")


OWNER = "+15555550100"
cfg = {"owner": {"imessage_handles": [OWNER], "whatsapp_jids": ["15555550100@lid"]}, "channels": {"imessage": True, "whatsapp": True}}
imsg, logs = Imsg(), []
im = IMessage(log=logs.append, run=imsg.run)

# --- iMessage poll ------------------------------------------------------------------------------------------
imsg.chats = [{"id": 1, "identifier": OWNER}, {"id": 2, "identifier": "+19995550000"}, {"id": 3}, {"identifier": "x"}]
imsg.history = {
    1: [{"id": 12, "text": "second", "is_from_me": False}, {"id": 10, "text": "old", "is_from_me": False},
        {"id": 11, "text": "mine", "is_from_me": True}, {"id": 13, "text": "  ", "is_from_me": False}],
    2: [{"id": 5, "text": "from a stranger", "is_from_me": False}]}
state = {"imessage_last_rowid_by_chat": {"1": 10}}
b = im.poll(state, cfg)
check([m.text for m in b.messages] == ["second"], "only new, non-empty messages from the owner's chat", [m.text for m in b.messages])
m = b.messages[0]
check((m.channel, m.reply_to, m.session_key, m.label) == ("imessage", OWNER, "imessage:1", "chat=1"), "message fields", m)
check(state["imessage_last_rowid_by_chat"]["1"] == 10, "nothing is recorded until commit")
b.finish()
check(state["imessage_last_rowid_by_chat"] == {"1": 13}, "commit records the highest row, skipped ones included", state)
check(im.poll(state, cfg).messages == [], "a second poll finds nothing new")
check(im.poll({}, {**cfg, "channels": {"imessage": False}}).messages == [], "disabled channel is not polled")
check(im.poll({}, {"owner": {}}).messages == [] and any("empty" in x for x in logs), "no owner configured: skipped with a log line")
imsg.boom = True
check(im.poll({}, cfg).messages == [], "an imsg failure is logged, not raised")
imsg.boom = False

# --- iMessage send ---------------------------------------------------------------------------------------------
check(im.send(OWNER, "hi", cfg) is True and imsg.sent[-1] == (OWNER, "hi"), "send")
check(im.say(OWNER, "hi", cfg) is True and imsg.sent[-1] == (OWNER, "hi"), "say adds no prefix on iMessage")
imsg.fail_send = True
check(im.send(OWNER, "hi", cfg) is False, "a failed send is False")
imsg.fail_send = False

# --- the pipeline is the same for every channel ----------------------------------------------------------------------
bridge = Bridge()
d = daemon.Daemon(paths, config=cfg)
wa = WhatsApp(paths.wa_inbox, log=d.log, urlopen=bridge.urlopen, sleep=lambda s: None)
d.channels = {"imessage": IMessage(log=d.log, run=imsg.run), "whatsapp": wa}
turns = []
d.run_turn = lambda p, k: turns.append((p, k)) or Reply.of("answer")
imsg.sent.clear()

msg = Inbound("imessage", OWNER, "what time is it", "imessage:1", label="chat=1")
d.handle_inbound(d.channels["imessage"], msg)
check(turns == [("what time is it", "imessage:1")] and imsg.sent == [(OWNER, "answer")], "iMessage turn: asked once, answered plainly", (turns, imsg.sent))

d.run_turn = lambda p, k: Reply.nothing()
imsg.sent.clear()
d.handle_inbound(d.channels["imessage"], msg)
check(imsg.sent == [], "a silent reply sends nothing")

d.run_turn = lambda p, k: turns.append("must not run") or Reply.of("x")
turns.clear(); imsg.sent.clear()
d.handle_inbound(d.channels["imessage"], Inbound("imessage", OWNER, "proposals", "imessage:1"))
check(turns == [] and len(imsg.sent) == 1 and "Nothing waiting" in imsg.sent[0][1], "an approval command is answered without any model", (turns, imsg.sent))

# WhatsApp through the very same function, with feedback reactions
d.run_turn = lambda p, k: Reply.of("answer")
rec = {"jid": "15555550100@lid", "id": "W1", "fromMe": True, "text": "hello"}
wmsg = Inbound("whatsapp", rec["jid"], "hello", "whatsapp:15555550100@lid", raw=rec)
d.handle_inbound(wa, wmsg)
check(bridge.sent == [WA_PREFIX + "answer"] and bridge.reacts == [("W1", "✅")], "WhatsApp: prefixed answer and a ✅", (bridge.sent, bridge.reacts))
d.run_turn = lambda p, k: Reply.failure("(hit an error)")
bridge.sent.clear(); bridge.reacts.clear()
d.handle_inbound(wa, wmsg)
check(bridge.sent == [WA_PREFIX + "(hit an error)"] and bridge.reacts == [("W1", "❌")], "a failed turn is told and marked ❌")
d.run_turn = lambda p, k: Reply.of("answer")
bridge.sent.clear(); bridge.reacts.clear(); bridge.fail, bridge.fail_paths = 99, "/send"
d.handle_inbound(wa, wmsg)
check(bridge.sent == [] and bridge.reacts == [("W1", "❌")], "if the answer never gets out it is marked ❌, not ✅", (bridge.sent, bridge.reacts))
bridge.fail, bridge.fail_paths = 0, None

# --- poll_channel: acknowledge everything first, then handle, then commit -------------------------------------------------
order = []


class Fake(Channel):
    name = "fake"

    def poll(self, state, config):
        return Batch([Inbound("fake", "a", "1", "fake:a"), Inbound("fake", "a", "2", "fake:a")], lambda: order.append("commit"))

    def received(self, msg, config):
        order.append(f"seen{msg.text}")

    def react(self, msg, emoji, config):
        order.append(f"react{msg.text}")

    def say(self, to, text, config):
        order.append(f"say{text}")
        return True


d.run_turn = lambda p, k: Reply.of(f"r{p}")
d.poll_channel(Fake())
check(order == ["seen1", "seen2", "say" + "r1", "react1", "say" + "r2", "react2", "commit"], "ack all, handle each, commit last", order)

# --- who is told what ---------------------------------------------------------------------------------------------------------
bridge.sent.clear(); imsg.sent.clear()
check(d.deliver("whatsapp", "x") is True and bridge.sent == [WA_PREFIX + "x"], "deliver: WhatsApp is prefixed")
check(d.deliver("imessage", "y") is True and imsg.sent == [(OWNER, "y")], "deliver: iMessage plain")
no_wa = {"owner": {"imessage_handles": [OWNER]}}
# an unprompted send is also written into the conversation he will reply in
d.config = {**cfg, "harness": "custom"}
d.state["last_session"] = {"whatsapp": "whatsapp:15555550100@lid"}
check(d.deliver("whatsapp", "w", source="routine s7") is True, "deliver with a source still sends")
mem = d.harness().load_session("whatsapp:15555550100@lid")["messages"]
check(mem and "[routine s7," in mem[-1]["content"] and mem[-1]["content"].endswith("] w"), "...and lands in the last WhatsApp conversation", mem)
n0 = len(mem)
check(d.deliver("whatsapp", "v") is True and len(d.harness().load_session("whatsapp:15555550100@lid")["messages"]) == n0, "no source: nothing recorded")
d.config = cfg  # claude -p mode has no session files to write to
d.deliver("whatsapp", "u", source="routine s8")
check(len(d.harness().load_session("whatsapp:15555550100@lid")["messages"]) == n0, "not recorded unless harness is custom")
bridge.sent.clear(); imsg.sent.clear()
d.config = no_wa
check(d.deliver("whatsapp", "z") is True and imsg.sent[-1] == (OWNER, "z"), "deliver: no WhatsApp address falls back to iMessage")
d.config = {"owner": {}}
check(d.deliver("whatsapp", "z") is None, "deliver: nobody to tell is None, not a failed send")
bridge.sent.clear(); imsg.sent.clear()
d.config = cfg
check(d.notify_owner("note") is True and bridge.sent == [WA_PREFIX + "note"] and not imsg.sent, "notify_owner prefers WhatsApp")
bridge.sent.clear()
d.config = {**cfg, "channels": {"whatsapp": False, "imessage": True}}
check(d.notify_owner("note") is True and imsg.sent[-1] == (OWNER, "note") and not bridge.sent,
      "notify_owner skips a disabled channel")
d.config = {"owner": {}}
check(d.notify_owner("note") is False, "notify_owner with nobody configured is False")

# --- WhatsApp: the owner filter and echo guard still hold through the interface ---------------------------------------------------
open(paths.wa_inbox, "w").write("".join(json.dumps(r) + "\n" for r in [
    {"jid": "15555550100@lid", "text": "real", "id": "A"}, {"jid": "someone@lid", "text": "stranger", "id": "B"},
    {"jid": "15555550100@lid", "text": WA_PREFIX + "my own reply", "id": "C"}, {"jid": "15555550100@lid", "text": "☤ hermes", "id": "D"}]))
st = {}
b = wa.poll(st, cfg)
check([m.text for m in b.messages] == ["real"], "only the owner's real messages", [m.text for m in b.messages])
check(wa.poll({}, {"owner": {}}).messages == [], "no owner jids: nothing is read")
check(wa.poll({}, {**cfg, "channels": {"whatsapp": False}}).messages == [], "disabled: nothing is read")
check(st.get("wa_offset") is None, "the offset moves only on commit")
b.finish()
check(st["wa_offset"] == 4 and st["wa_seen_ids"] == ["A"], "commit moves the offset", st)

print(f"ALL OK ({n} checks)")
