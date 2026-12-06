# -*- coding: utf-8 -*-
"""Shared helpers: glossary freeze, usage accounting, reports, delivery names."""
import io
import json
import os
import re
import time

from . import llm, prompts
from .workers import say


def load_json(path, default=None):
    if os.path.exists(path):
        with io.open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


def parse_json_reply(text):
    t = text.strip()
    t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    a, b = t.find("{"), t.rfind("}")
    if a >= 0 and b > a:
        return json.loads(t[a:b + 1])
    raise ValueError("no JSON object in reply")


def get_glossary(cfg, proj, sample_text, usage_path, force=False):
    """Frozen book-wide glossary. Created once, reused on every later run."""
    gj = os.path.join(proj, "GLOSSARY.json")
    if os.path.exists(gj) and not force:
        return load_json(gj)
    text, model = llm.chat(cfg, "glossary",
                           [{"role": "system", "content": prompts.GLOSSARY_SYSTEM},
                            {"role": "user", "content": prompts.GLOSSARY_USER.format(sample=sample_text)}],
                           usage_path=usage_path, tag="glossary")
    try:
        g = parse_json_reply(text)
    except Exception:
        text, model = llm.chat(cfg, "glossary",
                               [{"role": "system", "content": prompts.GLOSSARY_SYSTEM},
                                {"role": "user", "content": prompts.GLOSSARY_USER.format(sample=sample_text)},
                                {"role": "user", "content": "Output STRICT JSON only."}],
                               usage_path=usage_path, tag="glossary:retry")
        g = parse_json_reply(text)
    g.setdefault("keep_english", [])
    g.setdefault("translate_pairs", [])
    g.setdefault("notes", "")
    g["keep_english"] = [str(t).strip() for t in g["keep_english"] if str(t).strip()][:80]
    g["translate_pairs"] = [p for p in g["translate_pairs"]
                            if isinstance(p, dict) and p.get("source") and p.get("target")][:40]
    save_json(gj, g)
    md = ["# 术语表（冻结）", "", "模型：%s" % model, "",
          "## 保留英文（全书统一）", ", ".join(g["keep_english"]) or "（无）", "",
          "## 固定译法"]
    md += ["- %s → %s" % (p["source"], p["target"]) for p in g["translate_pairs"]]
    md += ["", "## 说明", g.get("notes", "")]
    with io.open(os.path.join(proj, "GLOSSARY.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(md) + "\n")
    say("glossary frozen: %d keep-english, %d pairs (%s)"
        % (len(g["keep_english"]), len(g["translate_pairs"]), model))
    return g


def usage_summary(usage_path):
    per, tot = {}, {"calls": 0, "ok": 0, "prompt": 0, "completion": 0}
    if not os.path.exists(usage_path):
        return per, tot
    with io.open(usage_path, encoding="utf-8") as f:
        for ln in f:
            try:
                r = json.loads(ln)
            except Exception:
                continue
            k = "%s/%s" % (r.get("stage"), r.get("model"))
            e = per.setdefault(k, {"calls": 0, "ok": 0, "prompt": 0, "completion": 0,
                                   "seconds": 0.0, "provider": r.get("provider") or "",
                                   "prompt_peak": 0, "completion_peak": 0,
                                   "prompt_off": 0, "completion_off": 0})
            e["calls"] += 1
            tot["calls"] += 1
            if r.get("ok"):
                e["ok"] += 1
                tot["ok"] += 1
            pin = r.get("prompt_tokens") or 0
            pout = r.get("completion_tokens") or 0
            e["prompt"] += pin
            e["completion"] += pout
            # Split by the tariff actually in force at call time, so a job that
            # straddles a peak boundary is priced correctly on both sides.
            if r.get("offpeak"):
                e["prompt_off"] += pin
                e["completion_off"] += pout
            else:
                e["prompt_peak"] += pin
                e["completion_peak"] += pout
            e["seconds"] += r.get("elapsed_s") or 0
            tot["prompt"] += pin
            tot["completion"] += pout
    return per, tot


# Reference unit prices in CNY per 1M tokens (input, output), Aliyun Bailian
# domestic <=32K tier. The gateway's own model names are priced by analogy to
# the matching tier; override per model in config.json runtime.pricing.
DEFAULT_PRICING = {
    "qwen3-vl-plus": [1.5, 12.0],
    "qwen3.5-ocr": [1.5, 12.0],
    "qwen-vl-ocr": [1.5, 12.0],
    "qwen3-vl-flash": [0.375, 3.0],
    "qwen3.8-flash": [0.15, 1.5],
    "qwen3.7-flash": [0.15, 1.5],
    "qwen-flash": [0.15, 1.5],
    "qwen-plus": [0.8, 2.0],
    "qwen4-max": [2.5, 10.0],
    "qwen3.8-max": [2.5, 10.0],
    "qwen3-max": [2.5, 10.0],
    "deepseek-v4-pro": [9.0, 27.0],
    # DeepSeek Flash, PEAK tariff. Both the official API and the Bailian/relay
    # route list the same numbers (2 / 8 CNY per 1M, cache-miss input / output);
    # what differs is the peak CALENDAR, not the price. Off-peak is exactly half
    # -> see OFFPEAK_PRICING. Official model name is `deepseek-flash`; the older
    # `deepseek-v4-flash` / relay `deepseek-v4.1-flash` are served by the same
    # DeepSeek-V4.1-Flash-1017 weights and billed at Flash rates.
    "deepseek-flash": [2.0, 8.0],
    "deepseek-v4-flash": [2.0, 8.0],
    "deepseek-v4.1-flash": [2.0, 8.0],
    "deepseek-v4.1-flash-1017": [2.0, 8.0],
    "qwen3-coder-flash": [0.15, 1.5],
}

# Half-price tariffs, keyed by model. Only models that actually publish an
# off-peak rate belong here: for everything else the peak price applies around
# the clock, and guessing a discount would silently understate the bill.
#   DeepSeek official: peak = Beijing Mon-Fri 09-12 & 14-18, excluding Chinese
#     public holidays; weekends and holidays are off-peak ALL DAY.
#   Bailian / relay:   peak = 08:00-22:00 every day.
OFFPEAK_PRICING = {
    "deepseek-flash": [1.0, 4.0],
    "deepseek-v4-flash": [1.0, 4.0],
    "deepseek-v4.1-flash": [1.0, 4.0],
    "deepseek-v4.1-flash-1017": [1.0, 4.0],
    "deepseek-v4-pro": [4.5, 13.5],
}


def get_pricing(cfg):
    rt = (cfg or {}).get("runtime", {}) or {}
    p = dict(DEFAULT_PRICING)
    for m, v in (rt.get("pricing") or {}).items():
        if isinstance(v, (list, tuple)) and len(v) >= 2:
            p[m] = [float(v[0]), float(v[1])]
    return p


def get_offpeak_pricing(cfg):
    """Half-price table; runtime.pricing_offpeak overrides per model."""
    rt = (cfg or {}).get("runtime", {}) or {}
    p = dict(OFFPEAK_PRICING)
    for m, v in (rt.get("pricing_offpeak") or {}).items():
        if isinstance(v, (list, tuple)) and len(v) >= 2:
            p[m] = [float(v[0]), float(v[1])]
    return p


def model_cost(model, prompt, completion, pricing):
    pi, po = pricing.get(model, [0.0, 0.0])
    return (prompt or 0) / 1e6 * pi + (completion or 0) / 1e6 * po


def usage_cost(per, pricing, offpeak_pricing=None):
    """per = usage_summary's per dict keyed 'stage/model'. Returns total CNY.

    Tokens recorded while off-peak are billed at the half-price tariff when one
    is published for that model; everything else uses the peak table. Rows from
    before the peak/off split was recorded fall back to the peak price, which is
    the conservative direction (never under-reports a bill).
    """
    off = offpeak_pricing or {}
    total = 0.0
    for k, e in per.items():
        model = k.split("/", 1)[1] if "/" in k else k
        pi, po = pricing.get(model, [0.0, 0.0])
        oi, oo = off.get(model, (pi, po))
        pp = e.get("prompt_peak")
        pc = e.get("completion_peak")
        if pp is None and pc is None:      # legacy row: no split recorded
            pp, pc = e.get("prompt", 0), e.get("completion", 0)
        total += (pp or 0) / 1e6 * pi + (pc or 0) / 1e6 * po
        total += (e.get("prompt_off", 0) or 0) / 1e6 * oi
        total += (e.get("completion_off", 0) or 0) / 1e6 * oo
    return total


def estimate_cost(done_pages, done_cost, total_pages):
    """Project full-book cost from the measured per-page rate of finished pages.
    Returns (per_page, full_estimate, remaining_estimate) or None if no basis."""
    if not done_pages or done_pages <= 0 or not total_pages:
        return None
    per_page = (done_cost or 0.0) / done_pages
    full = per_page * total_pages
    remaining = per_page * max(0, total_pages - done_pages)
    return per_page, full, remaining


def unique_deliver_name(dest, base):
    """Never overwrite an existing deliverable without asking: pick a fresh name."""
    stem = os.path.splitext(base)[0]
    final = os.path.join(dest, stem + ".pdf")
    if not os.path.exists(final):
        return base
    tag = time.strftime("%Y%m%d-%H%M%S")
    return "%s（%s）.pdf" % (stem, tag)


def write_report(proj, title, lines):
    path = os.path.join(proj, "REPORT.md")
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("# %s\n\n" % title)
        f.write("\n".join(lines) + "\n")
    return path
