"""Real cost/routing analysis from the on-disk usage logs. No invented numbers."""
import glob
import io
import json
from collections import defaultdict

from mt import common, llm

cfg = llm.load_config()
pricing = common.get_pricing(cfg)

rows = []
for f in glob.glob("work/*/llm_usage.jsonl"):
    proj = f.split("\\")[1] if "\\" in f else f.split("/")[1]
    for line in io.open(f, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        r = json.loads(line)
        r["_proj"] = proj
        rows.append(r)

ok = [r for r in rows if r.get("ok")]
bad = [r for r in rows if not r.get("ok")]
print("records=%d ok=%d failed=%d projects=%d"
      % (len(rows), len(ok), len(bad), len({r["_proj"] for r in rows})))
print("fields present:", sorted({k for r in rows for k in r}))
print("has cached_tokens field:", any("cached_tokens" in r for r in rows))

agg = defaultdict(lambda: {"n": 0, "in": 0, "out": 0, "cost": 0.0, "secs": 0.0})
for r in ok:
    k = (r["stage"], r["model"])
    a = agg[k]
    a["n"] += 1
    a["in"] += r.get("prompt_tokens") or 0
    a["out"] += r.get("completion_tokens") or 0
    a["secs"] += r.get("elapsed_s") or 0
    a["cost"] += common.model_cost(r["model"], r.get("prompt_tokens") or 0,
                                   r.get("completion_tokens") or 0, pricing)

print("\n%-14s %-18s %6s %12s %12s %10s %9s" %
      ("stage", "model", "calls", "input", "output", "cost CNY", "avg s"))
tot_in = tot_out = tot_cost = 0
for (stage, model), a in sorted(agg.items(), key=lambda kv: -kv[1]["cost"]):
    print("%-14s %-18s %6d %12d %12d %10.4f %9.1f"
          % (stage, model, a["n"], a["in"], a["out"], a["cost"], a["secs"] / a["n"]))
    tot_in += a["in"]; tot_out += a["out"]; tot_cost += a["cost"]
print("%-14s %-18s %6d %12d %12d %10.4f" % ("TOTAL", "", len(ok), tot_in, tot_out, tot_cost))
print("output share of all tokens: %.1f%%" % (100.0 * tot_out / (tot_in + tot_out)))

# ---- counterfactual: what if translate used the strongest model instead? ----
tr = [r for r in ok if r["stage"] == "translate"]
tr_in = sum(r.get("prompt_tokens") or 0 for r in tr)
tr_out = sum(r.get("completion_tokens") or 0 for r in tr)
tr_cost = sum(common.model_cost(r["model"], r.get("prompt_tokens") or 0,
                                r.get("completion_tokens") or 0, pricing) for r in tr)
print("\n--- translate stage: %d calls, in=%d out=%d, actual CNY %.4f ---"
      % (len(tr), tr_in, tr_out, tr_cost))
for alt in ("qwen4-max", "qwen3.8-max", "qwen-plus", "qwen3.7-flash"):
    if alt not in pricing:
        continue
    c = common.model_cost(alt, tr_in, tr_out, pricing)
    print("  if all translate -> %-14s CNY %9.4f  (%.1fx actual)"
          % (alt, c, c / tr_cost if tr_cost else 0))

# whole book on the strongest model (unfair but illustrative upper bound)
allmax = common.model_cost("qwen4-max", tot_in, tot_out, pricing)
print("  if EVERY stage -> qwen4-max: CNY %.2f vs actual %.2f" % (allmax, tot_cost))

# ---- prompt shape: how much of each translate call is a reusable prefix? ----
ins = sorted(r.get("prompt_tokens") or 0 for r in tr)
if ins:
    def pct(p):
        return ins[min(len(ins) - 1, int(len(ins) * p))]
    print("\ntranslate input tokens: min=%d p10=%d p50=%d p90=%d max=%d"
          % (ins[0], pct(.1), pct(.5), pct(.9), ins[-1]))

# measure the actual fixed prefix (system prompt + rules + glossary) in tokens
import os
from mt import prompts
g = None
for cand in glob.glob("work/*/GLOSSARY.json"):
    raw = common.load_json(cand)
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        g = raw
        break
if g:
    sysmsg = prompts.translate_chat_system(g)
    print("fixed system prompt chars=%d (glossary keep=%d pairs=%d)"
          % (len(sysmsg), len(g.get("keep_english") or []), len(g.get("translate_pairs") or [])))
    print("  (prefix token count + cache hit measured live by probe_cache.py)")

print("\nper-project cost:")
pc = defaultdict(float)
pn = defaultdict(int)
for r in ok:
    pc[r["_proj"]] += common.model_cost(r["model"], r.get("prompt_tokens") or 0,
                                        r.get("completion_tokens") or 0, pricing)
    pn[r["_proj"]] += 1
for p, c in sorted(pc.items(), key=lambda kv: -kv[1]):
    print("  %-62s %5d calls  CNY %8.4f" % (p[:62], pn[p], c))