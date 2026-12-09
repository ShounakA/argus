"""The file secret backend (default on Linux/WSL): round trip, delete, mode 600, and nothing in the index.
Run: python3 -I tests/test_vault_backend.py"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
os.environ["ARGUS_VAULT_BACKEND"] = "file"
import argus_vault as v  # noqa: E402

tmp = tempfile.mkdtemp()
v.VAULT_DIR = os.path.join(tmp, "vault")
v.SECRETS_PATH = os.path.join(v.VAULT_DIR, "secrets.json")
v.ROOT = tmp
n = 0


def check(cond, what):
    global n
    assert cond, what
    n += 1


check(v.backend() == "file", "backend override honoured")
v.keychain_put("tok_a", "s3cret value")
check(v.keychain_get("tok_a") == "s3cret value", "round trip")
check(oct(os.stat(v.SECRETS_PATH).st_mode & 0o777) == "0o600", "file is mode 600")
check("s3cret" not in open(v.SECRETS_PATH).read(), "not stored as plain text")
v.keychain_put("tok_b", "other")
v.keychain_delete("tok_a")
try:
    v.keychain_get("tok_a")
    check(False, "deleted secret must be gone")
except v.VaultError:
    check(True, "deleted secret is gone")
check(v.keychain_get("tok_b") == "other", "other secrets survive a delete")
print(f"ALL OK ({n} checks)")
