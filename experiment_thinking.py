"""Real A/B test: does turning off / capping thinking hurt translation quality?

Uses a real page from a real project, the exact same prompts the pipeline uses,
and measures output tokens, wall time, and glossary-term retention.
Run:  python experiment_thinking.py [proj] [page]
"""
import io
import json
import os
import re
import sys
import time

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mt import llm, prompts, translate  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))


def pick_page(proj, want=None, g=None):
    """Prefer a page that actually exercises the hard constraint: many
    glossary terms that must stay in English."""
    # unit-split books keep src/ inside each unit dir
    dirs = [os.path.join(proj, "src")]
    for d in sorted(os.listdir(proj)):
        sub = os.path.join(proj, d, "src")
        if os.path.isdir(sub):
            dirs.append(sub)
    paths = []
    for sd in dirs:
        if os.path.isdir(sd):
            paths += [os.path.join(sd, n) for n in sorted(os.listdir(sd))
                      if n.endswith(".txt")]
    if not paths:
        raise SystemExit("no src pages under " + proj)
    if want:
        for p in paths:
            if want in os.path.basename(p):
                return p
    keep = [t.lower() for t in ((g or {}).get("keep_english") or []) if t]
    best, best_score = None, (-1, -1)
    for p in paths:
        lines = translate.read_lines(p)
        # skip contents / illustration / facsimile pages: they are not prose and
        # in production they are handled by fixed [NOTE] lines, not translated.
        if any(l.strip().startswith(("[NOTE]", "[FACSIMILE]", "[?]")) for l in lines):
            continue
        segs, _ = translate.split_segments(lines)
        if not segs:
            continue
        leaders = sum(1 for s in segs if re.search(r"(\.{3,}|…{2,})\s*\d+\s*$", s))
        if leaders > len(segs) * 0.3:
            continue
        text = "\n".join(segs).lower()
        chars = sum(len(s) for s in segs)
        if not (500 < chars < 2600):
            continue
        if chars / len(segs) < 60:      # need real prose, not list entries
            continue
        terms = sum(1 for t in keep if t in text)
        score = (terms, chars)
        if score > best_score:
            best, best_score = p, score
    return best or paths[len(paths) // 2]


def retention(src_text, out_text, g):
    keep = [t for t in (g.get("keep_english") or []) if t]
    low_s, low_o = src_text.lower(), out_text.lower()
    present = [t for t in keep if t.lower() in low_s]
    kept = [t for t in present if t.lower() in low_o]
    lost = [t for t in present if t.lower() not in low_o]
    # a term glued to Chinese ("误导 palm") still breaks the keep-English rule
    mixed = []
    for t in kept:
        for m in re.finditer(re.escape(t), out_text, re.I):
            a = out_text[m.start() - 1] if m.start() else ""
            b = out_text[m.end()] if m.end() < len(out_text) else ""
            if re.match(r"[\u4e00-\u9fff]", a or " ") or re.match(r"[\u4e00-\u9fff]", b or " "):
                mixed.append(t)
                break
    return len(kept) - len(mixed), len(present), lost, mixed


def main():
    cfg = llm.load_config(os.path.join(ROOT, "config.json"))
    args = [a for a in sys.argv[1:]]
    proj = None
    for a in args:
        if os.path.isdir(a):
            proj = a
    if not proj:
        wdir = os.path.join(ROOT, "work")

        def nsrc(c):
            n = 0
            for sd in [os.path.join(c, "src")] + [
                    os.path.join(c, d, "src") for d in os.listdir(c)
                    if os.path.isdir(os.path.join(c, d))]:
                if os.path.isdir(sd):
                    n += len([x for x in os.listdir(sd) if x.endswith(".txt")])
            return n

        cands = [os.path.join(wdir, d) for d in os.listdir(wdir)
                 if os.path.exists(os.path.join(wdir, d, "GLOSSARY.json"))]
        cands = [c for c in cands if nsrc(c) > 0]
        if not cands:
            raise SystemExit("no project with GLOSSARY.json + src pages under work/")
        proj = max(cands, key=nsrc)
    page = next((a for a in args if a.startswith("p") and a[1:].isdigit()), None)
    g = json.load(io.open(os.path.join(proj, "GLOSSARY.json"), encoding="utf-8"))
    src_path = pick_page(proj, page, g)
    src_lines = translate.read_lines(src_path)
    segs, plan = translate.split_segments(src_lines)
    src_text = "\n".join(segs)
    sysmsg = prompts.translate_chat_system(g)
    user = prompts.translate_chat_user(segs)
    messages = [{"role": "system", "content": sysmsg},
                {"role": "user", "content": user}]
    s = cfg["stages"]["translate"]
    prov = cfg["providers"][s.get("provider", "maas")]
    url = prov["base_url"].rstrip("/") + "/chat/completions"
    key = llm.provider_key(cfg, s.get("provider", "maas"))
    model = s["model"]
    print("proj:", os.path.basename(proj))
    print("page:", os.path.basename(src_path), "segments:", len(segs),
          "src chars:", len(src_text))
    print("model:", model)
    print("=" * 78)

    variants = [
        ("baseline (thinking on)", {}),
        ("enable_thinking=false", {"enable_thinking": False}),
        ("thinking_budget=6000", {"thinking_budget": 6000}),
        ("thinking_budget=4000", {"thinking_budget": 4000}),
        ("thinking_budget=2000", {"thinking_budget": 2000}),
    ]
    results = []
    for label, extra in variants:
        payload = {"model": model, "messages": messages,
                   "temperature": s.get("temperature", 0),
                   "max_tokens": s.get("max_tokens", 8192)}
        payload.update(extra)
        t0 = time.time()
        try:
            r = requests.post(url, headers={"Authorization": "Bearer " + key,
                                            "Content-Type": "application/json"},
                              json=payload, timeout=300)
        except Exception as e:  # noqa: BLE001
            print("%-26s EXC %s" % (label, str(e)[:120]))
            results.append({"label": label, "error": str(e)[:200]})
            continue
        el = round(time.time() - t0, 1)
        if r.status_code != 200:
            print("%-26s HTTP %d %s" % (label, r.status_code, r.text[:200]))
            results.append({"label": label, "http": r.status_code,
                            "error": r.text[:300]})
            continue
        j = r.json()
        txt = (j["choices"][0]["message"].get("content") or "").strip()
        u = j.get("usage") or {}
        parsed = translate._parse_numbered(txt, len(segs))
        out_text = "\n".join(parsed) if parsed else txt
        kept, total, lost, mixed = retention(src_text, out_text, g)
        rec = {"label": label, "elapsed_s": el,
               "prompt_tokens": u.get("prompt_tokens"),
               "completion_tokens": u.get("completion_tokens"),
               "reasoning_tokens": (u.get("completion_tokens_details") or {}).get("reasoning_tokens"),
               "parsed_ok": parsed is not None,
               "kept": kept, "terms_in_src": total, "lost": lost, "mixed": mixed,
               "text": out_text}
        results.append(rec)
        print("%-26s %5.1fs  out=%-6s reason=%-6s parse=%-5s terms=%d/%d mixed=%d"
              % (label, el, rec["completion_tokens"], rec["reasoning_tokens"],
                 rec["parsed_ok"], kept, total, len(mixed)))
        if lost:
            print("      lost:", ", ".join(lost[:12]))
        if mixed:
            print("      glued-to-Chinese:", ", ".join(mixed[:12]))
        print("      sample:", out_text[:150].replace("\n", " / "))
        print("-" * 78)
    out = os.path.join(ROOT, "thinking_experiment.json")
    io.open(out, "w", encoding="utf-8").write(
        json.dumps({"page": src_path, "model": model, "results": results},
                   ensure_ascii=False, indent=1))
    print("saved:", out)


if __name__ == "__main__":
    main()