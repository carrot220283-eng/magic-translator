"""Does deterministic punctuation normalization rescue capped-thinking output?

Re-uses the saved A/B outputs (no new API calls), rebuilds full page lines with
the pipeline's own assemble(), then runs the pipeline's own validate_page().
"""
import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mt import translate  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
CLOSE = "，。；：、！？）》」』】〉"
OPEN = "（《「『【〈"


def normalize(s):
    # ASCII double quotes -> paired full-width quotes, per line
    out = []
    for line in s.split("\n"):
        buf, open_q = [], True
        for ch in line:
            if ch == '"':
                buf.append("“" if open_q else "”")
                open_q = not open_q
            else:
                buf.append(ch)
        line = "".join(buf)
        line = re.sub(r"[ \t]+([" + CLOSE + r"])", r"\1", line)
        line = re.sub(r"([" + OPEN + r"])[ \t]+", r"\1", line)
        line = re.sub(r"([”’])\s+(?=[\u4e00-\u9fff])", r"\1", line)
        line = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[“‘])", "", line)
        out.append(line)
    return "\n".join(out)


def main():
    d = json.load(io.open(os.path.join(ROOT, "thinking_experiment.json"), encoding="utf-8"))
    src_lines = translate.read_lines(d["page"])
    segs, plan = translate.split_segments(src_lines)
    print("page:", os.path.basename(d["page"]), "segments:", len(segs))
    print("=" * 74)
    for r in d["results"]:
        if "text" not in r:
            continue
        parts = r["text"].split("\n")
        if len(parts) != len(segs):
            print("%-26s segment count %d != %d" % (r["label"], len(parts), len(segs)))
            continue
        raw = translate.assemble(plan, parts)
        norm = translate.assemble(plan, [normalize(x) for x in parts])
        f_raw, w_raw = translate.validate_page(src_lines, raw)
        f_norm, w_norm = translate.validate_page(src_lines, norm)
        print("%-26s raw FAIL=%d %s" % (r["label"], len(f_raw), f_raw[:3]))
        print("%-26s norm FAIL=%d %s  warn=%d" % ("", len(f_norm), f_norm[:3], len(w_norm)))
        if w_norm:
            print("      warns:", "; ".join(w_norm[:3]))
    # where did the lost term go?
    print("=" * 74)
    for i, s in enumerate(segs):
        m = re.search(r"[^.]*[Aa]mbitious [Cc]ard[^.]*\.", s)
        if m:
            print("SRC:", m.group(0)[:200])
            for r in d["results"]:
                if "text" not in r:
                    continue
                parts = r["text"].split("\n")
                if len(parts) == len(segs):
                    t = parts[i]
                    k = t.find("牌")
                    print("  %-24s %s" % (r["label"], t[:170]))
            break


if __name__ == "__main__":
    main()