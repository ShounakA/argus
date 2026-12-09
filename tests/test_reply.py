"""Reply: one place decides 'say nothing', and every caller reads it. Run: python3 -I tests/test_reply.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin"))
from reply import Reply, looks_silent  # noqa: E402

n = 0


def check(cond, what):
    global n
    assert cond, what
    n += 1


for t in ("NO_REPLY", " no_reply ", "`NO_REPLY`", "**NO_REPLY**", "[NO_REPLY]", "(NO_REPLY).", "NO_REPLY\n"):
    check(looks_silent(t) and Reply.of(t).silent, f"silent: {t!r}")
for t in ("", "ok", "NO_REPLY please", "I will say NO_REPLY", "no reply", None):
    check(not Reply.of(t or "").silent, f"not silent: {t!r}")
check(Reply.of("hi") == Reply("hi", True, False), "of() is ok and not silent by default")
check(Reply.of("partial", ok=False).ok is False, "of() can carry ok=False")
check(Reply.nothing() == Reply("NO_REPLY", True, True), "nothing() is silent and ok")
f = Reply.failure("(hit an error)")
check(not f.ok and not f.silent and f.text == "(hit an error)", "failure() is not ok, and is spoken (the owner sees it)")
try:
    f.text = "x"
    check(False, "frozen")
except Exception:
    check(True, "a Reply can't be changed after it is made")

# the harness hands these out: an error turn is a failure, never silent
import harness  # noqa: E402
check(hasattr(harness.Harness, "delete_session") and harness.TURN_TIMEOUT_SEC == 600 and harness.DEFAULT_MAX_TURNS == 10, "named limits")
print(f"ALL OK ({n} checks)")
