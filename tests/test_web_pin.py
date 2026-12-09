"""web_fetch resolves, checks and connects in one step (DNS rebinding), plus the other #11 hardening. No network.
Run: python3 -I tests/test_web_pin.py"""
import os
import socket
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import web  # noqa: E402
from tool_api import ToolError  # noqa: E402

n = 0


def check(cond, what):
    global n
    assert cond, what
    n += 1


def infos(*ips):
    return lambda host, port, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]


real_gai, real_cc = socket.getaddrinfo, socket.create_connection

socket.getaddrinfo = infos("93.184.216.34")
check(web._resolve_public("example.test", 443) == "93.184.216.34", "public address is returned")
for bad in ("127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1"):
    socket.getaddrinfo = infos(bad)
    try:
        web._resolve_public("evil.test", 80)
        check(False, f"{bad} refused")
    except ToolError:
        check(True, f"{bad} refused")
socket.getaddrinfo = infos("93.184.216.34", "127.0.0.1")
try:
    web._resolve_public("mixed.test", 80)
    check(False, "a name with one private record is refused")
except ToolError:
    check(True, "a name with one private record is refused")


def gai_gone(*a, **k):
    raise socket.gaierror("nope")


socket.getaddrinfo = gai_gone
try:
    web._resolve_public("nx.test", 80)
    check(False, "unresolvable host refused")
except ToolError:
    check(True, "unresolvable host refused")

# rebinding: the answer changes between calls. The connection must use the address it checked, once.
answers = [["93.184.216.34"], ["127.0.0.1"]]
calls = {"gai": 0, "cc": []}


def flip(host, port, **kw):
    ips = answers[min(calls["gai"], 1)]
    calls["gai"] += 1
    return infos(*ips)(host, port)


socket.getaddrinfo = flip
socket.create_connection = lambda addr, timeout=None, source_address=None: calls["cc"].append(addr) or (_ for _ in ()).throw(OSError("stop"))
conn = web._PinnedHTTPConnection("rebind.test", 80, timeout=5)
try:
    conn.connect()
except OSError:
    pass
check(calls["gai"] == 1 and calls["cc"] == [("93.184.216.34", 80)], f"connects to the checked address once: {calls}")

calls.update(gai=1, cc=[])  # now DNS says 127.0.0.1 from the first lookup: refused before any connect
try:
    web._PinnedHTTPConnection("rebind.test", 80, timeout=5).connect()
    check(False, "private answer refused at connect")
except ToolError:
    check(not calls["cc"], "private answer refused at connect, no socket opened")

socket.getaddrinfo, socket.create_connection = real_gai, real_cc

# the vault errors are tool errors now
import argus_vault, vault_gate, llm  # noqa: E402
check(issubclass(argus_vault.VaultError, ToolError) and issubclass(vault_gate.GateError, ToolError), "vault/gate errors are ToolErrors")
check(hasattr(llm, "LLMError") and not hasattr(llm, "HarnessError"), "HarnessError renamed LLMError")

print(f"ALL OK ({n} checks)")
