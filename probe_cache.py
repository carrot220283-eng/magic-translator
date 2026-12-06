"""Measure the REAL prefix-cache behaviour of the translate stage.

The usage logs never recorded cached_tokens, so the hit rate cannot be read
from history. This probe replays the actual production prompt shape against
the live API and reports what the gateway itself returns.
"""
import glob
import io
import json
import time

import requests

from mt import common, llm, prompts

cfg = llm.load_config()
prov = cfg["providers"]["maas"]
base = prov["base_url"].rstrip("/")
key = llm.provider_key(cfg, "maas")
model = cfg["stages"]["translate"]["model"]

# real glossary + real source pages, exactly as the pipeline builds them
g = None
for cand in glob.glob("work/*/GLOSSARY.json"):
    raw = common.load_json(cand)
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        g = raw
        gpath = cand
        break
if not g:
    raise SystemExit("no GLOSSARY.json found")

proj = gpath.replace("\\GLOSSARY.json", "").replace("/GLOSSARY.json", "")
# dual route stores src/pNNNN.txt (one paragraph per line); book route stores
# src/pNNNN.json ({paras:{id:en}}). Support both.
srcs = sorted(glob.glob(proj + "/src/p*.txt"))
route = "dual"
if not srcs:
    srcs = sorted(glob.glob(proj + "/src/p*.json"))
    route = "book"
print("project:", proj, "| route:", route, "| src files:", len(srcs))
print("model:", model, "| glossary keep=%d pairs=%d"
      % (len(g.get("keep_english") or []), len(g.get("translate_pairs") or [])))

sysmsg = (prompts.translate_chat_system(g) if route == "dual"
          else prompts.translate_ids_system(g))


def build_user(path):
    if route == "dual":
        lines = [l.rstrip("\n") for l in io.open(path, encoding="utf-8")]
        segs = [l for l in lines if l.strip()]
        return prompts.translate_chat_user(segs)
    page = common.load_json(path)
    if isinstance(page, str):
        page = json.loads(page)
    return prompts.translate_ids_user(list((page.get("paras") or {}).items()))


def call(user, tag):
    # Cache hit depends only on the INPUT prefix, not on how much the model
    # writes back. Cap the output and disable thinking so the probe is fast and
    # cheap; the prompt sent is byte-identical to production.
    payload = {"model": model,
               "messages": [{"role": "system", "content": sysmsg},
                            {"role": "user", "content": user}],
               "temperature": cfg["stages"]["translate"].get("temperature", 0.3),
               "max_tokens": 200,
               "enable_thinking": False}
    t0 = time.time()
    r = requests.post(base + "/chat/completions",
                      headers={"Authorization": "Bearer " + key,
                               "Content-Type": "application/json"},
                      json=payload, timeout=300, proxies={"http": None, "https": None})
    dt = time.time() - t0
    if r.status_code != 200:
        return {"tag": tag, "http": r.status_code, "err": r.text[:200]}
    d = r.json()
    u = d.get("usage") or {}
    det = u.get("prompt_tokens_details") or {}
    cd = u.get("completion_tokens_details") or {}
    pt = u.get("prompt_tokens") or 0
    ct = det.get("cached_tokens") or 0
    return {"tag": tag, "secs": round(dt, 1), "prompt": pt,
            "cached": ct, "hit_pct": round(100.0 * ct / pt, 1) if pt else 0,
            "completion": u.get("completion_tokens"),
            "reasoning": cd.get("reasoning_tokens")}


# 1) token size of the fixed prefix alone (system + a minimal user turn)
print("\n[1] fixed prefix size")
r = call("L001| ok", "prefix-only")
print("   ", json.dumps(r, ensure_ascii=False))

# 2) replay real pages sequentially, exactly like the pipeline does
print("\n[2] sequential real pages (workers=1 equivalent)")
seq = []
for p in srcs[:6]:
    user = build_user(p)
    if not user:
        continue
    r = call(user, p.replace("\\", "/").split("/")[-1])
    seq.append(r)
    print("   ", json.dumps(r, ensure_ascii=False))

# 3) same page twice in a row -> does an identical request hit the cache?
print("\n[3] identical request repeated (best-case cache)")
if srcs:
    user = build_user(srcs[0])
    for i in range(2):
        r = call(user, "repeat-%d" % (i + 1))
        print("   ", json.dumps(r, ensure_ascii=False))

hits = [r["hit_pct"] for r in seq if "hit_pct" in r]
if hits:
    print("\nsequential pages: mean hit %.1f%%  min %.1f%%  max %.1f%%"
          % (sum(hits) / len(hits), min(hits), max(hits)))
tot_p = sum(r.get("prompt") or 0 for r in seq)
tot_c = sum(r.get("cached") or 0 for r in seq)
print("aggregate over %d pages: prompt=%d cached=%d -> %.1f%%"
      % (len(seq), tot_p, tot_c, 100.0 * tot_c / tot_p if tot_p else 0))

out = {"model": model, "prefix_probe": r, "sequential": seq}
io.open("probe_cache_result.json", "w", encoding="utf-8").write(
    json.dumps(out, ensure_ascii=False, indent=2))
print("\nwrote probe_cache_result.json")