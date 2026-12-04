# -*- coding: utf-8 -*-
"""Route A orchestrator: vector PDF -> reflowed A4 Chinese book.

extract_a (heuristic layout) -> glossary freeze -> per-page id-keyed
translation -> check_book gate -> repair loop -> audit sample ->
mk_fonts_book -> build_book -> glyphchk -> qa -> deliver.
"""
import io
import os
import re
import time

from . import common, extract_a, llm, prompts, scripts, translate
from .workers import run_wave, say

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BAD_CHARS = set("|`*_<>\\{}^~")
VERBATIM_KINDS = {"chapter", "part", "section", "label"}
CJK = lambda c: "\u4e00" <= c <= "\u9fff"


def page_items(layout_page):
    return [(p["id"], p["en"], p.get("kind", "body"))
            for p in layout_page.get("paras", []) if not p.get("skip")]


def validate_book_page(items, trans):
    fails, warns = [], []
    ids = [k for k, _, _ in items]
    if list(trans.keys()) != ids:
        if set(trans) != set(ids):
            fails.append("id set mismatch")
        else:
            fails.append("order drift")
    for k, en, kind in items:
        t = trans.get(k, "")
        if not t:
            fails.append("empty %s" % k)
            continue
        if '"' in t:
            fails.append("ascii quote %s" % k)
        bad = sorted({c for c in t if c in BAD_CHARS})
        if bad:
            fails.append("bad chars %s in %s" % ("".join(bad), k))
        if t.count("“") != t.count("”"):
            warns.append("unbalanced quotes within %s (may span paragraphs)" % k)
        if kind in VERBATIM_KINDS and t.strip() != en.strip():
            fails.append("verbatim kind changed %s" % k)
        c = sum(1 for ch in t if CJK(ch))
        l = sum(1 for ch in t if "a" <= ch.lower() <= "z")
        if kind == "body" and c == 0 and l > 0:
            warns.append("untranslated body fragment %s" % k)
        if kind == "body" and l > 40 and l > c * 1.5:
            warns.append("maybe untranslated %s" % k)
    # page-level curly-quote balance (quotations may span extracted paragraphs)
    po = sum(t.count("“") for t in trans.values())
    pc = sum(t.count("”") for t in trans.values())
    if po != pc:
        fails.append("page unbalanced quotes (open=%d close=%d)" % (po, pc))
    return fails, warns


def translate_one(cfg, proj, layout_page, g, usage, force=False):
    num = layout_page["page"]
    tp = os.path.join(proj, "trans", "p%04d.txt" % num)
    if os.path.exists(tp) and not force:
        return True, "cached"
    items = page_items(layout_page)
    if not items:
        translate.write_lines(tp, [])
        return True, "empty page"
    trans = {}
    todo = []
    for k, en, kind in items:
        if kind in VERBATIM_KINDS:
            trans[k] = en
        else:
            todo.append((k, en))
    if todo:
        got, model = translate.translate_ids(cfg, todo, g, usage_path=usage, tag="p%04d" % num)
        trans.update(got)
    else:
        model = "(verbatim)"
    ordered = {k: trans.get(k, "") for k, _, _ in items}
    nv = [k for k, en, kind in items if kind not in VERBATIM_KINDS]
    norm = translate.normalize_quotes([ordered[k] for k in nv])
    for k, v in zip(nv, norm):
        ordered[k] = translate.tidy_punct(v)
    fails, warns = validate_book_page(items, ordered)
    translate.write_lines(tp, ["[%s] %s" % (k, ordered[k]) for k, _, _ in items])
    if fails:
        return False, "local: " + "; ".join(fails[:3])
    return True, model


def repair_one(cfg, proj, layout_page, problems, g, usage):
    num = layout_page["page"]
    items = page_items(layout_page)
    pairs = [(k, en) for k, en, _ in items]
    tp = os.path.join(proj, "trans", "p%04d.txt" % num)
    current = {}
    if os.path.exists(tp):
        for ln in translate.read_lines(tp):
            m = re.match(r"^\[([A-Za-z0-9_]+)\]\s+(.*)$", ln)
            if m:
                current[m.group(1)] = m.group(2)
    text, model = llm.chat(cfg, "repair_text",
                           [{"role": "system", "content": prompts.repair_ids_system(g)},
                            {"role": "user", "content": prompts.repair_ids_user(pairs, current, problems)}],
                           usage_path=usage, tag="p%04d:repair" % num)
    got = translate.parse_ids(text, [k for k, _ in pairs])
    if got is None:
        return False, "repair reply structure broken"
    for k, en, kind in items:
        if kind in VERBATIM_KINDS:
            got[k] = en
    nv = [k for k, en, kind in items if kind not in VERBATIM_KINDS]
    norm = translate.normalize_quotes([got[k] for k in nv])
    for k, v in zip(nv, norm):
        got[k] = translate.tidy_punct(v)
    fails, warns = validate_book_page(items, got)
    translate.write_lines(tp, ["[%s] %s" % (k, got[k]) for k, _, _ in items])
    if fails:
        return False, "still: " + "; ".join(fails[:3])
    return True, model


def check_gate(proj, pages=None):
    args = [proj]
    if pages:
        args += ["--pages", ",".join(str(p) for p in sorted(pages))]
    p = scripts.run_script("check_book.py", args, check=False)
    fails = scripts.fail_pages(scripts.read_report(proj, "_check_book.txt"))
    return fails, p.stdout


def run(pdf, cfg, opts):
    rt = cfg["runtime"]
    pdf = os.path.abspath(pdf)
    stem = re.sub(r"[^\w\-]+", "_", os.path.splitext(os.path.basename(pdf))[0]).strip("_") or "book"
    proj = os.path.join(ROOT, rt.get("work_dir", "work"), opts.get("proj") or stem)
    os.makedirs(proj, exist_ok=True)
    usage = os.path.join(proj, "llm_usage.jsonl")
    workers = int(opts.get("workers") or rt.get("workers", 4))
    force = bool(opts.get("force"))
    t_start = time.time()
    say("== route A (reflowed book) ==  proj=%s" % proj)

    scripts.run_script("classify_pdf.py", [pdf, "--out", proj], check=False)
    info = extract_a.extract(pdf, proj, opts, rt)
    say("extract: %(pages)d pages, %(paras)d paras, %(figs)d figs, body size %(body_size)s" % info)
    layout = common.load_json(os.path.join(proj, "layout.json"))
    pages = layout["pages"]

    # glossary from first chunks
    sample = []
    size = 0
    for pg in pages:
        for p in pg["paras"]:
            if p.get("kind") in ("body", "figlabel"):
                sample.append(p["en"])
                size += len(p["en"])
        if size >= 12000:
            break
    g = common.get_glossary(cfg, proj, "\n".join(sample)[:14000], usage, force=force)

    todo = [pg for pg in pages
            if force or not os.path.exists(os.path.join(proj, "trans", "p%04d.txt" % pg["page"]))]
    say("translate: %d page(s), %d workers" % (len(todo), workers))
    if todo:
        run_wave(lambda pg: translate_one(cfg, proj, pg, g, usage, force),
                 todo, workers, label="translate")

    fails, out = check_gate(proj)
    say("check_book: %d failing page(s)" % len(fails))
    by_num = {pg["page"]: pg for pg in pages}
    rounds = int(rt.get("repair_rounds", 2))
    for rnd in range(1, rounds + 1):
        if not fails:
            break
        say("repair round %d: %s" % (rnd, sorted(fails)[:20]))
        nums = sorted(fails)
        run_wave(lambda n: repair_one(cfg, proj, by_num[n], fails[n], g, usage),
                 nums, workers, label="repair%d" % rnd)
        fails, out = check_gate(proj, nums)
    if fails:
        blocked = ["# BLOCKED - check_book 未通过", ""]
        for n in sorted(fails):
            blocked.append("- p%04d: %s" % (n, "; ".join(fails[n])))
        with io.open(os.path.join(proj, "BLOCKED.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(blocked) + "\n")
        return {"status": "blocked", "proj": proj, "fails": fails}

    # audit sample (text level)
    k = int(rt.get("audit_pages", 3))
    content = [pg for pg in pages
               if sum(len(p["en"]) for p in pg["paras"] if p.get("kind") == "body") >= 200]
    verdict = {"verdict": "pass", "issues": []}
    if content:
        step = max(1, len(content) // k)
        sample_pages = content[::step][:k]
        samples = []
        for pg in sample_pages:
            tp = os.path.join(proj, "trans", "p%04d.txt" % pg["page"])
            samples.append((pg["page"],
                            ["[%s] %s" % (p["id"], p["en"]) for p in pg["paras"]],
                            translate.read_lines(tp) if os.path.exists(tp) else []))
        try:
            text, model = llm.chat(cfg, "audit",
                                   [{"role": "system", "content": prompts.AUDIT_SYSTEM},
                                    {"role": "user", "content": prompts.audit_user(samples, g)}],
                                   usage_path=usage, tag="audit")
            verdict = common.parse_json_reply(text)
        except Exception as e:
            verdict = {"verdict": "warn", "issues": [{"detail": "audit unavailable: %s" % str(e)[:120]}]}
    say("audit: %s" % verdict.get("verdict"))

    # audit-driven repair (ids protocol) -> re-audit -> iterate
    audit_rounds = int(rt.get("repair_rounds", 2))
    rnd = 0
    while verdict.get("verdict") == "fail" and rnd < audit_rounds and content:
        rnd += 1
        bad = sorted({int(i["page"]) for i in verdict.get("issues", [])
                      if str(i.get("page", "")).isdigit()})
        probs = {n: ["audit: " + "; ".join(i.get("detail", "") for i in verdict["issues"]
                                           if i.get("page") == n)] for n in bad if n in by_num}
        if not probs:
            break
        run_wave(lambda n: repair_one(cfg, proj, by_num[n], probs[n], g, usage),
                 list(probs), workers, label="audit-fix%d" % rnd)
        fails, _ = check_gate(proj)
        if fails:
            say("audit-fix left structural failures; stopping before build")
            return {"status": "blocked", "proj": proj, "fails": fails}
        samples = []
        for pg in sample_pages:
            tp = os.path.join(proj, "trans", "p%04d.txt" % pg["page"])
            samples.append((pg["page"],
                            ["[%s] %s" % (p["id"], p["en"]) for p in pg["paras"]],
                            translate.read_lines(tp) if os.path.exists(tp) else []))
        try:
            text, model = llm.chat(cfg, "audit",
                                   [{"role": "system", "content": prompts.AUDIT_SYSTEM},
                                    {"role": "user", "content": prompts.audit_user(samples, g)}],
                                   usage_path=usage, tag="audit:re")
            verdict = common.parse_json_reply(text)
        except Exception:
            break
        say("re-audit: %s" % verdict.get("verdict"))

    scripts.run_script("mk_fonts_book.py", [proj, "--fonts-dir", rt.get("fonts_dir", "C:/Windows/Fonts")])
    scripts.run_script("build_book.py", [proj])
    scripts.run_script("glyphchk.py", [proj, "--kind", "book"])
    p = scripts.run_script("qa.py", [proj, "--kind", "book", "--render", "8"], check=False)
    qa_out = (p.stdout or "") + (p.returncode and "\n[exit %d]" % p.returncode or "")
    qa_pass = p.returncode == 0
    say("qa: %s" % ("PASS" if qa_pass else "FAIL"))
    if not qa_pass:
        common.write_report(proj, "QA FAIL", ["```", qa_out[-3000:], "```"])
        return {"status": "qa_fail", "proj": proj, "qa": qa_out[-2000:]}

    title_cn = layout["meta"].get("title_cn") or stem
    dest = os.path.join(ROOT, rt.get("deliver_dir", "deliver"))
    os.makedirs(dest, exist_ok=True)
    delivered = None
    if not opts.get("no_deliver"):
        name = common.unique_deliver_name(dest, "%s 中文版.pdf" % title_cn)
        scripts.run_script("deliver.py", [proj, "--kind", "book", "--name", name, "--dest", dest])
        delivered = os.path.join(dest, name)
        say("delivered: %s" % delivered)

    per, tot = common.usage_summary(usage)
    lines = ["- 路线：A 矢量重排（A4 中文版）",
             "- 页数：%d；段落：%d；插图：%d" % (info["pages"], info["paras"], info["figs"]),
             "- 术语表：%d 保留英文 / %d 固定译法" % (len(g["keep_english"]), len(g["translate_pairs"])),
             "- check_book：bad=0；QA：PASS；抽检审计：%s" % verdict.get("verdict"),
             "- LLM 调用：%d 次（成功 %d），tokens：%d in / %d out" % (tot["calls"], tot["ok"], tot["prompt"], tot["completion"]),
             "- 用时：%.1f 分钟" % ((time.time() - t_start) / 60),
             "", "## 各阶段模型用量", "",
             "| 阶段/模型 | 调用 | 成功 | in tok | out tok |", "|---|---|---|---|---|"]
    for kk in sorted(per):
        e = per[kk]
        lines.append("| %s | %d | %d | %d | %d |" % (kk, e["calls"], e["ok"], e["prompt"], e["completion"]))
    if verdict.get("issues"):
        lines += ["", "## 审计提示"] + ["- p%s L%s %s: %s" % (i.get("page"), i.get("line"), i.get("kind"), i.get("detail"))
                                       for i in verdict["issues"][:20]]
    if delivered:
        lines += ["", "交付：`%s`" % delivered]
    rp = common.write_report(proj, "%s · 中文版报告" % title_cn, lines)
    say("report: %s" % rp)
    return {"status": "ok", "proj": proj, "delivered": delivered, "pages": info["pages"], "tokens": tot}
