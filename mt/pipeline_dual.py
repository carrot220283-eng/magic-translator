# -*- coding: utf-8 -*-
"""Route B/C orchestrator: facing-page bilingual edition (左译文右原页).

Waves (all resumable - on-disk files are the truth):
  classify -> extract_pages (brightness gate) -> prep_dual (meta)
  -> [units split if >= threshold] -> transcribe wave (vision)
  -> glossary freeze -> translate wave (MT batch / chat fallback)
  -> merge_units -> check_dual gate -> repair loop (vision/text)
  -> text audit sample -> mk_fonts_dual -> build_dual -> glyphchk -> qa
  -> visual audit (non-blocking) -> deliver (atomic, never overwrite).
"""
import glob
import io
import json
import os
import re
import time

from . import common, llm, prompts, scripts, translate
from .workers import run_wave, say

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def clean_src(text):
    t = text.replace("\r\n", "\n")
    t = re.sub(r"^```[a-zA-Z]*\s*\n?", "", t.strip())
    t = re.sub(r"\n?```\s*$", "", t)
    out = []
    for ln in t.split("\n"):
        s = ln.strip()
        if not s or s.startswith("```"):
            continue
        m = re.match(r"^(#{1,3})(?!#)(?=\S)", s)
        if m:
            s = m.group(1) + " " + s[len(m.group(1)):]
        out.append(s)
    return out


def page_images(proj):
    nums = []
    for p in glob.glob(os.path.join(proj, "pages", "p*.jpg")):
        m = re.match(r"p(\d{4})\.jpg$", os.path.basename(p))
        if m:
            nums.append(int(m.group(1)))
    return sorted(nums)


def build_units(cfg, proj, pdf, nums, title):
    rt = cfg["runtime"]
    n = len(nums)
    if n < int(rt.get("unit_threshold", 120)):
        return None
    size = int(rt.get("unit_pages", 50))
    units, cursor, i = [], 1, 1
    while cursor <= n:
        end = min(n, cursor + size - 1)
        units.append({"id": "B%02d" % i, "start": cursor, "end": end,
                      "section": "auto split p%04d-p%04d" % (cursor, end)})
        cursor = end + 1
        i += 1
    cfgj = {"book": os.path.basename(proj), "title": title,
            "source_pdf": os.path.abspath(pdf), "total_pages": n,
            "printed_offset": 0, "units": units}
    common.save_json(os.path.join(proj, "units.json"), cfgj)
    scripts.run_script("split_units.py", [os.path.join(proj, "units.json")])
    say("units: %d x ~%d pages" % (len(units), size))
    return units


def unit_of(units, page):
    if not units:
        return None
    for u in units:
        if u["start"] <= page <= u["end"]:
            return u["id"]
    return None


def target_dir(proj, units, page):
    uid = unit_of(units, page)
    return os.path.join(proj, uid) if uid else proj


def transcribe_one(cfg, proj, units, page, usage, force=False):
    tdir = target_dir(proj, units, page)
    sp = os.path.join(tdir, "src", "p%04d.txt" % page)
    if os.path.exists(sp) and not force:
        return True, "cached"
    img = os.path.join(proj, "pages", "p%04d.jpg" % page)
    msgs = llm.vision_messages(prompts.TRANSCRIBE_SYSTEM,
                               prompts.TRANSCRIBE_USER.format(page=page), [img])
    text, model = llm.chat(cfg, "transcribe", msgs, usage_path=usage, tag="p%04d" % page)
    lines = clean_src(text)
    problems = translate.src_sanity(lines)
    if problems:
        msgs = llm.vision_messages(
            prompts.TRANSCRIBE_SYSTEM,
            prompts.REPAIR_VISION_USER.format(problems="\n".join(problems),
                                              previous="\n".join(lines)), [img])
        text, model = llm.chat(cfg, "repair_vision", msgs, usage_path=usage,
                               tag="p%04d:fix" % page)
        lines = clean_src(text)
        problems = translate.src_sanity(lines)
        if problems:
            return False, "src sanity: " + "; ".join(problems)
    translate.write_lines(sp, lines)
    return True, model


def translate_one(cfg, proj, units, page, g, usage, force=False):
    tdir = target_dir(proj, units, page)
    sp = os.path.join(tdir, "src", "p%04d.txt" % page)
    tp = os.path.join(tdir, "trans", "p%04d.txt" % page)
    if os.path.exists(tp) and not force:
        return True, "cached"
    if not os.path.exists(sp):
        return False, "no src"
    src = translate.read_lines(sp)
    trans, model = translate.translate_page(cfg, src, g, usage_path=usage, tag="p%04d" % page)
    fails, warns = translate.validate_page(src, trans)
    translate.write_lines(tp, trans)
    if fails:
        return False, "local: " + "; ".join(fails[:3])
    return True, model


def repair_one(cfg, proj, page, problems, g, usage):
    """Book-level repair after merge. Returns (ok, info)."""
    sp = os.path.join(proj, "src", "p%04d.txt" % page)
    tp = os.path.join(proj, "trans", "p%04d.txt" % page)
    src = translate.read_lines(sp) if os.path.exists(sp) else []
    trans = translate.read_lines(tp) if os.path.exists(tp) else []
    img = os.path.join(proj, "pages", "p%04d.jpg" % page)
    src_side = (not src or not trans
                or any(("source" in p or "structure" in p or "lines " in p) for p in problems))
    if src_side and os.path.exists(img):
        prev = "\n".join(src) if src else "(missing)"
        msgs = llm.vision_messages(
            prompts.TRANSCRIBE_SYSTEM,
            prompts.REPAIR_VISION_USER.format(problems="\n".join(problems), previous=prev),
            [img])
        text, model = llm.chat(cfg, "repair_vision", msgs, usage_path=usage,
                               tag="p%04d:refix" % page)
        new_src = clean_src(text)
        if not translate.src_sanity(new_src):
            src = new_src
            translate.write_lines(sp, src)
        trans, model = translate.translate_page(cfg, src, g, usage_path=usage,
                                                tag="p%04d:retrans" % page)
    else:
        if not src:
            return False, "no src to repair"
        if not trans:
            trans, model = translate.translate_page(cfg, src, g, usage_path=usage,
                                                    tag="p%04d:retrans" % page)
        else:
            text, model = llm.chat(cfg, "repair_text",
                                   [{"role": "system", "content": prompts.repair_text_system(g)},
                                    {"role": "user", "content": prompts.repair_text_user(src, trans, problems)}],
                                   usage_path=usage, tag="p%04d:repair" % page)
            parsed = translate._parse_numbered(text, len(src))
            if parsed is None:
                return False, "repair reply structure broken"
            trans = parsed
    fails, warns = translate.validate_page(src, trans)
    translate.write_lines(tp, trans)
    if fails:
        return False, "still: " + "; ".join(fails[:3])
    return True, model


def check_gate(proj, pages=None):
    args = [proj]
    if pages:
        args += ["--pages", ",".join(str(p) for p in sorted(pages))]
    p = scripts.run_script("check_dual.py", args, check=False)
    fails = scripts.fail_pages(scripts.read_report(proj, "_check_dual.txt"))
    return fails, p.stdout


def text_audit(cfg, proj, nums, g, usage):
    rt = cfg["runtime"]
    k = int(rt.get("audit_pages", 3))
    content = []
    for n in nums:
        sp = os.path.join(proj, "src", "p%04d.txt" % n)
        if os.path.exists(sp):
            lines = translate.read_lines(sp)
            body = "".join(l for l in lines if translate.classify(l) == "body")
            if len(body) >= 200:
                content.append(n)
    if not content:
        return {"verdict": "pass", "issues": []}, []
    step = max(1, len(content) // k)
    sample = content[::step][:k]
    samples = []
    for n in sample:
        samples.append((n, translate.read_lines(os.path.join(proj, "src", "p%04d.txt" % n)),
                        translate.read_lines(os.path.join(proj, "trans", "p%04d.txt" % n))))
    try:
        text, model = llm.chat(cfg, "audit",
                               [{"role": "system", "content": prompts.AUDIT_SYSTEM},
                                {"role": "user", "content": prompts.audit_user(samples, g)}],
                               usage_path=usage, tag="audit")
        verdict = common.parse_json_reply(text)
    except Exception as e:
        return {"verdict": "warn", "issues": [{"detail": "audit unavailable: %s" % str(e)[:120]}]}, sample
    return verdict, sample


def visual_audit(cfg, proj, usage):
    shots = sorted(glob.glob(os.path.join(proj, "qa", "*.png")))[:2]
    if not shots:
        return None
    try:
        text, model = llm.chat(cfg, "audit",
                               llm.vision_messages(prompts.AUDIT_VISUAL_SYSTEM,
                                                   "Audit these rendered output pages.", shots),
                               usage_path=usage, tag="audit:visual")
        return common.parse_json_reply(text)
    except Exception as e:
        return {"verdict": "warn", "issues": [{"detail": "visual audit unavailable: %s" % str(e)[:120]}]}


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
    say("== route B/C (facing-page) ==  proj=%s" % proj)

    # 1. classify (informational; route already chosen)
    p = scripts.run_script("classify_pdf.py", [pdf, "--out", proj], check=False)
    cls = common.load_json(os.path.join(proj, "classify_report.json"), {})
    say("classify: %s" % json.dumps(cls, ensure_ascii=False)[:300])

    # 2. page images (brightness gate) - the only legal way to make pages/
    args = ["--pdf", pdf, "--proj", proj, "--dpi", str(opts.get("dpi") or rt.get("dpi", 200))]
    if opts.get("limit"):
        args += ["--limit", str(opts["limit"])]
    scripts.run_script("extract_pages.py", args)

    # 3. project scaffold + meta
    title_en = opts.get("title_en") or os.path.splitext(os.path.basename(pdf))[0].replace("_", " ")
    title_cn = opts.get("title_cn") or title_en
    args = [pdf, proj, "--reuse-images", "--title-en", title_en, "--title-cn", title_cn]
    if opts.get("author"):
        args += ["--author", opts["author"]]
    scripts.run_script("prep_dual.py", args)
    nums = page_images(proj)
    if not nums:
        raise RuntimeError("no page images produced")
    say("pages: %d" % len(nums))

    # 4. units
    units = None if opts.get("no_units") else build_units(cfg, proj, pdf, nums, title_cn)

    # 5. transcribe wave
    todo = [n for n in nums
            if force or not os.path.exists(os.path.join(target_dir(proj, units, n), "src", "p%04d.txt" % n))]
    say("transcribe: %d page(s), %d workers" % (len(todo), workers))
    if todo:
        run_wave(lambda n: transcribe_one(cfg, proj, units, n, usage, force),
                 todo, workers, label="transcribe")

    # 6. glossary freeze (from transcribed sample)
    sample, size = [], 0
    for n in nums:
        sp = os.path.join(target_dir(proj, units, n), "src", "p%04d.txt" % n)
        if not os.path.exists(sp):
            continue
        for l in translate.read_lines(sp):
            if translate.classify(l) == "body":
                sample.append(l)
                size += len(l)
        if size >= 12000:
            break
    g = common.get_glossary(cfg, proj, "\n".join(sample)[:14000], usage, force=force)

    # 7. translate wave
    todo = [n for n in nums
            if force or not os.path.exists(os.path.join(target_dir(proj, units, n), "trans", "p%04d.txt" % n))]
    say("translate: %d page(s)" % len(todo))
    if todo:
        run_wave(lambda n: translate_one(cfg, proj, units, n, g, usage, force),
                 todo, workers, label="translate")

    # 8. merge units -> book level (book level is truth for gates/repair/build)
    if units:
        p = scripts.run_script("merge_units.py", [proj], check=False)
        say(p.stdout.strip().splitlines()[-1] if p.stdout else "merge done")

    # 9. authoritative gate + repair loop
    fails, out = check_gate(proj)
    say("check_dual: %d failing page(s)" % len(fails))
    rounds = int(rt.get("repair_rounds", 2))
    for rnd in range(1, rounds + 1):
        if not fails:
            break
        say("repair round %d: %s" % (rnd, sorted(fails)[:20]))
        pages = sorted(fails)
        run_wave(lambda n: repair_one(cfg, proj, n, fails[n], g, usage),
                 pages, workers, label="repair%d" % rnd)
        fails, out = check_gate(proj, pages)
    if fails:
        blocked = ["# BLOCKED - check_dual 未通过", "",
                   "以下页仍有 FAIL，禁止构建。可换更强模型后重跑：",
                   "  python run.py translate <pdf> --set repair_text=<model> --set repair_vision=<model>", ""]
        for n in sorted(fails):
            blocked.append("- p%04d: %s" % (n, "; ".join(fails[n])))
        with io.open(os.path.join(proj, "BLOCKED.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(blocked) + "\n")
        say("BLOCKED: %d page(s) still failing -> %s" % (len(fails), os.path.join(proj, "BLOCKED.md")))
        return {"status": "blocked", "proj": proj, "fails": fails}

    # 10. text audit on sample pages; fail -> targeted repair, re-audit, iterate
    verdict, sample = text_audit(cfg, proj, nums, g, usage)
    say("audit: %s (%d issue(s))" % (verdict.get("verdict"), len(verdict.get("issues", []))))
    audit_rounds = int(rt.get("repair_rounds", 2))
    rnd = 0
    while verdict.get("verdict") == "fail" and rnd < audit_rounds:
        rnd += 1
        bad = sorted({int(i["page"]) for i in verdict.get("issues", [])
                      if str(i.get("page", "")).isdigit()})
        if not bad:
            break
        probs = {n: ["audit: " + "; ".join(i.get("detail", "") for i in verdict["issues"]
                                           if i.get("page") == n)] for n in bad}
        run_wave(lambda n: repair_one(cfg, proj, n, probs[n], g, usage),
                 bad, workers, label="audit-fix%d" % rnd)
        fails, _ = check_gate(proj, bad)
        if fails:
            say("audit-fix left structural failures; stopping before build")
            return {"status": "blocked", "proj": proj, "fails": fails}
        verdict, sample = text_audit(cfg, proj, nums, g, usage)
        say("re-audit: %s (%d issue(s))" % (verdict.get("verdict"), len(verdict.get("issues", []))))

    # 11. fonts -> build -> glyphchk -> qa
    scripts.run_script("mk_fonts_dual.py", [proj, "--fonts-dir", rt.get("fonts_dir", "C:/Windows/Fonts")])
    bargs = [proj]
    if opts.get("limit"):
        bargs += ["--limit", str(opts["limit"])]
    scripts.run_script("build_dual.py", bargs)
    scripts.run_script("glyphchk.py", [proj, "--kind", "dual"])
    p = scripts.run_script("qa.py", [proj, "--kind", "dual", "--render", "10"], check=False)
    qa_out = (p.stdout or "") + (p.returncode and "\n[exit %d]" % p.returncode or "")
    qa_pass = p.returncode == 0 and "FAIL" not in qa_out.upper().replace("FAILED=0", "")
    say("qa: %s" % ("PASS" if qa_pass else "FAIL"))
    if not qa_pass:
        common.write_report(proj, "QA FAIL", ["```", qa_out[-3000:], "```"])
        return {"status": "qa_fail", "proj": proj, "qa": qa_out[-2000:]}

    # 12. visual audit (non-blocking) + deliver
    va = visual_audit(cfg, proj, usage)
    dest = os.path.join(ROOT, rt.get("deliver_dir", "deliver"))
    os.makedirs(dest, exist_ok=True)
    delivered = None
    if not opts.get("no_deliver"):
        name = common.unique_deliver_name(dest, "%s 中文对照版.pdf" % title_cn)
        scripts.run_script("deliver.py", [proj, "--kind", "dual", "--name", name, "--dest", dest])
        delivered = os.path.join(dest, name)
        say("delivered: %s" % delivered)

    per, tot = common.usage_summary(usage)
    lines = ["- 路线：B/C 对照版（左译文右原页）",
             "- 页数：%d；单元：%s" % (len(nums), len(units) if units else "无（书级）"),
             "- 术语表：%d 保留英文 / %d 固定译法" % (len(g["keep_english"]), len(g["translate_pairs"])),
             "- check_dual：bad=0；QA：PASS；抽检审计：%s" % verdict.get("verdict"),
             "- 视觉审计：%s" % (va.get("verdict") if va else "跳过"),
             "- LLM 调用：%d 次（成功 %d），tokens：%d in / %d out" % (tot["calls"], tot["ok"], tot["prompt"], tot["completion"]),
             "- 用时：%.1f 分钟" % ((time.time() - t_start) / 60),
             "", "## 各阶段模型用量", "",
             "| 阶段/模型 | 调用 | 成功 | in tok | out tok |", "|---|---|---|---|---|"]
    for k in sorted(per):
        e = per[k]
        lines.append("| %s | %d | %d | %d | %d |" % (k, e["calls"], e["ok"], e["prompt"], e["completion"]))
    if va and va.get("issues"):
        lines += ["", "## 视觉审计提示（不阻塞）"] + ["- %s" % i.get("detail") for i in va["issues"]]
    if verdict.get("issues"):
        lines += ["", "## 文本审计提示"] + ["- p%s L%s %s: %s" % (i.get("page"), i.get("line"), i.get("kind"), i.get("detail"))
                                          for i in verdict["issues"][:20]]
    if delivered:
        lines += ["", "交付：`%s`" % delivered]
    rp = common.write_report(proj, "%s · 对照版报告" % title_cn, lines)
    say("report: %s" % rp)
    return {"status": "ok", "proj": proj, "delivered": delivered, "pages": len(nums),
            "tokens": tot}
