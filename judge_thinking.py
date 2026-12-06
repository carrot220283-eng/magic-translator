"""Blind strong-model judging of every capped variant vs the production output.

Re-uses saved translations (no new translation calls). Fixes the earlier
methodological flaw: A/B position is randomized PER PAGE with a distinct seed.
"""
import io
import json
import os
import random
import re
import sys
import time

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mt import llm  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))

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


def main():
    cfg = llm.load_config(os.path.join(ROOT, "config.json"))
    prov = cfg["providers"]["maas"]
    url = prov["base_url"].rstrip("/") + "/chat/completions"
    key = llm.provider_key(cfg, "maas")
    data = json.load(io.open(os.path.join(ROOT, "thinking_multipage.json"), encoding="utf-8"))
    tally = {}
    for pi, rec in enumerate(data):
        src_segs = None
        sp = rec["src"]
        from mt import translate
        segs, _ = translate.split_segments(translate.read_lines(sp))
        prod = rec["production"]["text"]
        print("=" * 76)
        print(rec["page"])
        for label in ("budget2000", "budget4000", "off"):
            v = rec["variants"].get(label) or {}
            if not v.get("parse_ok"):
                continue
            cand = v["text"]
            a_is_prod = random.Random(1000 + pi * 17 + hash(label) % 97).random() < 0.5
            A, B = (prod, cand) if a_is_prod else (cand, prod)
            um = ("英文原文：\n" + "\n".join(segs) +
                  "\n\n译本 A：\n" + A + "\n\n译本 B：\n" + B)
            t0 = time.time()
            r = requests.post(url, headers={"Authorization": "Bearer " + key,
                                            "Content-Type": "application/json"},
                              json={"model": "qwen4-max",
                                    "messages": [{"role": "system", "content": JUDGE},
                                                 {"role": "user", "content": um}],
                                    "temperature": 0, "max_tokens": 1200},
                              timeout=300)
            el = round(time.time() - t0, 1)
            if r.status_code != 200:
                print("  %-11s judge HTTP %d" % (label, r.status_code))
                continue
            txt = r.json()["choices"][0]["message"].get("content") or ""
            try:
                j = json.loads(re.search(r"\{.*\}", txt, re.S).group(0))
            except Exception:  # noqa: BLE001
                print("  %-11s judge parse fail: %s" % (label, txt[:160]))
                continue
            b = j.get("better")
            if b == "tie":
                winner = "tie"
            elif b in ("A", "B"):
                winner = ("production" if a_is_prod else label) if b == "A" \
                    else (label if a_is_prod else "production")
            else:
                winner = "?"
            tally.setdefault(label, []).append(winner)
            print("  %-11s (A=%s) -> %-11s %-6s %s"
                  % (label, "prod" if a_is_prod else "cand", winner,
                     j.get("margin", ""), j.get("reason", "")[:70]))
            for side, who in (("a_issues", "production" if a_is_prod else label),
                              ("b_issues", label if a_is_prod else "production")):
                iss = j.get(side) or []
                if iss:
                    print("        %s: %s" % (who, " | ".join(iss)[:190]))
    print("=" * 76)
    for label, ws in tally.items():
        print("%-11s wins=%d  production_wins=%d  tie=%d"
              % (label, ws.count(label), ws.count("production"), ws.count("tie")))


if __name__ == "__main__":
    main()