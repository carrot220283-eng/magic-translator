"""Larger sample for the one candidate that beat production: deepseek-v4.1-flash.

The 3-page pilot gave it 2 slight wins and 1 protocol parse failure - too small
to act on. This runs more prose pages, records the raw reply whenever the
numbered protocol fails to parse (so the failure mode is visible), runs the
pipeline gate, and blind-judges against the production translation.
Read-only with respect to the project; the running job is untouched.
"""
import io
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mt import common, llm, prompts, translate  # noqa: E402
from experiment_thinking2 import PROJ, prose_pages  # noqa: E402
from experiment_models import JUDGE, call, judge_one  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
MODEL = "deepseek-v4.1-flash"
WORKERS = 2
N_PAGES = 8


def main():
    cfg = llm.load_config(os.path.join(ROOT, "config.json"))
    g = json.load(io.open(os.path.join(PROJ, "GLOSSARY.json"), encoding="utf-8"))
    pricing = common.get_pricing(cfg)
    pages = prose_pages(N_PAGES)
    print("model:", MODEL, "| pages:", len(pages))
    recs = []

    def work(item):
        pi, (sp, tp, nseg, chars) = item
        src_lines = translate.read_lines(sp)
        prod_lines = translate.read_lines(tp)
        segs, plan = translate.split_segments(src_lines)
        messages = [{"role": "system", "content": prompts.translate_chat_system(g)},
                    {"role": "user", "content": prompts.translate_chat_user(segs)}]
        txt, el, pin, pout, err = call(cfg, messages, MODEL)
        r = {"page": os.path.basename(sp), "segs": nseg, "chars": chars,
             "elapsed_s": el, "in_tokens": pin, "out_tokens": pout}
        if txt is None:
            r["error"] = err
            return pi, r
        parsed = translate._parse_numbered(txt, len(segs))
        if parsed is None:
            r["parse_ok"] = False
            r["raw_head"] = txt[:700]
            r["raw_tail"] = txt[-300:]
            return pi, r
        cand = translate.assemble(plan, parsed)
        f, w = translate.validate_page(src_lines, cand)
        r.update(parse_ok=True, fails=f, warns=w, text="\n".join(cand),
                 cost_cny=round(common.model_cost(MODEL, pin, pout, pricing), 4))
        j = judge_one(cfg, "\n".join(segs), "\n".join(prod_lines), r["text"],
                      MODEL, 5000 + pi * 53)
        r["judge"] = j
        return pi, r

    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for pi, r in ex.map(work, list(enumerate(pages))):
            recs.append(r)
            if r.get("parse_ok"):
                j = r.get("judge") or {}
                print("%-12s %6.1fs out=%-6d gate F=%d W=%d  judge=%-20s %-6s %s"
                      % (r["page"], r["elapsed_s"], r["out_tokens"],
                         len(r["fails"]), len(r["warns"]),
                         j.get("winner", j.get("error", "?")), j.get("margin", ""),
                         (j.get("reason") or "")[:60]))
            else:
                print("%-12s %6.1fs %s" % (r["page"], r["elapsed_s"],
                                           r.get("error") or "PARSE FAIL"))
                if r.get("raw_head"):
                    print("    raw head:", r["raw_head"][:260].replace("\n", " / "))
    ok = [r for r in recs if r.get("parse_ok")]
    wins = sum(1 for r in ok if (r.get("judge") or {}).get("winner") == MODEL)
    prodw = sum(1 for r in ok if (r.get("judge") or {}).get("winner") == "production")
    ties = sum(1 for r in ok if (r.get("judge") or {}).get("winner") == "tie")
    print("=" * 78)
    print("pages=%d parse_ok=%d parse_fail=%d error=%d"
          % (len(recs), len(ok), sum(1 for r in recs if r.get("parse_ok") is False),
             sum(1 for r in recs if r.get("error"))))
    if ok:
        print("avg %.1fs  avg out=%d  gateFAIL=%d"
              % (sum(r["elapsed_s"] for r in ok) / len(ok),
                 sum(r["out_tokens"] for r in ok) // len(ok),
                 sum(len(r["fails"]) for r in ok)))
    print("judge: %s wins=%d  production wins=%d  tie=%d" % (MODEL, wins, prodw, ties))
    out = os.path.join(ROOT, "deepseek_experiment.json")
    io.open(out, "w", encoding="utf-8").write(json.dumps(recs, ensure_ascii=False, indent=1))
    print("saved:", out)


if __name__ == "__main__":
    main()