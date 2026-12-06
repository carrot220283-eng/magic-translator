"""Channel cost comparison: Aliyun-route relay vs DeepSeek official.

Same pages, same glossary, same prompt, full thinking on both sides. Measures
real tokens and latency, runs the pipeline gate, blind-judges against the
production translation, then prices each channel under ITS OWN peak calendar:

  maas / Bailian : peak 08:00-22:00 daily      -> 2 / 8 CNY per 1M
  deepseek direct: peak Mon-Fri 09-12, 14-18  -> 2 / 8, else half (1 / 4)

Also probes DeepSeek's `effort` knob (low/high/max) as a possible saving.
Nothing is written into the project.
"""
import io
import json
import os
import random
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mt import common, llm, prompts, schedule, translate  # noqa: E402
from experiment_thinking2 import PROJ, prose_pages  # noqa: E402
from experiment_models import JUDGE  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
WORKERS = 2

# (label, provider, model, extra)
ARMS = [
    ("relay-deepseek", "maas", "deepseek-v4.1-flash", {}),
    ("ds-direct", "deepseek_official", "deepseek-flash", {}),
    ("ds-direct-effort-low", "deepseek_official", "deepseek-flash", {"effort": "low"}),
]

# CNY per 1M tokens, (input, output), peak and off-peak
PRICE = {
    "maas": {"peak": (2.0, 8.0), "off": (1.0, 4.0)},
    "deepseek_official": {"peak": (2.0, 8.0), "off": (1.0, 4.0)},
}


def call(cfg, messages, provider, model, extra):
    s = cfg["stages"]["translate"]
    prov = cfg["providers"][provider]
    payload = {"model": model, "messages": messages,
               "temperature": s.get("temperature", 0),
               "max_tokens": s.get("max_tokens", 8192)}
    payload.update(extra or {})
    t0 = time.time()
    try:
        r = requests.post(prov["base_url"].rstrip("/") + "/chat/completions",
                          headers={"Authorization": "Bearer " + llm.provider_key(cfg, provider),
                                   "Content-Type": "application/json"},
                          json=payload, timeout=600)
    except Exception as e:  # noqa: BLE001
        return None, round(time.time() - t0, 1), 0, 0, str(e)[:180]
    el = round(time.time() - t0, 1)
    if r.status_code != 200:
        return None, el, 0, 0, "HTTP %d %s" % (r.status_code, r.text[:180])
    j = r.json()
    u = j.get("usage") or {}
    return (j["choices"][0]["message"].get("content") or "").strip(), el, \
        u.get("prompt_tokens") or 0, u.get("completion_tokens") or 0, None


def price_of(provider, pin, pout, offpeak):
    pi, po = PRICE[provider]["off" if offpeak else "peak"]
    return pin / 1e6 * pi + pout / 1e6 * po


def main():
    cfg = llm.load_config(os.path.join(ROOT, "config.json"))
    g = json.load(io.open(os.path.join(PROJ, "GLOSSARY.json"), encoding="utf-8"))
    pages = prose_pages(3)
    st = schedule.describe(cfg)
    print("now:", st["now"], st["weekday"])
    for row in st["providers"]:
        print("  %-18s offpeak_now=%s" % (row["provider"], row["offpeak_now"]))
    off = {r["provider"]: r["offpeak_now"] for r in st["providers"]}
    print("pages:", [os.path.basename(p[0]) for p in pages])
    results = []
    for pi, (sp, tp, nseg, chars) in enumerate(pages):
        src_lines = translate.read_lines(sp)
        prod_lines = translate.read_lines(tp)
        segs, plan = translate.split_segments(src_lines)
        messages = [{"role": "system", "content": prompts.translate_chat_system(g)},
                    {"role": "user", "content": prompts.translate_chat_user(segs)}]
        prod_text, src_text = "\n".join(prod_lines), "\n".join(segs)
        print("=" * 80)
        print(os.path.basename(sp), "segs:", nseg, "chars:", chars)
        rec = {"page": os.path.basename(sp), "production": prod_text, "arms": {}}

        def work(arm):
            label, provider, model, extra = arm
            txt, el, pin, pout, err = call(cfg, messages, provider, model, extra)
            if txt is None:
                return label, {"error": err, "elapsed_s": el}
            parsed = translate._parse_numbered(txt, len(segs))
            if parsed is None:
                return label, {"parse_ok": False, "elapsed_s": el,
                               "in_tokens": pin, "out_tokens": pout,
                               "raw_head": txt[:200]}
            cand = translate.assemble(plan, parsed)
            f, w = translate.validate_page(src_lines, cand)
            return label, {"parse_ok": True, "provider": provider, "model": model,
                           "extra": extra, "elapsed_s": el, "in_tokens": pin,
                           "out_tokens": pout, "fails": f, "warns": w,
                           "cost_now": round(price_of(provider, pin, pout, off[provider]), 5),
                           "cost_peak": round(price_of(provider, pin, pout, False), 5),
                           "cost_off": round(price_of(provider, pin, pout, True), 5),
                           "text": "\n".join(cand)}

        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            for label, r in ex.map(work, ARMS):
                rec["arms"][label] = r
                if r.get("parse_ok"):
                    print("  %-22s %6.1fs in=%-5d out=%-6d now=Y%-7s peak=Y%-7s off=Y%-7s F=%d W=%d"
                          % (label, r["elapsed_s"], r["in_tokens"], r["out_tokens"],
                             r["cost_now"], r["cost_peak"], r["cost_off"],
                             len(r["fails"]), len(r["warns"])))
                else:
                    print("  %-22s %6.1fs %s" % (label, r.get("elapsed_s", 0),
                                                 r.get("error") or "PARSE FAIL"))

        def jwork(item):
            label, r = item
            a_is_prod = random.Random(3000 + pi * 41 + abs(hash(label)) % 89).random() < 0.5
            A, B = (prod_text, r["text"]) if a_is_prod else (r["text"], prod_text)
            um = "英文原文：\n" + src_text + "\n\n译本 A：\n" + A + "\n\n译本 B：\n" + B
            txt, el, _, _, err = call(cfg, [{"role": "system", "content": JUDGE},
                                            {"role": "user", "content": um}],
                                      "maas", "qwen4-max", {})
            if txt is None:
                return label, {"error": err}
            m = re.search(r"\{.*\}", txt, re.S)
            if not m:
                return label, {"error": "no json", "raw": txt[:200]}
            try:
                j = json.loads(m.group(0))
            except Exception:  # noqa: BLE001
                return label, {"error": "parse", "raw": txt[:200]}
            b = j.get("better")
            j["winner"] = ("tie" if b == "tie" else
                           ("production" if a_is_prod else label) if b == "A" else
                           (label if a_is_prod else "production"))
            return label, j

        todo = [(l, r) for l, r in rec["arms"].items() if r.get("parse_ok")]
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            for label, j in ex.map(jwork, todo):
                rec["arms"][label]["judge"] = j
                print("    judge %-22s -> %-22s %-6s %s"
                      % (label, j.get("winner", j.get("error", "?")),
                         j.get("margin", ""), (j.get("reason") or "")[:60]))
        results.append(rec)
    out = os.path.join(ROOT, "channels_experiment.json")
    io.open(out, "w", encoding="utf-8").write(json.dumps(results, ensure_ascii=False, indent=1))
    print("=" * 80)
    base = None
    for label, _, _, _ in ARMS:
        rs = [r["arms"].get(label) or {} for r in results]
        ok = [r for r in rs if r.get("parse_ok")]
        if not ok:
            print("%-22s no usable output" % label)
            continue
        n = len(ok)
        avg = lambda k: sum(r[k] for r in ok) / n  # noqa: E731
        wins = sum(1 for r in ok if (r.get("judge") or {}).get("winner") == label)
        pw = sum(1 for r in ok if (r.get("judge") or {}).get("winner") == "production")
        print("%-22s %5.1fs out=%-6d now=Y%.4f peak=Y%.4f off=Y%.4f  wins=%d prod=%d"
              % (label, avg("elapsed_s"), avg("out_tokens"), avg("cost_now"),
                 avg("cost_peak"), avg("cost_off"), wins, pw))
        if label == "relay-deepseek":
            base = avg("cost_now")
    print("saved:", out)


if __name__ == "__main__":
    main()