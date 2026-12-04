# -*- coding: utf-8 -*-
"""Line-structure translation engine for route B/C (facing-page).

src page  = list of lines (one paragraph per line, markers per brief).
trans page = same line count, same markers; headings/facsimile/[?] copied
verbatim; fixed structural notes mapped deterministically; everything else
goes through the translate stage (MT batch first, chat fallback).

Local validation mirrors check_dual.py so bad pages are caught before the
authoritative gate runs.
"""
import re

from . import llm, prompts

MARK_RE = re.compile(r"^(\s*)(#{1,3}|\[FIG\]|\[NOTE\]|\[FACSIMILE\]|\[\?\])\s*")
EXOTIC = set("½¼¾²³¹•♠♣♥♦♤♧♡♢ﬁﬂﬀﬃﬄ")
FIXED_NOTES = {
    "[NOTE] (Table of contents.)": "[NOTE] （目录页，不逐条翻译）",
    "[NOTE] (Full-page illustration, not translated)": "[NOTE] （整页插图，不翻译）",
}
CJK = lambda c: "\u4e00" <= c <= "\u9fff"


def read_lines(path):
    import io
    with io.open(path, encoding="utf-8") as f:
        raw = f.read().replace("\r\n", "\n")
    return [l for l in raw.split("\n") if l.strip()]


def write_lines(path, lines):
    import io
    import os
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")


def classify(s):
    t = s.strip()
    if t.startswith("##") or (t.startswith("#") and not t.startswith("#!")):
        return "copy"
    if t.startswith("[FACSIMILE]") or t.startswith("[?]"):
        return "copy"
    if t.startswith("[NOTE]"):
        return "fixed" if t in FIXED_NOTES else "note"
    return "body"


def split_segments(src_lines):
    segs, plan = [], []
    for s in src_lines:
        k = classify(s)
        if k == "copy":
            plan.append(("copy", s))
        elif k == "fixed":
            plan.append(("fixed", FIXED_NOTES[s.strip()]))
        elif k == "note":
            content = s.strip()[6:].strip()
            if content:
                plan.append(("note", len(segs)))
                segs.append(content)
            else:
                plan.append(("copy", s))
        else:
            plan.append(("body", len(segs)))
            segs.append(s.strip())
    return segs, plan


_FULL_CLOSE = "，。；：、！？）》」』】〉"
_FULL_OPEN = "（《「『【〈"


def tidy_punct(s):
    """Remove stray ASCII spaces hugging full-width punctuation (a common LLM
    artifact when an English term is kept inline, e.g. 'break ，' / 'pass 。').
    Pure formatting; never touches words, markers or line structure."""
    s = re.sub(r"[ \t]+([%s])" % _FULL_CLOSE, r"\1", s)
    s = re.sub(r"([%s])[ \t]+" % _FULL_OPEN, r"\1", s)
    return s


def normalize_quotes(texts):
    """Convert any ASCII double quote to a full-width curly quote, choosing
    open/close by streaming state across the page (in paragraph order). Existing
    curly quotes update the state too, so a quotation split across paragraphs
    still opens in the first and closes in the last. Pure punctuation fix."""
    open_state = False
    out = []
    for s in texts:
        buf = []
        for ch in s:
            if ch == "“":
                open_state = True
                buf.append(ch)
            elif ch == "”":
                open_state = False
                buf.append(ch)
            elif ch == '"':
                buf.append("”" if open_state else "“")
                open_state = not open_state
            else:
                buf.append(ch)
        out.append("".join(buf))
    return out


def assemble(plan, translated):
    out = []
    for k, v in plan:
        if k in ("copy", "fixed"):
            out.append(v)
        elif k == "note":
            out.append("[NOTE] " + tidy_punct(translated[v]))
        else:
            out.append(tidy_punct(translated[v]))
    return normalize_quotes(out)


def terms_for_mt(g):
    terms = [{"source": t, "target": t} for t in g.get("keep_english", [])]
    terms += [{"source": p["source"], "target": p["target"]}
              for p in g.get("translate_pairs", [])]
    return terms[:100]


def _parse_numbered(text, n):
    """Parse 'L001| ...' lines -> list of n strings, or None."""
    got = {}
    for ln in text.replace("\r\n", "\n").split("\n"):
        m = re.match(r"^\s*L(\d{1,4})\s*\|\s*(.*)$", ln)
        if m:
            i = int(m.group(1))
            if i in got:
                return None
            got[i] = m.group(2).strip()
    if len(got) != n or set(got) != set(range(1, n + 1)):
        return None
    return [got[i] for i in range(1, n + 1)]


def _chat_segments(cfg, segs, g, usage_path, tag):
    sysmsg = prompts.translate_chat_system(g)
    user = prompts.translate_chat_user(segs)
    text, model = llm.chat(cfg, "translate",
                           [{"role": "system", "content": sysmsg},
                            {"role": "user", "content": user}],
                           usage_path=usage_path, tag=tag)
    out = _parse_numbered(text, len(segs))
    if out is None:
        # one stricter retry
        text, model = llm.chat(cfg, "translate",
                               [{"role": "system", "content": sysmsg},
                                {"role": "user", "content": user},
                                {"role": "assistant", "content": text},
                                {"role": "user", "content":
                                 "Structure broken. Output again: EXACTLY %d lines, "
                                 "L001| through L%03d|, one per segment, nothing else."
                                 % (len(segs), len(segs))}],
                               usage_path=usage_path, tag=tag + ":retry")
        out = _parse_numbered(text, len(segs))
    if out is None:
        # last resort: per-segment calls (structure guaranteed)
        out = []
        for i, s in enumerate(segs):
            t, _ = llm.chat(cfg, "translate",
                            [{"role": "system", "content": sysmsg},
                             {"role": "user", "content": prompts.translate_chat_user([s])}],
                            usage_path=usage_path, tag=tag + ":seg%d" % (i + 1))
            p = _parse_numbered(t, 1)
            out.append(p[0] if p else t.strip())
    return out, model


def translate_segments(cfg, segs, g, usage_path=None, tag=""):
    """Translate a list of plain segments. Returns (list, model_used).

    MT batch path first when stage mode == 'mt'; line-count mismatch or any
    MT failure falls back to the chat chain (numbered protocol).
    """
    if not segs:
        return [], "(none)"
    s = cfg["stages"]["translate"]
    if s.get("mode", "chat") == "mt":
        try:
            text, model = llm.mt_translate(cfg, "\n".join(segs),
                                           terms=terms_for_mt(g),
                                           usage_path=usage_path, tag=tag)
            lines = [l.strip() for l in text.replace("\r\n", "\n").split("\n") if l.strip()]
            if len(lines) == len(segs):
                return lines, model
            llm._log(usage_path, {"stage": "translate", "model": model, "tag": tag,
                                  "ok": False, "error": "mt line mismatch %d/%d -> chat"
                                  % (len(lines), len(segs))})
        except llm.LLMError as e:
            llm._log(usage_path, {"stage": "translate", "tag": tag, "ok": False,
                                  "error": "mt failed -> chat: %s" % str(e)[:160]})
    return _chat_segments(cfg, segs, g, usage_path, tag)


def translate_page(cfg, src_lines, g, usage_path=None, tag=""):
    segs, plan = split_segments(src_lines)
    translated, model = translate_segments(cfg, segs, g, usage_path, tag)
    return assemble(plan, translated), model


def validate_page(src_lines, trans_lines):
    """Faithful mirror of check_dual.py check_page (same FAIL rules), so the
    local pre-check never diverges from the authoritative gate. Extra quality
    signals (english-based completeness) are WARNs, not FAILs - the strong-model
    audit + repair loop enforces those, exactly as the skill intends."""
    fails, warns = [], []
    o = [x for x in src_lines if x.strip()]
    t = [x for x in trans_lines if x.strip()]
    if len(o) != len(t):
        fails.append("lines %d/%d" % (len(o), len(t)))
        return fails, warns
    for i, (a, b) in enumerate(zip(o, t), 1):
        ma, mb = MARK_RE.match(a), MARK_RE.match(b)
        ka = ma.group(2) if ma else ""
        kb = mb.group(2) if mb else ""
        if ka != kb:
            fails.append("structure line %d" % i)
            continue
        if ka in ("#", "##", "###"):
            continue
        body = b[len(ka):].strip() if ka else b.strip()
        if ka == "[NOTE]" and any(CJK(c) for c in a):
            fails.append("[NOTE] source line %d is Chinese" % i)
        if ka in ("[NOTE]", "[FACSIMILE]", "[?]"):
            continue
        if '"' in body:
            fails.append("ascii quote line %d" % i)
        bad = sorted({c for c in body if c in EXOTIC})
        if bad:
            fails.append("exotic chars line %d: %s" % (i, "".join(bad)))
        if body.count("“") != body.count("”"):
            warns.append("unbalanced quotes line %d" % i)
        c = sum(1 for ch in body if CJK(ch))
        l = sum(1 for ch in body if "a" <= ch.lower() <= "z")
        if l > 120 and c < max(8, l * 0.15) and ka != "[FIG]":
            warns.append("line %d may be untranslated (cjk=%d lat=%d)" % (i, c, l))
    # ratio gate identical to check_dual: fires only when the SOURCE body itself
    # carries >=200 CJK chars (never for a pure-English source).
    o_text = "\n".join(x for x in o if not MARK_RE.match(x))
    t_text = "\n".join(x for x in t if not MARK_RE.match(x))
    oc = sum(1 for c in o_text if CJK(c))
    tc = sum(1 for c in t_text if CJK(c))
    if oc >= 200:
        ratio = tc / float(oc)
        if ratio < 0.35:
            fails.append("zh/en ratio %.2f too low" % ratio)
        elif ratio > 0.75:
            warns.append("ratio %.2f high" % ratio)
    # english-based completeness: a WARN to surface over-retained English
    s_body = "".join(a for a in o if classify(a) == "body")
    lat_en = sum(1 for c in s_body if "a" <= c.lower() <= "z")
    if lat_en >= 200 and tc / float(lat_en) < 0.30:
        warns.append("completeness %.2f low (much English kept?)" % (tc / float(lat_en)))
    return fails, warns


def parse_ids(text, ids):
    """Parse '[id] text' lines -> dict keyed by id, or None if structure broken."""
    got = {}
    for ln in text.replace("\r\n", "\n").split("\n"):
        m = re.match(r"^\s*\[([A-Za-z0-9_]+)\]\s+(.*)$", ln)
        if m:
            k = m.group(1)
            if k in got:
                return None
            got[k] = m.group(2).strip()
    if set(got) != set(ids):
        return None
    return got


def translate_ids(cfg, items, g, usage_path=None, tag=""):
    """items: [(id, english)] -> ({id: chinese}, model). Numbered-id protocol."""
    if not items:
        return {}, "(none)"
    ids = [k for k, _ in items]
    sysmsg = prompts.translate_ids_system(g)
    user = prompts.translate_ids_user(items)
    text, model = llm.chat(cfg, "translate",
                           [{"role": "system", "content": sysmsg},
                            {"role": "user", "content": user}],
                           usage_path=usage_path, tag=tag)
    got = parse_ids(text, ids)
    if got is None:
        text, model = llm.chat(cfg, "translate",
                               [{"role": "system", "content": sysmsg},
                                {"role": "user", "content": user},
                                {"role": "assistant", "content": text},
                                {"role": "user", "content":
                                 "Structure broken. Output again: exactly one line per id, "
                                 "same ids, same order, format [id] 译文, nothing else."}],
                               usage_path=usage_path, tag=tag + ":retry")
        got = parse_ids(text, ids)
    if got is None:
        got = {}
        for k, t in items:
            one, _ = llm.chat(cfg, "translate",
                              [{"role": "system", "content": sysmsg},
                               {"role": "user", "content": prompts.translate_ids_user([(k, t)])}],
                              usage_path=usage_path, tag=tag + ":" + k)
            p = parse_ids(one, [k])
            got[k] = p[k] if p else one.strip()
    norm = normalize_quotes([got[k] for k in ids])
    return {k: tidy_punct(v) for k, v in zip(ids, norm)}, model


def src_sanity(src_lines):
    """Transcription-side sanity: English only, non-empty."""
    if not src_lines:
        return ["empty transcription"]
    problems = []
    cjk = sum(1 for l in src_lines for c in l if CJK(c))
    if cjk > 0:
        problems.append("src contains %d Chinese characters (must be English)" % cjk)
    if any(l.startswith("```") for l in src_lines):
        problems.append("code fence debris in src")
    return problems
