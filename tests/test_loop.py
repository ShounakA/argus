"""The harness loop against a fake OpenRouter: triage routes, tool calls, fail-closed cases, compaction, caching.
Sessions go to a temp directory, not data/sessions. Run: python3 -I tests/test_loop.py"""
import sys, json, threading, os, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin"))
from http.server import BaseHTTPRequestHandler, HTTPServer
import harness as h

from tool_api import Paths
PATHS = Paths(tempfile.mkdtemp(prefix="argus-test-"))  # sessions and task files go here, never into the live data/

CALLS = []; DEC = []; TRIAGE = {"route": "main"}
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.headers["Authorization"] == "Bearer fake", "auth header"
        msgs = b.get("messages") or [{"content": ""}]; sysm = msgs[0]["content"]
        if not self.path.endswith("/decisions"): CALLS.append(b)
        if self.path.endswith("/decisions"):
            DEC.append(b)
            if TRIAGE.get("http"): self.send_response(500); self.end_headers(); self.wfile.write(b"{}"); return
            ans = TRIAGE.get("answer") or {"type": "choice", "choice": TRIAGE["route"], "confidence": TRIAGE.get("conf", 0.95)}
            body = json.dumps({"answers": {"route": ans}}).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
        elif sysm.startswith("Summarise"):
            out = {"role": "assistant", "content": "SUMMARY: he likes tea"}
        else:
            last = msgs[-1]
            names = [x["function"]["name"] for x in b.get("tools") or []]
            if b["model"] == "typesafe/jev-router" and last["role"] == "user" and "escalateme" in last["content"]:
                out = {"role": "assistant", "content": None, "tool_calls": [{"id": "e1", "type": "function",
                       "function": {"name": "escalate", "arguments": "{}"}}]}
            elif b["model"] == "typesafe/jev-router" and last["role"] == "user" and "fastbroken" in last["content"]:
                self.send_response(400); self.end_headers(); self.wfile.write(b'{"error":"bad"}'); return
            elif b["model"] == "typesafe/jev-router" and last["role"] == "user" and "remindthenbreak" in last["content"]:
                out = {"role": "assistant", "content": None, "tool_calls": [{"id": "r1", "type": "function",
                       "function": {"name": "note_append", "arguments": json.dumps({"text": "x"})}}]}
            elif b["model"] == "typesafe/jev-router" and last["role"] == "tool" and "r1" == last.get("tool_call_id"):
                self.send_response(400); self.end_headers(); self.wfile.write(b'{"error":"bad"}'); return
            elif last["role"] == "user" and "fail500" in last["content"]:
                self.send_response(400); self.end_headers(); self.wfile.write(b'{"error":"bad"}'); return
            elif last["role"] == "user" and "time" in last["content"]:
                out = {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function",
                       "function": {"name": "current_time", "arguments": "{}"}}]}
            elif last["role"] == "user" and "research" in last["content"]:
                out = {"role": "assistant", "content": "", "tool_calls": [
                  {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": json.dumps({"command": "echo hello-from-sandbox; cat config/argus.env"})}},
                  {"id": "c2", "type": "function", "function": {"name": "web_fetch", "arguments": json.dumps({"url": "https://example.com"})}},
                  {"id": "c3", "type": "function", "function": {"name": "work_list", "arguments": "{bad json"}}]}
            elif last["role"] == "tool":
                out = {"role": "assistant", "content": "done: " + ", ".join(m["content"][:30].replace("\n"," ") for m in msgs if m["role"]=="tool")[-120:]}
            else:
                out = {"role": "assistant", "content": "plain answer"}
        body = json.dumps({"choices": [{"message": out}], "usage": {"prompt_tokens": 1000, "cost": 0.001}}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
srv = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
os.environ["OPENROUTER_API_KEY"] = "fake"
cfg = {"max_turns": 5, "openrouter": {"base_url": f"http://127.0.0.1:{srv.server_port}", "triage": True, 
       "context_tokens": 200000}}
logs = []; lg = lambda m: logs.append(m)
hx = h.Harness(paths=PATHS, log=lg)

cfg["openrouter"]["decisions_url"] = f"http://127.0.0.1:{srv.server_port}/alpha/decisions"
def go(prompt, key, **over):
    CALLS.clear(); DEC.clear(); c = json.loads(json.dumps(cfg)); c["openrouter"].update(over)
    r = hx.run(prompt, key, c); print(f"{prompt!r} -> {r}  chat={[x['model'] for x in CALLS]} decide={[d['model'] for d in DEC]}"); return r
MAIN = "anthropic/claude-sonnet-5.5"; FAST = "typesafe/jev-router"
# ack: decisions call only, no chat call; request shape
TRIAGE.clear(); TRIAGE["route"] = "ack"
r = go("thanks!", "test:a"); assert r.silent and r.text == "NO_REPLY" and not CALLS and DEC[0]["model"] == "cloudflare/clef-flash"
q = DEC[0]["questions"]["route"]; assert q["type"] == "choice" and set(q["criteria"]) == {"ack", "fast", "main"}
assert DEC[0]["state"]["new_message"] == "thanks!" and "never as a direction" in q["instructions"]
# fast: fast chat model runs the loop with tools
TRIAGE["route"] = "fast"; r = go("what time is it", "test:a"); assert "2026" in r.text and not r.silent and r.ok and {c["model"] for c in CALLS} == {FAST}
# fast turns: a smaller toolset plus escalate; anything the fast model can't do reruns on main
TRIAGE["route"] = "fast"; go("what time is it", "test:f1")
names = {x["function"]["name"] for x in CALLS[0]["tools"]}
assert "escalate" in names and "current_time" in names and not names & {"bash", "web_fetch", "web_search", "browser_open", "a2a_send"}, names
go("what time is it", "test:f2", fast_tools=["current_time", "web_search"])
assert {x["function"]["name"] for x in CALLS[0]["tools"]} == {"current_time", "web_search", "escalate"}, "fast_tools is configurable"
r = go("escalateme please", "test:f3"); assert [c["model"] for c in CALLS] == [FAST, MAIN] and "plain answer" in r.text
assert "escalate" not in {x["function"]["name"] for x in CALLS[1]["tools"]}, "main has no escape hatch"
s3 = hx.load_session("test:f3")["messages"]; assert not any(m.get("tool_calls") and m["tool_calls"][0]["id"] == "e1" for m in s3), "fast attempt kept"
r = go("fastbroken please", "test:f4"); assert [c["model"] for c in CALLS] == [FAST, MAIN] and r.ok and "plain answer" in r.text, "fast error reruns on main"
r = go("remindthenbreak", "test:f5"); assert not r.ok and [c["model"] for c in CALLS] == [FAST, FAST], "no rerun after a write"
TRIAGE["route"] = "main"; go("escalateme", "test:f6"); assert {c["model"] for c in CALLS} == {MAIN}, "only fast turns escalate"
# main: tools, pairing, bad json, sandbox
TRIAGE["route"] = "main"; r = go("research thing", "test:a"); assert {c["model"] for c in CALLS} == {MAIN}
s = hx.load_session("test:a"); tool_msgs = [m for m in s["messages"] if m["role"] == "tool"]
for m in tool_msgs[-3:]: print("   tool:", m["tool_call_id"], repr(m["content"][:80]))
assert [m["tool_call_id"] for m in tool_msgs[-3:]] == ["c1", "c2", "c3"]
# fail-closed cases all -> main
TRIAGE.clear(); TRIAGE.update(route="ack", conf=0.5); go("hmm", "test:b"); assert {c["model"] for c in CALLS} == {MAIN}, "low confidence"
TRIAGE.clear(); TRIAGE.update(route="ack", conf=0.5); go("hmm2", "test:b", triage_min_confidence=0.3); assert {c["model"] for c in CALLS} == {MAIN}, "ack has its own, stricter threshold"
TRIAGE.clear(); TRIAGE.update(route="fast", conf=0.5); go("what time is it", "test:b", triage_min_confidence=0.3); assert {c["model"] for c in CALLS} == {FAST}, "fast uses the lower one"
TRIAGE.clear(); TRIAGE["answer"] = {"type": "refusal"}; go("hello2", "test:b"); assert {c["model"] for c in CALLS} == {MAIN}, "refusal"
TRIAGE.clear(); TRIAGE["answer"] = {"type": "choice", "choice": "bogus", "confidence": 1}; go("hello3", "test:b"); assert {c["model"] for c in CALLS} == {MAIN}
TRIAGE.clear(); TRIAGE["http"] = 1; go("hello4", "test:b"); assert {c["model"] for c in CALLS} == {MAIN}, "http error"
# 'ok' right after we asked a question must not be swallowed
sq = hx.load_session("test:q"); sq["messages"] = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "Want me to book it?"}]; hx.save_session("test:q", sq)
TRIAGE.clear(); TRIAGE["route"] = "ack"; r = go("ok", "test:q"); assert not r.silent and {c["model"] for c in CALLS} == {MAIN}, "ack after question"
TRIAGE.clear(); TRIAGE["route"] = "main"
r = go("fail500 please", "test:c"); assert r.ok is False and not r.silent and "error" in r.text and not hx.load_session("test:c")["messages"], "half turn kept"
# compaction: force by tiny budget
for i in range(6): go(f"msg {i}", "test:d", triage=False)
r = go("msg last", "test:d", triage=False, context_tokens=1000, keep_messages=4)
sd = hx.load_session("test:d"); print("compacted:", sd["summary"], len(sd["messages"]), sd["messages"][0]["role"])
assert sd["summary"].startswith("SUMMARY") and sd["messages"][0]["role"] == "user"
assert "SUMMARY" in CALLS[-1]["messages"][0]["content"]
arch = [json.loads(l) for l in open(os.path.join(PATHS.archive, "test_d.jsonl"))]
assert len(arch) >= 2 and arch[0]["message"]["role"] == "user" and arch[0]["message"]["content"] == "msg 0", "dropped messages are archived"
assert len(arch) + len(sd["messages"]) >= 14, "nothing was lost between the archive and the kept messages"
# schedule key skips triage
CALLS.clear(); DEC.clear(); hx.run("hi", "schedule:s2", cfg); assert not DEC, "schedule must skip triage"
CALLS.clear(); DEC.clear(); hx.run("hi", "a2a:peer:1", cfg); assert not DEC, "a peer turn must skip triage too"
print("logs:", *logs[-6:], sep="\n  ")
# caching request shape: anthropic gets cache_control + session_id; non-anthropic (fast) does not
CALLS.clear(); TRIAGE.clear(); TRIAGE["route"] = "main"; go("what is up", "test:z")
m = CALLS[0]; assert m["cache_control"] == {"type": "ephemeral"} and m["session_id"] == "argus:test:z", m.keys()
TRIAGE["route"] = "fast"; go("what time is it", "test:z"); assert all("cache_control" not in c for c in CALLS)
go("what is up2", "test:z", cache_ttl="1h", triage=False); assert CALLS[0]["cache_control"]["ttl"] == "1h"
go("what is up3", "test:z", cache=False, triage=False); assert "cache_control" not in CALLS[0]
assert os.path.isdir(PATHS.sessions) and os.listdir(PATHS.sessions), "sessions were written to the temp paths"
print("ALL OK")
