"""Same-quality-cheaper test: alternative translation models, FULL thinking.

The thinking-cap experiment showed that cutting reasoning breaks style
compliance. This one keeps reasoning intact and asks a different question:
can another model produce the same quality for less money / less time?

Uses the same prose pages that already have a production translation
(qwen3.8-flash, full thinking) as a free real baseline. Runs the pipeline's
own gate on every candidate, then a blind strong-model comparison.
Nothing is written into the project; the running job is untouched.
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
from mt import common, llm, prompts, translate  # noqa: E402
from experiment_thinking2 import PROJ, prose_pages  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
CANDIDATES = ["qwen3.7-flash", "qwen-flash", "qwen-plus", "deepseek-v4.1-flash"]
WORKERS = 2          # stay gentle: the production job is translating right now

JUDGE = """你是魔术书籍中文译本的终审编辑。同一页英文原文有两个中文译本 A 和 B，请盲评。

体例规则（据此判断，不要凭个人偏好）：
1. 魔术手法名/招式名（如 faro shuffle、pass、palm、dribble、false count、push off）保留英文。
2. 书名、人名、出版商名保留英文。
3. 普通英文词（face up、cut、reversed、ambitious 作形容词时）必须译成中文，不得中英夹杂。
4. 标点用全角：，“”——……。ASCII 直引号 " 和 ' 是违规；弯引号‘’“”不算违规。
5. 不得漏译整句或整个从句。
6. 忠实教学口吻，不增删内容。

只输出 JSON，不要别的：
{"better":"A"|"B"|"tie","margin":"clear"|"slight","reason":"不超过60字",
 "a_issues":["最多3条"],"b_issues":["最多3条"]}
若两者都合规且质量相当，判 tie。"""


def call(cfg, messages, model, extra=None):
    s = cfg["stages"]["translate"]
    prov = cfg["providers"][s.get("provider", "maas")]
    payload = {"model": model, "messages": messages,
               "temperature": s.get("temperature", 0),
               "max_tokens": s.get("max_tokens", 8192)}
    payload.update(extra or {})
    t0 = time.time()
    try:
        r = requests.post(prov["base_url"].rstrip("/") + "/chat/completions",
                          headers={"Authorization": "Bearer " + llm.provider_key(cfg, "maas"),
                                   "Content-Type": "application/json"},
                          json=payload, timeout=600)
    except Exception as e:  # noqa: BLE001
        return None, round(time.time() - t0, 1), 0, 0, str(e)[:160]
    el = round(time.time() - t0, 1)
    if r.status_code != 200:
        return None, el, 0, 0, "HTTP %d %s" % (r.status_code, r.text[:160])
    j = r.json()
    u = j.get("usage") or {}
    return (j["choices"][0]["message"].get("content") or "").strip(), el, \
        u.get("prompt_tokens") or 0, u.get("completion_tokens") or 0, None


def judge_one(cfg, src_text, prod_text, cand_text, label, seed):
    a_is_prod = random.Random(seed).random() < 0.5
    A, B = (prod_text, cand_text) if a_is_prod else (cand_text, prod_text)
    um = "英文原文：\n" + src_text + "\n\n译本 A：\n" + A + "\n\n译本 B：\n" + B
    txt, el, _, _, err = call(cfg, [{"role": "system", "content": JUDGE},
                                    {"role": "user", "content": um}], "qwen4-max")
    if txt is None:
        return {"error": err}
    m = re.search(r"\{.*\}", txt, re.S)
    if not m:
        return {"error": "no json", "raw": txt[:200]}
    try:
        j = json.loads(m.group(0))
    except Exception:  # noqa: BLE001
        return {"error": "parse", "raw": txt[:200]}
    b = j.get("better")
    if b == "tie":
        j["winner"] = "tie"
    elif b == "A":
        j["winner"] = "production" if a_is_prod else label
    elif b == "B":
        j["winner"] = label if a_is_prod else "production"
    j["a_was"] = "production" if a_is_prod else label
    j["elapsed_s"] = el
    return j


def main():
    cfg = llm.load_config(os.path.join(ROOT, "config.json"))
    g = json.load(io.open(os.path.join(PROJ, "GLOSSARY.json"), encoding="utf-8"))
    pricing = common.get_pricing(cfg)
    base_model = cfg["stages"]["translate"]["model"]
    pages = prose_pages(3)
    print("baseline:", base_model, "| candidates:", CANDIDATES)
    print("pages:", [os.path.basename(p[0]) for p in pages])
    results = []
    for pi, (sp, tp, nseg, chars) in enumerate(pages):
        src_lines = translate.read_lines(sp)
        prod_lines = translate.read_lines(tp)
        segs, plan = translate.split_segments(src_lines)
        messages = [{"role": "system", "content": prompts.translate_chat_system(g)},
                    {"role": "user", "content": prompts.translate_chat_user(segs)}]
        prod_text = "\n".join(prod_lines)
        src_text = "\n".join(segs)
        print("=" * 78)
        print(os.path.basename(sp), "segs:", nseg, "chars:", chars)
        rec = {"page": os.path.basename(sp), "src": sp, "segs": nseg,
               "production": {"model": base_model, "text": prod_text},
               "candidates": {}}

        def work(model):
            txt, el, pin, pout, err = call(cfg, messages, model)
            if txt is None:
                return model, {"error": err, "elapsed_s": el}
            parsed = translate._parse_numbered(txt, len(segs))
            if parsed is None:
                return model, {"parse_ok": False, "elapsed_s": el,
                               "in_tokens": pin, "out_tokens": pout}
            cand = translate.assemble(plan, parsed)
            f, w = translate.validate_page(src_lines, cand)
            cost = common.model_cost(model, pin, pout, pricing)
            return model, {"parse_ok": True, "elapsed_s": el, "in_tokens": pin,
                           "out_tokens": pout, "cost_cny": round(cost, 4),
                           "fails": f, "warns": w, "text": "\n".join(cand)}

        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            for model, r in ex.map(work, CANDIDATES):
                rec["candidates"][model] = r
                if r.get("parse_ok"):
                    print("  %-20s %6.1fs in=%-6d out=%-6d ¥%-7s gate FAIL=%d warn=%d %s"
                          % (model, r["elapsed_s"], r["in_tokens"], r["out_tokens"],
                             r["cost_cny"], len(r["fails"]), len(r["warns"]),
                             (r["fails"][:2] or "")))
                else:
                    print("  %-20s %6.1fs %s" % (model, r.get("elapsed_s", 0),
                                                 r.get("error") or "PARSE FAIL"))

        def jwork(item):
            model, r = item
            return model, judge_one(cfg, src_text, prod_text, r["text"], model,
                                    2000 + pi * 31 + abs(hash(model)) % 89)

        todo = [(m, r) for m, r in rec["candidates"].items() if r.get("parse_ok")]
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            for model, j in ex.map(jwork, todo):
                rec["candidates"][model]["judge"] = j
                print("    judge %-20s -> %-20s %-6s %s"
                      % (model, j.get("winner", j.get("error", "?")),
                         j.get("margin", ""), (j.get("reason") or "")[:66]))
        results.append(rec)
    out = os.path.join(ROOT, "models_experiment.json")
    io.open(out, "w", encoding="utf-8").write(json.dumps(results, ensure_ascii=False, indent=1))
    print("=" * 78)
    for model in CANDIDATES:
        rs = [r["candidates"].get(model) or {} for r in results]
        ok = [r for r in rs if r.get("parse_ok")]
        wins = sum(1 for r in ok if (r.get("judge") or {}).get("winner") == model)
        prodw = sum(1 for r in ok if (r.get("judge") or {}).get("winner") == "production")
        ties = sum(1 for r in ok if (r.get("judge") or {}).get("winner") == "tie")
        if not ok:
            print("%-20s no usable output" % model)
            continue
        print("%-20s avg %5.1fs  avg out=%-6d avg ¥%-7s wins=%d prod_wins=%d tie=%d gateFAIL=%d"
              % (model, sum(r["elapsed_s"] for r in ok) / len(ok),
                 sum(r["out_tokens"] for r in ok) // len(ok),
                 round(sum(r["cost_cny"] for r in ok) / len(ok), 4),
                 wins, prodw, ties, sum(len(r["fails"]) for r in ok)))
    print("saved:", out)


if __name__ == "__main__":
    main()