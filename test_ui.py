# -*- coding: utf-8 -*-
"""UI end-to-end test via Python requests (UTF-8 safe, unlike PowerShell)."""
import sys, time, json, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
import requests

B = "http://127.0.0.1:8610"

def wait_server():
    for _ in range(30):
        try:
            r = requests.get(B + "/api/health", timeout=2)
            if r.ok:
                return True
        except Exception:
            pass
        time.sleep(1)
    return False

assert wait_server(), "server not up"
print("health:", requests.get(B + "/api/health", timeout=5).json())

# 1) start a book-route job with proper UTF-8 Chinese title (resume: cached pages skip)
body = {"name": "test_vector.pdf", "route": "book", "titleCn": "纸牌控制的艺术"}
r = requests.post(B + "/api/start", json=body, timeout=15)
print("start:", r.status_code, r.json())
jid = r.json()["id"]

# 2) poll: verify logs grow INCREMENTALLY (the -u fix) and Chinese survives
seen = 0
grew_mid = False
final = None
for i in range(60):
    time.sleep(3)
    d = requests.get(B + "/api/job", params={"id": jid}, timeout=10).json()
    n = len(d.get("log", []))
    if d["status"] == "running" and n > seen:
        grew_mid = True
    seen = n
    if d["status"] != "running":
        final = d
        break
print("incremental log growth while running:", grew_mid)
assert final, "job did not finish in time"
print("final status:", final["status"], "stage:", final["stage"], "exit:", final.get("exit"))
print("delivered:", final.get("delivered"))
tail = final.get("log", [])[-5:]
for ln in tail:
    print("  |", ln[:160])
res = final.get("result") or {}
print("RESULT delivered:", res.get("delivered"))
ok_cn = "纸牌控制的艺术" in (res.get("delivered") or "")
print("Chinese title intact in RESULT:", ok_cn)

# 3) stage update round-trip (set to same value -> no behavior change)
r = requests.post(B + "/api/stage", json={"stage": "translate", "model": "qwen3.8-flash"}, timeout=10)
print("stage update:", r.status_code, r.json())
st = requests.get(B + "/api/state", timeout=10).json()
tr = st["stages"]["translate"]
print("translate model now:", tr["model"], "| chain:", [c["model"] for c in tr["chain"]])

# 4) preview endpoints for the book project
pg = requests.get(B + "/api/page", params={"proj": "test_vector", "n": 3}, timeout=10).json()
print("page3 src lines:", len(pg.get("src", [])), "trans lines:", len(pg.get("trans", [])))
img = requests.get(B + "/api/img", params={"which": "src", "proj": "test_vector", "n": 3}, timeout=30)
print("src img:", img.status_code, len(img.content), "bytes")
print("ALL UI TESTS DONE")