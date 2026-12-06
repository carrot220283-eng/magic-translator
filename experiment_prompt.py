"""A/B test: does a denser rule encoding cut translate-stage deliberation?

Output tokens are ~97.5% of the bill (analyze_routing.py). The translate stage
emits ~12.4k output tokens per page, most of it reasoning, against a 759-token
natural-language rule prefix. This tests whether the SAME constraints written
more densely reduce that deliberation without losing compliance.

Variants (mt/prompt_variants.py):
  production         current prompt (control)
  compact            dense structured spec, same constraints
  compact_direct     compact + "apply directly, do not re-check rules"
  production_direct  current prompt + that hint (isolates the hint)

Full thinking is kept ON exactly as production - capping it was already shown
to fail blind review 0:5. Pages are real ones that already have a production
translation, so the judge can compare against it.

Usage: python experiment_prompt.py [--pages 6] [--workers 2] [--project NAME]
"""
import argparse
import glob
import io
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

from mt import common, llm, prompts, prompt_variants, translate

ap = argparse.ArgumentParser()
ap.add_argument("--pages", type=int, default=6)
ap.add_argument("--workers", type=int, default=2)
ap.add_argument("--project", default=None)
ap.add_argument("--variants", default="production,compact,compact_direct,production_direct")
ap.add_argument("--offset", type=int, default=0,
                help="shift the page spread to sample different pages")
ap.add_argument("--out", default="experiment_prompt_result.json")
a = ap.parse_args()

cfg = llm.load_config()
names = [v.strip() for v in a.variants.split(",") if v.strip()]

# ---- pick a project that has both glossary and finished production译文 -------
cands = sorted(glob.glob("work/*/GLOSSARY.json"))
if a.project:
    cands = [c for c in cands if a.project in c]
proj = g = None
for c in cands:
    p = os.path.dirname(c)
    raw = common.load_json(c)
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, dict):
        continue
    if glob.glob(os.path.join(p, "trans", "p*.txt")):
        proj, g = p, raw
        break
if not proj:
    raise SystemExit("no project with GLOSSARY.json + finished trans/")
print("project:", proj)
print("glossary: keep=%d pairs=%d" % (len(g.get("keep_english") or []),
                                      len(g.get("translate_pairs") or [])))

# ---- choose prose pages: skip front matter, notes, facsimile, tiny pages ----
picked = []
for src in sorted(glob.glob(os.path.join(proj, "src", "p*.txt"))):
    base = os.path.basename(src)
    tr = os.path.join(proj, "trans", base)
    if not os.path.exists(tr):
        continue
    lines = translate.read_lines(src)
    segs, plan = translate.split_segments(lines)
    if len(segs) < 4:
        continue
    body = [s for s in segs if translate.classify(s) == "body"]
    if len(body) < 4:
        continue
    avg = sum(len(s) for s in body) / len(body)
    if avg < 60:                      # TOC / caption-only pages
        continue
    joined = " ".join(body).lower()
    if "table of contents" in joined or "[facsimile]" in joined:
        continue
    picked.append((base, lines, segs, plan, avg, len(body)))

# spread across the book rather than clustering at the front
picked.sort(key=lambda t: -t[4])
step = max(1, len(picked) // a.pages)
pages = picked[a.offset::step][:a.pages]
print("candidate prose pages: %d | testing %d" % (len(picked), len(pages)))
for base, _, segs, _, avg, nb in pages:
    print("   %s  segs=%d body=%d avglen=%.0f" % (base, len(segs), nb, avg))

prefix_sizes = {n: len(prompt_variants.build(n, g)) for n in names}
print("\nprefix chars:", json.dumps(prefix_sizes))

usage_path = os.path.join(proj, "llm_usage_experiment_prompt.jsonl")
results = []


def one(job):
    name, (base, lines, segs, plan, avg, nb) = job
    sysmsg = prompt_variants.build(name, g)
    user = prompts.translate_chat_user(segs)
    t0 = time.time()
    rec = {"variant": name, "page": base, "segments": len(segs)}
    try:
        text, model = llm.chat(cfg, "translate",
                               [{"role": "system", "content": sysmsg},
                                {"role": "user", "content": user}],
                               usage_path=usage_path,
                               tag="exp:%s:%s" % (name, base))
        rec["secs"] = round(time.time() - t0, 1)
        rec["model"] = model
        out = translate._parse_numbered(text, len(segs))
        rec["parse_ok"] = out is not None
        if out is None:
            rec["raw"] = text[:4000]
            results.append(rec)
            return rec
        trans = translate.assemble(plan, out)
        fails, warns = translate.validate_page(lines, trans)
        rec["gate_fail"] = fails
        rec["gate_warn"] = warns
        rec["trans"] = trans
        results.append(rec)
        print("  %-18s %s  %5.1fs  parse=%s fail=%d warn=%d"
              % (name, base, rec["secs"], rec["parse_ok"], len(fails), len(warns)),
              flush=True)
    except Exception as e:
        rec["error"] = "%s: %s" % (type(e).__name__, str(e)[:200])
        results.append(rec)
        print("  %-18s %s  ERROR %s" % (name, base, rec["error"]), flush=True)
    return rec


jobs = [(n, p) for p in pages for n in names]
print("\nrunning %d calls, workers=%d (full thinking, production settings)\n"
      % (len(jobs), a.workers))
with ThreadPoolExecutor(max_workers=a.workers) as ex:
    list(ex.map(one, jobs))

# ---- attach token usage from the experiment's own log -----------------------
usage = {}
if os.path.exists(usage_path):
    for line in io.open(usage_path, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        r = json.loads(line)
        tag = r.get("tag") or ""
        if tag.startswith("exp:"):
            _, v, pg = tag.split(":", 2)
            usage[(v, pg)] = r
for rec in results:
    u = usage.get((rec["variant"], rec["page"]))
    if u:
        rec["prompt_tokens"] = u.get("prompt_tokens")
        rec["completion_tokens"] = u.get("completion_tokens")
        rec["reasoning_tokens"] = u.get("reasoning_tokens")
        rec["cached_tokens"] = u.get("cached_tokens")

# ---- summary ---------------------------------------------------------------
print("\n%-18s %6s %9s %9s %9s %7s %6s" %
      ("variant", "calls", "out_tok", "reason", "secs", "fail", "warn"))
summary = {}
for n in names:
    rs = [r for r in results if r["variant"] == n and "error" not in r]
    if not rs:
        continue
    ot = sum(r.get("completion_tokens") or 0 for r in rs)
    rt = sum(r.get("reasoning_tokens") or 0 for r in rs)
    sc = sum(r.get("secs") or 0 for r in rs)
    nf = sum(len(r.get("gate_fail") or []) for r in rs)
    nw = sum(len(r.get("gate_warn") or []) for r in rs)
    summary[n] = {"calls": len(rs), "out_tok": ot, "reasoning": rt,
                  "secs": round(sc, 1), "gate_fail": nf, "gate_warn": nw,
                  "prefix_chars": prefix_sizes[n]}
    print("%-18s %6d %9d %9d %9.1f %7d %6d" % (n, len(rs), ot, rt, sc, nf, nw))

base = summary.get("production")
if base and base["out_tok"]:
    print("\nvs production:")
    for n, s in summary.items():
        if n == "production":
            continue
        print("  %-18s out %+6.1f%%  reasoning %+6.1f%%  time %+6.1f%%"
              % (n, 100.0 * (s["out_tok"] / base["out_tok"] - 1),
                 100.0 * (s["reasoning"] / base["reasoning"] - 1) if base["reasoning"] else 0,
                 100.0 * (s["secs"] / base["secs"] - 1)))

out = {"project": proj, "prefix_chars": prefix_sizes, "summary": summary,
       "pages": [p[0] for p in pages], "results": results}
io.open(a.out, "w", encoding="utf-8").write(
    json.dumps(out, ensure_ascii=False, indent=2))
print("\nwrote " + a.out)