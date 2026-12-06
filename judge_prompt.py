"""Blind judging of prompt-variant output against the SHIPPED production text.

Reference is the real trans/pNNNN.txt that went into the delivered PDF, not a
re-run - so the question answered is "is the new prompt as good as what we
already shipped?". The re-run `production` variant is included as a control:
it should mostly tie, which calibrates how much noise the judge has.

A/B position is randomized per page AND per variant with a stable seed
(crc32, not hash() - hash() is salted per process and would not reproduce).
"""
import argparse
import io
import json
import os
import random
import re
import sys
import time
import zlib
from concurrent.futures import ThreadPoolExecutor

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mt import common, llm, translate  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))

JUDGE = """你是魔术书籍中文译本的终审编辑。同一页英文原文有两个中文译本 A 和 B，请盲评。

体例规则（据此判断，不要凭个人偏好）：
1. 魔术手法名/招式名（如 faro shuffle、pass、palm、dribble、false count、push off）保留英文。
2. 书名、人名、出版商名保留英文。
3. 普通英文词（face up、cut、reversed、ambitious 作形容词时）必须译成中文，不得中英夹杂。
4. 标点用全角：，“”——……。ASCII 直引号 " 和 ' 是违规；弯引号‘’“”不算违规。
5. 不得漏译整句或整个从句。
6. 忠实教学口吻，不增删内容。
7. 嵌入的英文术语前后各留一个空格。

只输出 JSON，不要别的：
{"better":"A"|"B"|"tie","margin":"clear"|"slight","reason":"不超过60字",
 "a_issues":["最多3条"],"b_issues":["最多3条"]}
若两者都合规且质量相当，判 tie。"""


def judge_one(job):
    url, key, page, label, src_segs, cand, prod, pi = job
    seed = 1000 + pi * 17 + zlib.crc32(label.encode()) % 97
    a_is_prod = random.Random(seed).random() < 0.5
    A, B = (prod, cand) if a_is_prod else (cand, prod)
    um = ("英文原文：\n" + "\n".join(src_segs) +
          "\n\n译本 A：\n" + A + "\n\n译本 B：\n" + B)
    try:
        r = requests.post(url, headers={"Authorization": "Bearer " + key,
                                        "Content-Type": "application/json"},
                          json={"model": "qwen4-max",
                                "messages": [{"role": "system", "content": JUDGE},
                                             {"role": "user", "content": um}],
                                "temperature": 0, "max_tokens": 4000,
                                "enable_thinking": False},
                          timeout=300, proxies={"http": None, "https": None})
        if r.status_code != 200:
            return {"page": page, "label": label, "error": "HTTP %d" % r.status_code}
        txt = r.json()["choices"][0]["message"].get("content") or ""
        m = re.search(r"\{.*\}", txt, re.S)
        if not m:
            return {"page": page, "label": label, "error": "no json: " + txt[:120]}
        j = json.loads(m.group(0))
    except Exception as e:  # noqa: BLE001
        return {"page": page, "label": label, "error": "%s: %s" % (type(e).__name__, str(e)[:120])}
    b = j.get("better")
    if b == "tie":
        winner = "tie"
    elif b in ("A", "B"):
        winner = ("production" if a_is_prod else label) if b == "A" \
            else (label if a_is_prod else "production")
    else:
        winner = "?"
    return {"page": page, "label": label, "winner": winner,
            "a_is_prod": a_is_prod, "margin": j.get("margin", ""),
            "reason": j.get("reason", ""),
            "prod_issues": j.get("a_issues" if a_is_prod else "b_issues") or [],
            "cand_issues": j.get("b_issues" if a_is_prod else "a_issues") or []}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--result", default="experiment_prompt_result.json")
    ap.add_argument("--out", default="judge_prompt_result.json")
    a = ap.parse_args()
    cfg = llm.load_config(os.path.join(ROOT, "config.json"))
    prov = cfg["providers"]["maas"]
    url = prov["base_url"].rstrip("/") + "/chat/completions"
    key = llm.provider_key(cfg, "maas")
    data = json.load(io.open(os.path.join(ROOT, a.result), encoding="utf-8"))
    proj = data["project"]
    jobs = []
    pages = data["pages"]
    for pi, page in enumerate(pages):
        sp = os.path.join(ROOT, proj, "src", page)
        tp = os.path.join(ROOT, proj, "trans", page)
        if not (os.path.exists(sp) and os.path.exists(tp)):
            continue
        segs, _ = translate.split_segments(translate.read_lines(sp))
        prod = "\n".join(translate.read_lines(tp))
        for rec in data["results"]:
            if rec["page"] != page or not rec.get("trans"):
                continue
            cand = "\n".join(rec["trans"])
            # the re-run control must not share the reference's label, or a
            # win and a loss both tally as "production" and become unreadable
            label = rec["variant"]
            if label == "production":
                label = "production_rerun"
            jobs.append((url, key, page, label, segs, cand, prod, pi))
    print("judging %d pairs (variant vs SHIPPED production), workers=%d\n"
          % (len(jobs), a.workers))
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        out = list(ex.map(judge_one, jobs))

    tally = {}
    for r in out:
        if "error" in r:
            print("  %-18s %s  ERROR %s" % (r["label"], r["page"], r["error"]))
            continue
        tally.setdefault(r["label"], []).append(r)
    print("=" * 78)
    for label, rs in tally.items():
        w = sum(1 for r in rs if r["winner"] == label)
        p = sum(1 for r in rs if r["winner"] == "production")
        t = sum(1 for r in rs if r["winner"] == "tie")
        print("%-18s  wins=%d  production_wins=%d  tie=%d  (n=%d)"
              % (label, w, p, t, len(rs)))
        for r in rs:
            print("    %s  %-11s %-6s %s" % (r["page"], r["winner"],
                                             r["margin"], r["reason"][:64]))
            if r["cand_issues"]:
                print("        cand: %s" % " | ".join(r["cand_issues"])[:180])
    print("=" * 78)
    io.open(os.path.join(ROOT, a.out), "w",
            encoding="utf-8").write(json.dumps(out, ensure_ascii=False, indent=2))
    print("wrote " + a.out)


if __name__ == "__main__":
    main()