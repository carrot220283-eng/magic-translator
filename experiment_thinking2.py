"""Decisive multi-page test: capped thinking vs the production output.

The running job already translated many pages with full thinking - that is a
free, real baseline. For a few prose pages we re-translate with capped/off
thinking, run the pipeline's own gate, then ask the strong model (qwen4-max) to
blind-compare production vs candidate. Nothing is written into the project.
"""
import io
import json
import os
import random
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mt import llm, prompts, translate  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.join(ROOT, "work",
                    "Cardially_Yours_Edward_Marlo_z-library_sk_1lib_sk_z-lib_sk")


def prose_pages(limit=3):
    """Pages that already have a production translation, and are real prose."""
    out = []
    for d in sorted(os.listdir(PROJ)):
        sd, td = os.path.join(PROJ, d, "src"), os.path.join(PROJ, d, "trans")
        if not (os.path.isdir(sd) and os.path.isdir(td)):
            continue
        for n in sorted(os.listdir(sd)):
            if not n.endswith(".txt"):
                continue
            sp, tp = os.path.join(sd, n), os.path.join(td, n)
            if not os.path.exists(tp):
                continue
            lines = translate.read_lines(sp)
            if any(l.strip().startswith(("[NOTE]", "[FACSIMILE]", "[?]")) for l in lines):
                continue
            segs, _ = translate.split_segments(lines)
            if not segs:
                continue
            leaders = sum(1 for s in segs if re.search(r"(\.{3,}|…{2,})\s*\d+\s*$", s))
            if leaders > len(segs) * 0.3:
                continue
            chars = sum(len(s) for s in segs)
            if not (600 < chars < 2400) or chars / len(segs) < 70:
                continue
            out.append((sp, tp, len(segs), chars))
    # spread across the book, deterministic
    if len(out) > limit:
        step = len(out) / float(limit)
        out = [out[int(i * step)] for i in range(limit)]
    return out[:limit]


def call(cfg, messages, extra, model):
    prov = cfg["providers"][cfg["stages"]["translate"].get("provider", "maas")]
    import requests
    s = cfg["stages"]["translate"]
    payload = {"model": model, "messages": messages,
               "temperature": s.get("temperature", 0),
               "max_tokens": s.get("max_tokens", 8192)}
    payload.update(extra)
    t0 = time.time()
    r = requests.post(prov["base_url"].rstrip("/") + "/chat/completions",
                      headers={"Authorization": "Bearer " + llm.provider_key(cfg, "maas"),
                               "Content-Type": "application/json"},
                      json=payload, timeout=300)
    el = round(time.time() - t0, 1)
    if r.status_code != 200:
        return None, el, 0, r.text[:200]
    j = r.json()
    u = j.get("usage") or {}
    return (j["choices"][0]["message"].get("content") or "").strip(), el, \
        u.get("completion_tokens") or 0, None


JUDGE = """你是魔术书籍中文译本的终审编辑。下面同一页英文原文有两个中文译本 A 和 B。
规则：魔术手法名/招式名保留英文；书名人名保留英文；出版商名保留英文；普通英文形容词必须译成中文；
全角标点；不得漏译整句；忠实教学口吻。
请只输出 JSON：{"better":"A"|"B"|"tie","reason":"不超过80字","a_issues":["..."],"b_issues":["..."]}
注意：把普通词当术语保留英文（例如 "最 ambitious card 的牌魔术"）是错误；漏译整句是严重错误。"""


def main():
    cfg = llm.load_config(os.path.join(ROOT, "config.json"))
    g = json.load(io.open(os.path.join(PROJ, "GLOSSARY.json"), encoding="utf-8"))
    model = cfg["stages"]["translate"]["model"]
    pages = prose_pages(3)
    print("model:", model, "| pages:", [os.path.basename(p[0]) for p in pages])
    variants = [("budget2000", {"thinking_budget": 2000}),
                ("budget4000", {"thinking_budget": 4000}),
                ("off", {"enable_thinking": False})]
    results = []
    for sp, tp, nseg, chars in pages:
        src_lines = translate.read_lines(sp)
        prod_lines = translate.read_lines(tp)
        segs, plan = translate.split_segments(src_lines)
        messages = [{"role": "system", "content": prompts.translate_chat_system(g)},
                    {"role": "user", "content": prompts.translate_chat_user(segs)}]
        print("=" * 76)
        print(os.path.basename(sp), "segs:", nseg, "chars:", chars)
        pf, pw = translate.validate_page(src_lines, prod_lines)
        print("  production(full thinking)  gate FAIL=%d warn=%d" % (len(pf), len(pw)))
        rec = {"page": os.path.basename(sp), "src": sp, "segs": nseg,
               "production": {"fails": pf, "warns": pw,
                              "text": "\n".join(prod_lines)}, "variants": {}}
        for label, extra in variants:
            txt, el, out_tok, err = call(cfg, messages, extra, model)
            if txt is None:
                print("  %-11s ERROR %s" % (label, err))
                rec["variants"][label] = {"error": err}
                continue
            parsed = translate._parse_numbered(txt, len(segs))
            if parsed is None:
                print("  %-11s %5.1fs out=%-6d PARSE FAIL" % (label, el, out_tok))
                rec["variants"][label] = {"elapsed_s": el, "out_tokens": out_tok,
                                          "parse_ok": False}
                continue
            cand = translate.assemble(plan, parsed)
            f, w = translate.validate_page(src_lines, cand)
            print("  %-11s %5.1fs out=%-6d gate FAIL=%d warn=%d %s"
                  % (label, el, out_tok, len(f), len(w), (f[:2] or "")))
            rec["variants"][label] = {"elapsed_s": el, "out_tokens": out_tok,
                                      "parse_ok": True, "fails": f, "warns": w,
                                      "text": "\n".join(cand)}
        # blind judge: production vs budget2000
        v = rec["variants"].get("budget2000") or {}
        if v.get("parse_ok"):
            a_is_prod = random.Random(42).random() < 0.5
            A = rec["production"]["text"] if a_is_prod else v["text"]
            B = v["text"] if a_is_prod else rec["production"]["text"]
            um = ("英文原文：\n" + "\n".join(segs) +
                  "\n\n译本 A：\n" + A + "\n\n译本 B：\n" + B)
            jt, jel, jtok, jerr = call(cfg, [{"role": "system", "content": JUDGE},
                                             {"role": "user", "content": um}],
                                       {}, "qwen4-max")
            verdict = None
            if jt:
                try:
                    verdict = json.loads(re.search(r"\{.*\}", jt, re.S).group(0))
                except Exception:  # noqa: BLE001
                    verdict = {"raw": jt[:300]}
            if verdict and verdict.get("better") in ("A", "B"):
                winner = ("production" if a_is_prod else "budget2000") \
                    if verdict["better"] == "A" else \
                    ("budget2000" if a_is_prod else "production")
                verdict["winner"] = winner
            print("  judge(%4.1fs): %s" % (jel, json.dumps(verdict, ensure_ascii=False)[:300]))
            rec["judge"] = verdict
        results.append(rec)
    out = os.path.join(ROOT, "thinking_multipage.json")
    io.open(out, "w", encoding="utf-8").write(
        json.dumps(results, ensure_ascii=False, indent=1))
    print("=" * 76)
    print("saved:", out)


if __name__ == "__main__":
    main()