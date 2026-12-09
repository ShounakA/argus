#!/usr/bin/env python3
"""Run every tests/test_*.py, each in its own isolated interpreter (-I), and report. Exit 1 if any fails.

    python3 -I tests/run_all.py             # all
    python3 -I tests/run_all.py inbox a2a   # only files whose name contains one of these

Each test file is a plain script that asserts at module level, so a failure is a non-zero exit with a traceback.
Nothing here needs the network except test_loop (a fake local server plus one example.com fetch) and test_web_pin
(none; DNS is stubbed). The tests write only to temp directories.
"""
import glob
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
words = sys.argv[1:]
files = sorted(f for f in glob.glob(os.path.join(HERE, "test_*.py"))
               if not words or any(w in os.path.basename(f) for w in words))
failed = []
for f in files:
    name, t0 = os.path.basename(f), time.time()
    p = subprocess.run([sys.executable, "-I", f], capture_output=True, text=True, timeout=300)
    last = (p.stdout.strip().splitlines() or [""])[-1][:70]
    print(f"{'ok  ' if p.returncode == 0 else 'FAIL'} {name:28} {time.time() - t0:5.1f}s  {last if p.returncode == 0 else ''}")
    if p.returncode != 0:
        failed.append(name)
        print("\n".join("     " + ln for ln in (p.stdout + p.stderr).strip().splitlines()[-12:]))
print(f"\n{len(files) - len(failed)}/{len(files)} passed" + (f"; failed: {', '.join(failed)}" if failed else ""))
sys.exit(1 if failed else 0)
