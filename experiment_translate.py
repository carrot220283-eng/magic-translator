# -*- coding: utf-8 -*-
"""Compare translate-stage models on keep-English term preservation."""
import copy, io, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mt import llm, translate, common

ROOT = os.path.dirname(os.path.abspath(__file__))
cfg = llm.load_config(os.path.join(ROOT, "config.json"))
proj = os.path.join(ROOT, "work", "test_scan")
g = common.load_json(os.path.join(proj, "GLOSSARY.json"))
src = translate.read_lines(os.path.join(proj, "src", "p0004.txt"))
usage = os.path.join(proj, "experiment_usage.jsonl")

MODELS = ["qwen-flash", "qwen3.7-flash", "qwen3.8-flash", "qwen-plus", "qwen4-max"]
keep = [t for t in g["keep_english"] if t in " ".join(src).lower()]
print("source body lines:", len([l for l in src if translate.classify(l) == "body"]))
print("keep terms present in source:", keep)
print("=" * 70)
for m in MODELS:
    c = copy.deepcopy(cfg)
    c["stages"]["translate"]["model"] = m
    c["stages"]["translate"]["fallbacks"] = []
    c["stages"]["translate"]["mode"] = "chat"
    try:
        trans, model = translate.translate_page(c, src, g, usage_path=usage, tag="exp:" + m)
    except Exception as e:
        print("[%s] ERROR %s" % (m, e)); continue
    joined = "\n".join(trans)
    present = [t for t in keep if t in joined.lower()]
    print("\n### %s  (kept %d/%d: %s)" % (m, len(present), len(keep), present))
    for ln in trans:
        print("   " + ln)