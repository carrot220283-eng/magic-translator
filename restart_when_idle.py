"""Restart the UI server only when the translation queue is fully idle.

The user asked not to interrupt running jobs, so server-side improvements that
need a restart are applied here: poll /api/state, wait until no job is running /
stopping / queued (confirmed twice), then replace the server process. Any job
that does appear in the race window is re-queued automatically by load_jobs(),
so nothing is lost either way.
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
PORT = 8610
URL = "http://127.0.0.1:%d/api/state" % PORT
PY = sys.executable
DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


def state():
    try:
        with urllib.request.urlopen(URL, timeout=15) as r:
            return json.load(r)
    except Exception:
        return None


def busy(s):
    if s is None:
        return False          # server not answering -> nothing is being watched
    return any(j.get("status") in ("running", "stopping", "queued")
               for j in s.get("jobs", []))


def listening_pid():
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                             text=True, timeout=30).stdout
    except Exception:
        return None
    for line in out.splitlines():
        if "LISTENING" in line and (":%d " % PORT) in line:
            m = re.search(r"(\d+)\s*$", line.strip())
            if m:
                return int(m.group(1))
    return None


def main():
    idle = 0
    print("watching queue on :%d (restart only when idle)" % PORT, flush=True)
    while True:
        s = state()
        if busy(s):
            idle = 0
            n = len([j for j in (s or {}).get("jobs", [])
                     if j.get("status") in ("running", "queued")])
            print("busy (%d live) - waiting" % n, flush=True)
        else:
            idle += 1
            print("idle %d/2" % idle, flush=True)
            if idle >= 2:
                break
        time.sleep(45)

    pid = listening_pid()
    if pid:
        print("stopping old server pid", pid, flush=True)
        subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                       capture_output=True, text=True, timeout=30)
        time.sleep(2)
    log = open(os.path.join(ROOT, "work", "_server.log"), "a", encoding="utf-8")
    subprocess.Popen([PY, os.path.join(ROOT, "server.py"), "--port", str(PORT)],
                     cwd=ROOT, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                     creationflags=DETACHED, close_fds=True)
    for _ in range(20):
        time.sleep(2)
        if state() is not None:
            print("server restarted OK on :%d" % PORT, flush=True)
            return 0
    print("ERROR: server did not come back", flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())