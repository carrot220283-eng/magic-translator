# -*- coding: utf-8 -*-
r"""Build the A4 reflow edition of a route-A (vector text) magic book.

    python build_book.py "<proj>"                 # -> <proj>/out/book.pdf
    python build_book.py "<proj>" --out x.pdf --open

Inputs (all inside the project directory):
  layout.json      pages -> paragraphs {id, bbox, kind, en?} + figures; see references/pipeline.md
  trans/pNNNN.txt  "[p012_03] 中文正文"   one line per paragraph id
  book.json        optional: title_cn / title_en / author / subtitle / cover / back /
                   parts / chap_labels / toc_mode / note / note_text / printed_offset / src
  fonts/           HVBook.ttf, Head.ttf, HeadReg.ttf  (built by mk_fonts_book.py)

Layout rules (from user review rounds, non-negotiable):
  * one body font size, never shrunk to fit; full reflow, justified, 2-char indent
  * headings bold and graded; a chapter starts on a new page with a rule under the title
  * images are independent blocks, never wrapped by text, never clipped
  * TOC and page numbers are rebuilt LAST from the real layout
  * bookmarks reuse the TOC's "relative to body start" arithmetic
"""
import argparse
import io
import json
import os
import re
import sys

import pymupdf

PW, PH = 595.0, 842.0          # A4
ML, MR = 58.0, 58.0
MT, MB = 66.0, 78.0
CW = PW - ML - MR
FS = 10.5
LH = FS * 1.62
INDENT = FS * 2.0
HEAD_FS = 14.5
CHAP_FS = 24.0
PART_FS = 19.0
LABEL_FS = 11.0
FIG_LABEL_FS = 9.0
TOC_L1_FS, TOC_L1_LH = 11.4, 19.0
TOC_L2_FS, TOC_L2_LH = 9.9, 16.0
TOC_INDENT = 20.0
GREY = (0.35, 0.35, 0.35)
BLACK = (0.0, 0.0, 0.0)

# Default front-matter note. Characters are mirrored in mk_fonts_book.CN_BASE;
# if you edit this sentence, add any new characters there too (or pass
# "note_text" in book.json, which mk_fonts_book also picks up).
NOTE_DEFAULT = ("说明：本书为中文重排版，正文按中文阅读习惯重新断行，图注随图，"
                "章标题保留英文原文，魔术术语保留英文。")

NO_START = "，。、；：？！）】》”’…—·%,.;:?!)]}"
NO_END = "（【《“‘([{"

# Field labels: the source book prints EFFECT: / METHOD: / … and Chinese editions
# render them as 效果：/方法：…. Books differ in whether labels stay English, so
# book.json may override any entry with "label_map": {"effect": "EFFECT"}.
# Characters of these values must be in the font subset (mk_fonts_book reads them).
LABEL_ZH = {
    "effect": "效果", "method": "方法", "working": "操作", "preparation": "准备",
    "presentation": "表演", "handling": "手法", "patter": "台词", "comment": "评论",
    "note": "注释", "caution": "注意", "requirement": "要求", "apparatus": "道具",
    "paraphernalia": "道具", "secret": "秘密", "sleights": "手法", "suggestion": "建议",
}


def norm_label(text):
    return re.sub(r"[\s:：.．]+$", "", (text or "").strip()).strip().lower()

CJK_RE = re.compile(r"[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef\u3000-\u303f"
                    r"\u2010-\u201f\u2026\u00b7\u00d7\u00f7]")


def _utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


# ------------------------------------------------------------------- atoms
def atoms_of(text):
    """Measurable atoms: one per CJK char / fullwidth punct, one per latin word."""
    out, buf = [], ""

    def flush():
        nonlocal buf
        if buf:
            out.append(buf)
            buf = ""

    for ch in text:
        if CJK_RE.match(ch) or ch == " ":
            flush()
            out.append(ch)
        else:
            buf += ch
    flush()
    return out


def widths_of(atoms, font, fs):
    return [font.text_length(a, fontsize=fs) for a in atoms]


def wrap_atoms(atoms, ws, width, first_indent):
    """Greedy wrap + 禁则 repair -> list of [(atom, width), ...] lines."""
    lines, cur, curw = [], [], 0.0
    avail = width - first_indent
    for a, w in zip(atoms, ws):
        if cur and curw + w > avail + 0.01:
            lines.append((list(cur), curw))
            cur, curw, avail = [], 0.0, width
        cur.append((a, w))
        curw += w
    if cur:
        lines.append((list(cur), curw))

    for i in range(len(lines) - 1):
        line, used = lines[i]
        nxt, nused = lines[i + 1]
        if line and line[-1][0] and line[-1][0][-1] in NO_END:
            moved = line.pop()
            nxt.insert(0, moved)
            used -= moved[1]
            nused += moved[1]
        while nxt and nxt[0][0] and nxt[0][0][0] in NO_START and len(line) > 0:
            moved = nxt.pop(0)
            line.append(moved)
            used += moved[1]
            nused -= moved[1]
        lines[i] = (line, used)
        lines[i + 1] = (nxt, nused)
    return lines


def gap_extras(ws, avail, fs, space_w):
    """Justify one line: extra width per gap. Spaces first, then CJK gaps."""
    n = len(ws)
    if n < 2:
        return []
    slack = avail - sum(ws)
    if slack <= 0.05:
        return [0.0] * (n - 1)
    is_space = [w <= space_w * 1.05 for w in ws[:n - 1]]
    space_cap = max(space_w * 1.2, 0.1)
    char_cap = fs * 0.4
    caps = [space_cap if is_space[i] else char_cap for i in range(n - 1)]
    extras = [0.0] * (n - 1)
    order = [i for i in range(n - 1) if is_space[i]] + [i for i in range(n - 1) if not is_space[i]]
    remaining = slack
    for _ in range(50):
        live = [i for i in order if extras[i] < caps[i] - 0.01]
        if remaining <= 0.02 or not live:
            break
        share = remaining / len(live)
        for i in live:
            room = caps[i] - extras[i]
            give = min(room, share)
            extras[i] += give
            remaining -= give
            if remaining <= 0.02:
                break
    return extras


# -------------------------------------------------------------------- book
class Book(object):
    def __init__(self, proj, cfg, dry=False):
        self.proj = proj
        self.cfg = cfg
        self.dry = dry
        self.fdir = os.path.join(proj, "fonts")
        self.f_body = os.path.join(self.fdir, "HVBook.ttf")
        self.f_head = os.path.join(self.fdir, "Head.ttf")
        self.f_headr = os.path.join(self.fdir, "HeadReg.ttf")
        self.body_font = pymupdf.Font(fontfile=self.f_body)
        self.head_font = pymupdf.Font(fontfile=self.f_head)
        self.headr_font = pymupdf.Font(fontfile=self.f_headr)
        self.space_w = self.body_font.text_length(" ", fontsize=FS)
        self.doc = None if dry else pymupdf.open()
        self.page = None
        self.open = False          # a page is "current" in BOTH dry and real passes
        self.tw = None
        self.y = MT
        self.page_no = 0
        self.headings = []
        self.images_drawn = 0
        self.missing = []
        self._aliases = {}
        self.label_map = dict(LABEL_ZH)
        for key, val in (self.cfg.get("label_map") or {}).items():
            self.label_map[norm_label(key)] = val

    # -- page plumbing
    def new_page(self):
        self.flush()
        self.page_no += 1
        if not self.dry:
            self.page = self.doc.new_page(width=PW, height=PH)
            self.tw = pymupdf.TextWriter(self.page.rect)
        self.open = True
        self.y = MT
        return self.page_no

    def end_page(self):
        self.flush()
        self.page = None
        self.open = False
        self.y = MT

    def open_first(self):
        if not self.open:
            self.new_page()

    def flush(self):
        if self.dry:
            return
        if self.tw is not None and self.page is not None:
            self.tw.write_text(self.page)
            self.tw = None

    def alias(self, path):
        if path not in self._aliases:
            self._aliases[path] = "mq%d" % (len(self._aliases) + 1)
        return self._aliases[path]

    # -- primitives
    def cjk_bold(self, x, baseline, text, fs):
        """Faux bold for CJK: fill+stroke outline, one text run.

        There is no bold CJK face in the three-font set, and drawing the text
        twice would duplicate it for anyone copying from the PDF.
        """
        if self.page is None:
            return
        self.page.insert_text((x, baseline), text,
                              fontname=self.alias(self.f_body), fontfile=self.f_body,
                              fontsize=fs, render_mode=2,
                              border_width=max(0.03, fs * 0.003))

    def tw_run(self, x, baseline, text, font, fs, bold=False):
        if self.dry or not text:
            return
        if bold and font is self.body_font:
            self.cjk_bold(x, baseline, text, fs)
            return
        self.tw.append(pymupdf.Point(x, baseline), text, font=font, fontsize=fs)

    def itext(self, page, x, baseline, text, fontpath, fs, color=BLACK, center=None,
              bold=False):
        if self.dry or not text:
            return
        kw = {}
        if bold and fontpath == self.f_body:
            kw = dict(render_mode=2, border_width=max(0.03, fs * 0.003))
        page.insert_text((x, baseline), text, fontname=self.alias(fontpath),
                         fontfile=fontpath, fontsize=fs, color=color, **kw)

    def ensure(self, h):
        if not self.open:
            self.open_first()
            return
        if self.y + h > PH - MB:
            self.new_page()

    # -- body
    def body(self, text, indent=True):
        atoms = atoms_of(text)
        if not atoms:
            return
        self.open_first()
        ws = widths_of(atoms, self.body_font, FS)
        lines = wrap_atoms(atoms, ws, CW, INDENT if indent else 0.0)
        for i, (line, used) in enumerate(lines):
            if (not self.open) or self.y + LH > PH - MB:
                self.new_page()
            lw = [w for _, w in line]
            last = (i == len(lines) - 1)
            extras = [0.0] * max(0, len(line) - 1) if last else gap_extras(lw, CW, FS, self.space_w)
            x = ML + (INDENT if (i == 0 and indent) else 0.0)
            base = self.y + FS * 1.06
            for j, (a, w) in enumerate(line):
                if a.strip():
                    self.tw_run(x, base, a, self.body_font, FS)
                x += w
                if j < len(extras):
                    x += extras[j]
            self.y += LH

    # -- headings
    def heading(self, text, level, label=None):
        if level == 1:
            if self.open:
                self.new_page()
            else:
                self.open_first()
                self.y = MT + 30
            if label:
                lf, lp = self.face_for(label, self.head_font, self.f_head)
                w = lf.text_length(label, fontsize=9.5)
                self.tw_run((PW - w) / 2.0, self.y, label, lf, 9.5)
                self.y += 20
            else:
                self.y += 18
            for ln, w, f, _p in self._head_lines(text, self.head_font, self.f_head, CHAP_FS, CW):
                self.tw_run((PW - w) / 2.0, self.y + CHAP_FS, ln, f, CHAP_FS, bold=True)
                self.y += CHAP_FS * 1.22
            self.y += 8
            self._rule(self.y, PW / 2 - 30, PW / 2 + 30, 0.9)
            self.y += 26
            self.headings.append((1, text, self.page_no))
        elif level == 2:
            self.open_first()
            if self.y + 74 > PH - MB:
                self.new_page()
            self.y += 14
            for ln, w, f, _p in self._head_lines(text, self.head_font, self.f_head, HEAD_FS, CW):
                if self.y + HEAD_FS * 1.4 > PH - MB:
                    self.new_page()
                self.tw_run(ML, self.y + HEAD_FS, ln, f, HEAD_FS, bold=True)
                self.y += HEAD_FS * 1.32
            self.y += 8
            self.headings.append((2, text, self.page_no))
        else:
            self.open_first()
            if self.y + 90 > PH - MB:
                self.new_page()
            self.y += 22
            for ln, w, f, _p in self._head_lines(text, self.head_font, self.f_head, PART_FS, CW):
                self.tw_run((PW - w) / 2.0, self.y + PART_FS, ln, f, PART_FS, bold=True)
                self.y += PART_FS * 1.3
            self.y += 20
            self.headings.append((1, text, self.page_no))

    def face_for(self, text, font, path):
        """CJK must be drawn with the CJK face.

        The head faces are latin-only: drawing a Chinese title with them makes
        PyMuPDF pull in Droid Sans Fallback / Noto Serif, and the book ends up
        with more than three fonts (QA catches it, translators do not).
        """
        if CJK_RE.search(text or ""):
            return self.body_font, self.f_body
        return font, path

    def _head_lines(self, text, font, path, fs, width):
        font, path = self.face_for(text, font, path)
        atoms = atoms_of(text)
        ws = widths_of(atoms, font, fs)
        out, cur, curw = [], [], 0.0
        for a, w in zip(atoms, ws):
            if cur and curw + w > width:
                out.append(("".join(x for x, _ in cur), curw, font, path))
                cur, curw = [], 0.0
            cur.append((a, w))
            curw += w
        if cur:
            out.append(("".join(x for x, _ in cur), curw, font, path))
        return out

    def _rule(self, y, x0=ML, x1=PW - MR, w=0.6):
        if self.dry:
            return
        self.page.draw_line((x0, y), (x1, y), color=BLACK, width=w)

    def label(self, text):
        self.open_first()
        if self.y + LH * 2 > PH - MB:
            self.new_page()
        mapped = self.label_map.get(norm_label(text))
        if mapped:
            # keep the source's colon style: "METHOD:" -> "方法："；"METHOD" -> "方法"
            src_end = text.rstrip().endswith((":", "："))
            text = mapped
            if src_end and not text.rstrip().endswith((":", "：")):
                text += "："
        self.y += 7
        lf, _lp = self.face_for(text, self.head_font, self.f_head)
        self.tw_run(ML, self.y + LABEL_FS, text, lf, LABEL_FS, bold=True)
        self.y += LH * 1.05

    def figlabel(self, text):
        self.open_first()
        if self.y + LH > PH - MB:
            self.new_page()
        w = self.body_font.text_length(text, fontsize=FIG_LABEL_FS)
        self.itext(self.page, (PW - w) / 2.0, self.y + FIG_LABEL_FS, text,
                   self.f_body, FIG_LABEL_FS, color=GREY)
        self.y += FIG_LABEL_FS * 2.0

    def image(self, path, caption=None, kind="art"):
        if not path:
            return
        if not os.path.isabs(path):
            path = os.path.join(self.proj, path)
        if not os.path.exists(path):
            self.missing.append(os.path.basename(path))
            return
        try:
            pix = pymupdf.Pixmap(path)
        except Exception:
            self.missing.append(os.path.basename(path))
            return
        w, h = float(pix.width), float(pix.height)
        if w <= 0 or h <= 0:
            return
        max_w = CW if kind == "art" else CW * 0.72
        max_h = 330.0
        scale = min(max_w / w, max_h / h, 1.6 if kind == "art" else 1.0)
        dw, dh = w * scale, h * scale
        self.open_first()
        if self.y + dh + 28 > PH - MB:
            if self.y > MT + 40 and dh + 28 <= PH - MB - MT:
                self.new_page()
            else:
                dh = max(0.0, PH - MB - self.y - 28)
                dw = dw * (dh / (h * scale)) if h * scale else 0.0
        if dh < 12:
            return
        x = ML + (CW - dw) / 2.0
        if not self.dry:
            rect = pymupdf.Rect(x, self.y, x + dw, self.y + dh)
            self.page.insert_image(rect, filename=path, keep_proportion=True)
        self.images_drawn += 1
        self.y += dh + 6
        if caption:
            self.figlabel(caption)
        else:
            self.y += 8

    # -- front matter
    def cover(self, src_pdf, page_index):
        self.flush()
        self.page_no += 1
        if self.dry:
            self.page = None
            self.open = False
            return
        page = self.doc.new_page(width=PW, height=PH)
        self.page = page
        self.tw = None
        try:
            sdoc = pymupdf.open(src_pdf)
            src = sdoc[page_index]
            zoom = max(PW / src.rect.width, PH / src.rect.height) * 1.7
            pix = src.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom))
            data = pix.tobytes("jpeg", jpg_quality=88)
            sdoc.close()
            page.insert_image(pymupdf.Rect(0, 0, PW, PH), stream=data)
        except Exception as e:
            print("  !! cover render failed: %s" % e)
        self.page = None
        self.open = False
        self.y = MT

    def titlepage(self):
        self.new_page()
        cfg = self.cfg
        y = 190.0
        for ln, w, f, _p in self._head_lines(cfg.get("title_cn") or "",
                                            self.head_font, self.f_head, 30.0, CW):
            self.tw_run((PW - w) / 2.0, y, ln, f, 30.0, bold=True)
            y += 42
        if cfg.get("subtitle"):
            y += 8
            for ln, w, f, _p in self._head_lines(cfg["subtitle"], self.head_font,
                                                self.f_head, 15.0, CW):
                self.tw_run((PW - w) / 2.0, y, ln, f, 15.0, bold=True)
                y += 22
        if cfg.get("title_en"):
            y += 12
            for ln, w, f, _p in self._head_lines(cfg["title_en"].upper(), self.headr_font,
                                                self.f_headr, 12.0, CW):
                self.tw_run((PW - w) / 2.0, y, ln, f, 12.0)
                y += 18
        if cfg.get("author"):
            y = 560.0
            for ln, w, f, _p in self._head_lines(cfg["author"], self.headr_font,
                                                self.f_headr, 13.0, CW):
                self.tw_run((PW - w) / 2.0, y, ln, f, 13.0)
                y += 20
        self.flush()
        self.page = None
        self.open = False
        self.y = MT

    def notepage(self, text):
        self.new_page()
        # sit the note about a third of the way down, like a real 说明 page
        self.y = MT + (PH - MT - MB) * 0.30
        self.body(text or NOTE_DEFAULT, indent=False)
        self.flush()
        self.page = None
        self.open = False
        self.y = MT

    # -- TOC bookkeeping
    def toc_entries(self):
        """TOC rows; toc_mode="chapters" keeps level 1 only (bookmarks stay full)."""
        if str(self.cfg.get("toc_mode") or "").lower() in ("chapters", "chapter"):
            rows = [h for h in self.headings if h[0] == 1]
            return rows or list(self.headings)
        return list(self.headings)

    def toc_pages(self):
        cap = PH - MB - MT - 60
        pages, y = 1, 0.0
        for lvl, _t, _p in self.toc_entries():
            h = TOC_L1_LH if lvl == 1 else TOC_L2_LH
            if y + h > cap:
                pages += 1
                y = 0.0
            y += h
        return pages


# ---------------------------------------------------------------- project IO
def load_cfg(proj):
    cfg = {}
    cfg_path = os.path.join(proj, "book.json")
    if os.path.exists(cfg_path):
        with io.open(cfg_path, encoding="utf-8") as f:
            cfg = json.load(f)
    with io.open(os.path.join(proj, "layout.json"), encoding="utf-8") as f:
        layout = json.load(f)
    meta = layout.get("meta") or {}
    for key in ("title_cn", "title_en", "author", "subtitle", "src"):
        if not cfg.get(key) and meta.get(key):
            cfg[key] = meta[key]
    if not cfg.get("title_cn"):
        cfg["title_cn"] = os.path.basename(os.path.abspath(proj).rstrip("\\/"))
    # a relative src in book.json / layout.json is relative to the project dir
    src = cfg.get("src")
    if src and not os.path.isabs(src):
        cand = os.path.join(proj, src)
        if os.path.exists(cand):
            cfg["src"] = cand
    return cfg, layout


def load_trans(proj):
    tdir = os.path.join(proj, "trans")
    if not os.path.isdir(tdir):
        raise SystemExit("no trans/ in %s" % proj)
    out = {}
    for name in sorted(os.listdir(tdir)):
        m = re.match(r"p(\d+)\.txt$", name)
        if not m:
            continue
        items = {}
        with io.open(os.path.join(tdir, name), encoding="utf-8") as f:
            for ln in f:
                ln = ln.rstrip("\r\n")
                if not ln.strip():
                    continue
                mm = re.match(r"^\[([A-Za-z0-9_]+)\]\s+(\S.*)$", ln)
                if mm:
                    items[mm.group(1)] = mm.group(2).strip()
        out[int(m.group(1))] = items
    return out


def build_stream(layout):
    stream = []
    for page in layout.get("pages", []):
        items = []
        for p in page.get("paras", []):
            if p.get("skip"):
                continue
            items.append(("p", p, (p.get("bbox") or [0, 0, 0, 0])[1]))
        for f in page.get("figs", []):
            items.append(("f", f, (f.get("bbox") or [0, 0, 0, 0])[1]))
        items.sort(key=lambda t: t[2])
        for i, (kind, obj, _y) in enumerate(items):
            if kind == "p" and obj.get("kind") == "figlabel":
                for j in range(i - 1, -1, -1):
                    if items[j][0] == "f":
                        items[j][1].setdefault("caption_id", obj.get("id"))
                        obj["_attached"] = True      # drawn under the figure, not inline
                        break
        stream.append((page["page"], items))
    return stream


def page_text(trans, num, obj):
    txt = trans.get(num, {}).get(obj["id"])
    if txt is None:
        txt = obj.get("en") or obj.get("text") or ""
    return txt


def run_items(book, stream, trans, count_missing):
    for num, items in stream:
        for kind, obj, _y in items:
            if kind == "f":
                cap = None
                cid = obj.get("caption_id")
                if cid:
                    cap = trans.get(num, {}).get(cid) or obj.get("caption")
                book.image(obj.get("file", ""), cap, obj.get("kind", "art"))
                continue
            text = page_text(trans, num, obj)
            if obj.get("_attached"):
                continue                             # caption already drawn by book.image()
            if not text:
                continue
            k = obj.get("kind", "body")
            if k == "chapter":
                book.heading(text, 1, obj.get("label"))
            elif k == "part":
                book.heading(text, 0)
            elif k == "section":
                book.heading(text, 2)
            elif k == "label":
                book.label(text)
            elif k == "figlabel":
                book.figlabel(text)
            else:
                book.body(text)
            if count_missing and not trans.get(num, {}).get(obj["id"]):
                book.missing.append(obj["id"])


# ------------------------------------------------------------------ builder
def build(proj, cfg, layout, trans, out_path):
    stream = build_stream(layout)
    printed_offset = int(cfg.get("printed_offset") or 0)
    cover_idx = cfg.get("cover")

    # pass 1 - dry: measure pages, collect heading -> body page numbers
    dry = Book(proj, cfg, dry=True)
    if cover_idx is not None:
        dry.cover(cfg.get("src"), int(cover_idx))
    dry.titlepage()
    if cfg.get("note", True):
        dry.notepage(cfg.get("note_text"))
    front_pages = dry.page_no
    run_items(dry, stream, trans, count_missing=False)
    body_pages = dry.page_no - front_pages
    headings = [(lvl, t, pno - front_pages) for lvl, t, pno in dry.headings]
    toc_pages = dry.toc_pages()
    body_start = front_pages + toc_pages + 1

    # pass 2 - real
    book = Book(proj, cfg, dry=False)
    if cover_idx is not None:
        book.cover(cfg.get("src"), int(cover_idx))
    book.titlepage()
    if cfg.get("note", True):
        book.notepage(cfg.get("note_text"))
    assert book.page_no == front_pages, "front matter page count drifted"

    toc_pages_real = dry.toc_pages()
    toc_page_nos = []
    for _ in range(toc_pages_real):
        toc_page_nos.append(book.new_page() + 0)
    book.page_no = body_start - 1
    book.page = None
    book.tw = None
    book.y = MT

    run_items(book, stream, trans, count_missing=True)
    book.flush()
    real_body_pages = book.page_no - (body_start - 1)
    if real_body_pages != body_pages:
        print("WARN: dry pass planned %d body pages, built %d - verify page numbers"
              % (body_pages, real_body_pages))

    toc_rows = headings
    if str(cfg.get("toc_mode") or "").lower() in ("chapters", "chapter"):
        toc_rows = [h for h in headings if h[0] == 1] or headings
    draw_toc(book, toc_page_nos, toc_rows, body_start, printed_offset)

    last_page = book.page_no
    for pno in range(body_start, last_page + 1):
        page = book.doc[pno - 1]
        label = "第 %d 页" % (pno - body_start + 1 + printed_offset)
        w = book.body_font.text_length(label, fontsize=9.0)
        book.itext(page, (PW - w) / 2.0, PH - 46, label, book.f_body, 9.0, color=GREY)

    bookmarks = [[lvl, title, body_start + rel - 1] for lvl, title, rel in headings]
    if bookmarks:
        _norm, _prev = [], 0
        for _i, (_lvl, _title, _pno) in enumerate(bookmarks):
            _lvl = max(1, 1 if _i == 0 else min(_lvl, _prev + 1))
            _norm.append([_lvl, _title, _pno])
            _prev = _lvl
        book.doc.set_toc(_norm)
    book.doc.set_metadata({
        "title": cfg.get("title_cn") or "",
        "author": cfg.get("author") or "",
        "subject": cfg.get("title_en") or "",
        "creator": "magic-book-translation/build_book.py",
        "producer": "PyMuPDF",
    })
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    book.doc.save(out_path, garbage=3, deflate=True)
    book.doc.close()

    print("front     : %d page(s) (cover/title/note) + %d TOC page(s)"
          % (front_pages, toc_pages_real))
    print("body      : %d page(s), first body page = %d" % (real_body_pages, body_start))
    print("headings  : %d  |  figures drawn: %d" % (len(headings), book.images_drawn))
    if book.missing:
        print("!! %d item(s) lacked translation/file: %s"
              % (len(book.missing), " ".join(str(x) for x in book.missing[:10])))
    print("size      : %.2f MB" % (os.path.getsize(out_path) / 1048576.0))
    print("output    : %s" % out_path)
    return 0 if not book.missing else 2


def draw_toc(book, toc_page_nos, headings, body_start, printed_offset):
    if not toc_page_nos or not headings:
        return
    idx = 0
    for pi, pno in enumerate(toc_page_nos):
        page = book.doc[pno - 1]
        head = "目  录" if pi == 0 else "目  录（续）"
        hfont, hpath = book.face_for(head, book.head_font, book.f_head)
        w = hfont.text_length(head, fontsize=18.0)
        book.itext(page, (PW - w) / 2.0, MT + 34, head, hpath, 18.0, bold=True)
        page.draw_line((ML, MT + 46), (PW - MR, MT + 46), color=BLACK, width=0.8)
        y = MT + 74
        while idx < len(headings):
            lvl, title, rel = headings[idx]
            fs = TOC_L1_FS if lvl == 1 else TOC_L2_FS
            lh = TOC_L1_LH if lvl == 1 else TOC_L2_LH
            if y + lh > PH - MB:
                break
            indent = 0.0 if lvl == 1 else TOC_INDENT
            fnt, path = book.face_for(title, book.head_font if lvl == 1 else book.body_font,
                                      book.f_head if lvl == 1 else book.f_body)
            max_w = CW - indent - 46
            label = title
            while label and fnt.text_length(label, fontsize=fs) > max_w:
                label = label[:-1]
            if label != title:
                label = label[:-1] + "…"
            tw_ = fnt.text_length(label, fontsize=fs)
            book.itext(page, ML + indent, y, label, path, fs, bold=(lvl == 1))
            pstr = str(body_start + rel - 1 + printed_offset)
            pw_ = book.body_font.text_length(pstr, fontsize=fs)
            book.itext(page, PW - MR - pw_, y, pstr, book.f_body, fs)
            x0 = ML + indent + tw_ + 6
            x1 = PW - MR - pw_ - 6
            if x1 > x0:
                page.draw_line((x0, y - fs * 0.4), (x1, y - fs * 0.4),
                               color=(0.45, 0.45, 0.45), width=0.6,
                               lineCap=1, dashes="[0.01 2.4 0.8 2.4] 0")
            y += lh
            idx += 1
        if idx >= len(headings):
            break


def main(argv=None):
    _utf8_stdout()
    ap = argparse.ArgumentParser(
        prog="build_book.py",
        description="Build the A4 reflow edition from layout.json + trans/ + book.json.")
    ap.add_argument("proj", nargs="?", default=".", help="project directory")
    ap.add_argument("--out", default=None, help="output PDF (default <proj>/out/book.pdf)")
    ap.add_argument("--open", action="store_true", help="open the PDF when done")
    args = ap.parse_args(argv)

    proj = os.path.abspath(args.proj)
    for need in ("layout.json", "trans"):
        if not os.path.exists(os.path.join(proj, need)):
            raise SystemExit("%s missing in %s" % (need, proj))
    for need in ("HVBook.ttf", "Head.ttf", "HeadReg.ttf"):
        if not os.path.exists(os.path.join(proj, "fonts", need)):
            raise SystemExit("fonts/%s missing - run mk_fonts_book.py first" % need)
    cfg, layout = load_cfg(proj)
    trans = load_trans(proj)
    out = args.out or os.path.join(proj, "out", "book.pdf")
    print("project   : %s" % proj)
    print("title     : %s / %s" % (cfg.get("title_cn"), cfg.get("title_en") or "-"))
    print("pages     : %d in layout.json, %d translated"
          % (len(layout.get("pages", [])), len(trans)))
    rc = build(proj, cfg, layout, trans, out)
    if args.open and hasattr(os, "startfile"):
        os.startfile(out)  # noqa: S606
    return rc


if __name__ == "__main__":
    sys.exit(main())
