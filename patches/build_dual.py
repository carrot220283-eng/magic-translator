# -*- coding: utf-8 -*-
r"""Build the facing edition: Chinese on the left panel, the original page on the right.

    python build_dual.py "<proj>"             # -> <proj>/out/dual.pdf
    python build_dual.py "<proj>" --open

Inputs:
  meta.json      panel_w / panel_h (original page size in pt), page_dpi, title_cn,
                 title_en, author, subtitle, cover_page
  pages/pNNNN.jpg  original page images (from prep_dual.py)
  trans/pNNNN.txt  translation, same line structure as ocr/pNNNN.txt
  fonts/           HV.ttf, Head.ttf, HeadReg.ttf (from mk_fonts_dual.py)

Rules:
  * one canvas = one original page; if the translation does not fit, the next
    canvas repeats the SAME original page and is labelled "译文 2", "译文 3"
  * a chapter heading starts a new canvas (also repeating the original page)
  * the original page is never cropped, sliced or covered by text
  * footer: "原书第 N 页 · 译文" / "原书第 N 页 · 译文 2"
"""
import argparse
import io
import json
import os
import re
import sys

import pymupdf

FS0 = 11.5
LH_F = 1.72
INDENT_F = 2.0
CHAP_FS0 = 15.0
SECT_FS0 = 12.5
FOOT_FS = 8.0

# Default note page. Keep in sync with mk_fonts_dual.NOTE_BASE (or pass
# "note" in meta.json, which mk_fonts_dual also reads).
NOTE_DEFAULT = ("说明：每一页左侧为中文译文，右侧为同一页的原书扫描图。译文中的章节标题、"
                "魔术术语、人名与书名保留英文原文；影印件页与整页插图保留原图，不另作翻译。")


def _utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


CJK_RE = re.compile(r"[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef\u3000-\u303f"
                    r"\u2010-\u201f\u2026\u00b7]")
NO_START = "，。、；：？！）】》”’…—·%,.;:?!)]}"
NO_END = "（【《“‘([{"


def atoms_of(text):
    out, buf = [], ""
    for ch in text:
        if CJK_RE.match(ch):
            if buf:
                out.append(buf)
                buf = ""
            out.append(ch)
        elif ch == " ":
            if buf:
                out.append(buf)
                buf = ""
            out.append(" ")
        else:
            buf += ch
    if buf:
        out.append(buf)
    return out


def wrap_atoms(atoms, ws, width, first_indent):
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
        if line and line[-1][0][-1] in NO_END:
            moved = line.pop()
            nxt.insert(0, moved)
            used -= moved[1]
            nused += moved[1]
        while nxt and nxt[0][0] and nxt[0][0][0] in NO_START and line:
            moved = nxt.pop(0)
            line.append(moved)
            used += moved[1]
            nused -= moved[1]
        lines[i] = (line, used)
        lines[i + 1] = (nxt, nused)
    return lines


def plain_lines(text, font, fs, width):
    """Wrap a standalone line block (titles, notes) with CJK 禁则 repair."""
    atoms = atoms_of(text)
    ws = [font.text_length(a, fontsize=fs) for a in atoms]
    lines = wrap_atoms(atoms, ws, width, 0.0)
    out = []
    for line, used in lines:
        s = "".join(x for x, _ in line).strip()
        if s:
            out.append((s, sum(w for a, w in line if a.strip())))
    return out


def parse_trans(path):
    blocks = []
    with io.open(path, encoding="utf-8") as f:
        for ln in f:
            s = ln.rstrip("\r\n")
            if not s.strip():
                continue
            if s.startswith("##"):
                blocks.append(("chapter", s[2:].strip()))
            elif s.startswith("#") and not s.startswith("#!"):
                blocks.append(("section", s[1:].strip()))
            elif s.startswith("[NOTE]"):
                blocks.append(("note", s[6:].strip()))
            elif s.startswith("[FACSIMILE]"):
                blocks.append(("facsimile", s[11:].strip()))
            elif s.startswith("[FIG]"):
                blocks.append(("fig", s[5:].strip()))
            elif s.startswith("[?]"):
                blocks.append(("body", s[3:].strip()))
            else:
                blocks.append(("body", s.strip()))
    return blocks


def _load_pgnum(proj, meta):
    """`pgnum.tsv` maps PDF page -> printed page (two integer columns).

    A scan often carries its own numbering (front matter unnumbered, or the
    printed page laps the PDF index); a single global offset is a lie for those
    books, so the table wins when present and the offset is only the fallback.
    """
    name = meta.get("pgnum_file") or "pgnum.tsv"
    path = os.path.join(proj, name)
    table = {}
    if not os.path.exists(path):
        return table
    for line in io.open(path, encoding="utf-8"):
        parts = line.replace("\t", " ").split()
        if len(parts) >= 2 and parts[0].lstrip("-").isdigit() and parts[1].lstrip("-").isdigit():
            table[int(parts[0])] = int(parts[1])
    return table


class Dual(object):
    def __init__(self, proj, meta, dry=False):
        self.proj = proj
        self.meta = meta
        self.fdir = os.path.join(proj, "fonts")
        self.doc = pymupdf.open()
        self.pw = float(meta.get("panel_w") or 612.0)
        self.ph = float(meta.get("panel_h") or 792.0)
        self.W = self.pw * 2.0
        self.H = self.ph
        # Scale the type with the panel. The upstream cap of 1.15 assumed a
        # letter-sized original; a large-format scan (MINT 2: 1366x1917 pt,
        # Olram: 1552x2142 pt) then got 13 pt text on a 1366 pt panel - half the
        # relative size of a normal book, i.e. unreadably small once the spread
        # is fit to the screen. Keep the proportions of a 612 pt reference page.
        self.scale = max(0.8, min(3.0, self.pw / 612.0))
        scale = self.scale
        self.FS = FS0 * scale
        self.CHAP_FS = CHAP_FS0 * scale
        self.SECT_FS = SECT_FS0 * scale
        self.LH = self.FS * LH_F
        self.M = max(34.0, min(64.0 * scale, self.pw * 0.075))
        self.FOOT_FS = FOOT_FS * scale
        self.CW = self.pw - 2 * self.M
        # the number printed on the original page may differ from the PDF index
        self.printed_offset = int(meta.get("printed_offset") or 0)
        self.pgnum = _load_pgnum(proj, meta)
        # some scanned books are set in two columns; the panel follows the page
        self.cols = max(1, min(2, int(meta.get("columns") or 1)))
        self.gutter = self.FS * 1.8 if self.cols == 2 else 0.0
        self.col_w = (self.CW - self.gutter) / self.cols
        self.col = 0
        self.f_body = pymupdf.Font(fontfile=os.path.join(self.fdir, "HV.ttf"))
        self.f_head = pymupdf.Font(fontfile=os.path.join(self.fdir, "Head.ttf"))
        self.f_headr = pymupdf.Font(fontfile=os.path.join(self.fdir, "HeadReg.ttf"))
        self.space_w = self.f_body.text_length(" ", fontsize=self.FS)
        self.page = None
        self.tw = None
        self.y = self.M
        self.page_no = 0
        self.cur_src = 0
        self.part = 0
        self.headings = []
        self.blank = 0

    # -- canvas
    def x0(self):
        """Left edge of the current text column."""
        return self.M + self.col * (self.col_w + self.gutter)

    def flush(self):
        if self.tw is not None and self.page is not None:
            self.tw.write_text(self.page)
            self.tw = None

    def new_canvas(self, src_num, part=1):
        self.flush()
        self.page = self.doc.new_page(width=self.W, height=self.H)
        self.page_no += 1
        self.tw = pymupdf.TextWriter(pymupdf.Rect(0, 0, self.pw, self.H))
        self.cur_src = src_num
        self.part = part
        self.col = 0
        self.y = self.M
        self.page.draw_line((self.pw, 0), (self.pw, self.H), color=(0.78, 0.78, 0.78), width=0.8)
        img = os.path.join(self.proj, "pages", "p%04d.jpg" % src_num)
        if os.path.exists(img):
            inset = 12.0 * self.scale
            box = pymupdf.Rect(self.pw + inset, inset, self.W - inset,
                               self.H - inset - 16 * self.scale)
            self.page.insert_image(box, filename=img, keep_proportion=True)
        else:
            self.blank += 1
            self.tw.append((self.pw + 40 * self.scale, self.H / 2),
                           "missing page image p%04d" % src_num,
                           font=self.f_headr, fontsize=9 * self.scale)
        foot = "原书第 %d 页 · 译文" % self.plabel(src_num)
        if part > 1:
            foot += " %d" % part
        w = self.f_body.text_length(foot, fontsize=self.FOOT_FS)
        self.page.insert_text(((self.pw - w) / 2.0, self.H - 22 * self.scale), foot,
                              fontname="fb", fontfile=os.path.join(self.fdir, "HV.ttf"),
                              fontsize=self.FOOT_FS, color=(0.35, 0.35, 0.35))

    def plabel(self, src_num):
        """Printed page number: pgnum.tsv wins, else PDF page + printed_offset."""
        return self.pgnum.get(src_num, src_num + self.printed_offset)

    def new_page(self):
        """Start a fresh canvas page (same source page, part+1)."""
        self.new_canvas(self.cur_src or 1, self.part + 1)

    def overflow(self):
        """Next text column, or the next canvas page when the columns are full."""
        if self.col + 1 < self.cols:
            self.col += 1
            self.y = self.M
            return
        self.new_page()

    def ensure(self, h):
        if self.page is None:
            self.new_canvas(self.cur_src or 1, 1)
        if self.y + h > self.H - self.M - 10:
            self.overflow()
            return True
        return False

    # -- blocks
    def body(self, text):
        if not text:
            return
        atoms = atoms_of(text)
        if not atoms:
            return
        if self.page is None:
            self.new_canvas(self.cur_src or 1, 1)
        ws = [self.f_body.text_length(a, fontsize=self.FS) for a in atoms]
        lines = wrap_atoms(atoms, ws, self.col_w, self.FS * INDENT_F)
        for i, (line, used) in enumerate(lines):
            if self.y + self.LH > self.H - self.M - 8:
                self.overflow()
            lw = [w for _, w in line]
            last = (i == len(lines) - 1)
            extras = [0.0] * max(0, len(line) - 1)
            if not last:
                slack = self.col_w - sum(lw)
                if slack > 0 and len(line) > 1:
                    caps = [self.space_w * 1.2 if w <= self.space_w * 1.05 else self.FS * 0.4
                            for w in lw[:len(lw) - 1]]
                    rem = slack
                    for _ in range(40):
                        live = [j for j in range(len(caps)) if extras[j] < caps[j] - 0.01]
                        if rem <= 0.02 or not live:
                            break
                        share = rem / len(live)
                        for j in live:
                            give = min(caps[j] - extras[j], share)
                            extras[j] += give
                            rem -= give
                            if rem <= 0.02:
                                break
            x = self.x0() + (self.FS * INDENT_F if (i == 0) else 0.0)
            base = self.y + self.FS * 1.05
            for j, (a, w) in enumerate(line):
                if a.strip():
                    self.tw.append(pymupdf.Point(x, base), a, font=self.f_body, fontsize=self.FS)
                x += w
                if j < len(extras):
                    x += extras[j]
            self.y += self.LH

    def chapter(self, text):
        if self.page is not None and (self.col or self.y > self.M + 30):
            self.new_page()
        if self.page is None:
            self.new_canvas(self.cur_src or 1, 1)
        self.y += 14
        hf = self.f_body if CJK_RE.search(text or "") else self.f_head
        for ln, w in plain_lines(text, hf, self.CHAP_FS, self.CW):
            if self.y + self.CHAP_FS * 1.5 > self.H - self.M:
                self.overflow()
            self.tw.append(pymupdf.Point(self.M, self.y + self.CHAP_FS), ln,
                           font=hf, fontsize=self.CHAP_FS)
            self.y += self.CHAP_FS * 1.3
        self.y += 4
        self.page.draw_line((self.M, self.y), (self.pw - self.M, self.y),
                            color=(0, 0, 0), width=0.7)
        self.y += 16
        self.headings.append((1, text, self.page_no))

    def section(self, text):
        if self.page is None:
            self.new_canvas(self.cur_src or 1, 1)
        if self.y + self.SECT_FS * 3 > self.H - self.M:
            self.overflow()
        self.y += 10
        sf = self.f_body if CJK_RE.search(text or "") else self.f_head
        for ln, w in plain_lines(text, sf, self.SECT_FS, self.col_w):
            if self.y + self.SECT_FS * 1.6 > self.H - self.M:
                self.overflow()
            self.tw.append(pymupdf.Point(self.x0(), self.y + self.SECT_FS), ln,
                           font=sf, fontsize=self.SECT_FS)
            self.y += self.SECT_FS * 1.4
        self.y += 6
        self.headings.append((2, text, self.page_no))

    def note(self, text):
        if not text:
            return
        size = self.FS * 0.92
        if self.page is None:
            self.new_canvas(self.cur_src or 1, 1)
        for ln, w in plain_lines(text, self.f_body, size, self.col_w):
            if self.y + size * 1.7 > self.H - self.M:
                self.overflow()
            self.tw.append(pymupdf.Point(self.x0(), self.y + size), ln,
                           font=self.f_body, fontsize=size)
            self.y += size * 1.6
        self.y += 4

    def fig(self, text):
        if not text:
            return
        size = self.FS * 0.9
        if self.page is None:
            self.new_canvas(self.cur_src or 1, 1)
        for ln, w in plain_lines(text, self.f_body, size, self.col_w):
            if self.y + size * 1.7 > self.H - self.M:
                self.overflow()
            self.tw.append(pymupdf.Point(self.x0(), self.y + size), ln,
                           font=self.f_body, fontsize=size)
            self.y += size * 1.6
        self.y += 6


def front_matter(book, meta):
    page = book.doc.new_page(width=book.W, height=book.H)
    book.page_no += 1
    title = meta.get("title_cn") or ""
    en = meta.get("title_en") or ""
    author = meta.get("author") or ""
    sub = meta.get("subtitle") or ""
    f_body = os.path.join(book.fdir, "HV.ttf")
    f_head = os.path.join(book.fdir, "Head.ttf")
    f_headr = os.path.join(book.fdir, "HeadReg.ttf")

    def face(text, latin_font, latin_path):
        """CJK titles need the body face; a latin face renders them as tofu."""
        if CJK_RE.search(text or ""):
            return book.f_body, f_body
        return latin_font, latin_path

    y = book.H * 0.32
    cs = book.scale
    tf, tp = face(title, book.f_head, f_head)
    for ln, w in plain_lines(title, tf, 28.0 * cs, book.W * 0.8):
        page.insert_text(((book.W - w) / 2.0, y), ln, fontname="fh",
                         fontfile=tp, fontsize=28.0 * cs)
        y += 40 * cs
    if sub:
        y += 6 * cs
        sf, sp = face(sub, book.f_head, f_head)
        for ln, w in plain_lines(sub, sf, 15.0 * cs, book.W * 0.8):
            page.insert_text(((book.W - w) / 2.0, y), ln, fontname="fh",
                             fontfile=sp, fontsize=15.0 * cs)
            y += 22 * cs
    if en:
        y += 10 * cs
        for ln, w in plain_lines(en.upper(), book.f_headr, 12.0 * cs, book.W * 0.8):
            page.insert_text(((book.W - w) / 2.0, y), ln, fontname="fr",
                             fontfile=f_headr, fontsize=12.0 * cs)
            y += 18 * cs
    if author:
        y += 60 * cs
        af, ap = face(author, book.f_headr, f_headr)
        for ln, w in plain_lines(author, af, 13.0 * cs, book.W * 0.8):
            page.insert_text(((book.W - w) / 2.0, y), ln, fontname="fr",
                             fontfile=ap, fontsize=13.0 * cs)
            y += 20 * cs

    note = meta.get("note_text") or meta.get("note") or NOTE_DEFAULT
    page2 = book.doc.new_page(width=book.W, height=book.H)
    book.page_no += 1
    y = book.H * 0.42
    # keep the note on the left panel so it reads as a page, not a banner
    for ln, w in plain_lines(note, book.f_body, book.FS, book.pw * 0.76):
        page2.insert_text((book.pw * 0.12, y), ln, fontname="fb", fontfile=f_body,
                          fontsize=book.FS)
        y += book.LH
    book.page = None
    book.tw = None


def main(argv=None):
    _utf8_stdout()
    ap = argparse.ArgumentParser(
        prog="build_dual.py",
        description="Build the left-Chinese / right-original facing edition.")
    ap.add_argument("proj", nargs="?", default=".", help="project dir")
    ap.add_argument("--out", default=None, help="output PDF (default <proj>/out/dual.pdf)")
    ap.add_argument("--open", action="store_true", help="open the PDF when done")
    ap.add_argument("--limit", type=int, default=0, help="only the first N source pages (debug)")
    args = ap.parse_args(argv)

    proj = os.path.abspath(args.proj)
    meta_path = os.path.join(proj, "meta.json")
    if not os.path.exists(meta_path):
        raise SystemExit("meta.json missing - run prep_dual.py first")
    with io.open(meta_path, encoding="utf-8") as f:
        meta = json.load(f)
    for need in ("HV.ttf", "Head.ttf", "HeadReg.ttf"):
        if not os.path.exists(os.path.join(proj, "fonts", need)):
            raise SystemExit("fonts/%s missing - run mk_fonts_dual.py first" % need)

    pages = sorted(int(m.group(1)) for m in
                   (re.match(r"p(\d+)\.jpg$", n) for n in os.listdir(os.path.join(proj, "pages")))
                   if m)
    if args.limit:
        pages = pages[:args.limit]
        print("LIMIT     : only %d page(s) - this is a debug build" % len(pages))
    if not pages:
        raise SystemExit("no page images; run prep_dual.py")
    print("project   : %s" % proj)
    print("pages     : %d source page(s)" % len(pages))
    print("canvas    : %.1f x %.1f pt (2 x panel %.1f x %.1f)"
          % (2 * float(meta.get("panel_w") or 612), float(meta.get("panel_h") or 792),
             float(meta.get("panel_w") or 612), float(meta.get("panel_h") or 792)))

    book = Dual(proj, meta)
    front_matter(book, meta)
    missing_trans = []
    for num in pages:
        tpath = os.path.join(proj, "trans", "p%04d.txt" % num)
        book.new_canvas(num, 1)
        if not os.path.exists(tpath):
            missing_trans.append(num)
            book.note("[NOTE] （本页尚无译文）")
            continue
        for kind, text in parse_trans(tpath):
            if kind == "chapter":
                book.chapter(text)
            elif kind == "section":
                book.section(text)
            elif kind == "note":
                book.note(text)
            elif kind == "facsimile":
                book.note(text or "[FACSIMILE]")
            elif kind == "fig":
                book.fig(text)
            else:
                book.body(text)
    book.flush()

    toc = [[lvl, title, pno] for lvl, title, pno in book.headings]
    if toc:
        _norm, _prev = [], 0
        for _i, (_lvl, _title, _pno) in enumerate(toc):
            _lvl = max(1, 1 if _i == 0 else min(_lvl, _prev + 1))
            _norm.append([_lvl, _title, _pno])
            _prev = _lvl
        book.doc.set_toc(_norm)
    book.doc.set_metadata({
        "title": meta.get("title_cn") or "",
        "author": meta.get("author") or "",
        "subject": meta.get("title_en") or "",
        "creator": "magic-book-translation/build_dual.py",
        "producer": "PyMuPDF",
    })
    out = args.out or os.path.join(proj, "out", "dual.pdf")
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    book.doc.save(out, garbage=3, deflate=True)
    book.doc.close()
    print("output    : %s" % out)
    print("pages     : %d canvas page(s) for %d source page(s)" % (book.page_no, len(pages)))
    print("size      : %.2f MB" % (os.path.getsize(out) / 1048576.0))
    if missing_trans:
        print("!! %d source page(s) without translation: %s"
              % (len(missing_trans), " ".join("p%04d" % p for p in missing_trans[:10])))
    if book.blank:
        print("!! %d canvas page(s) missed their original image" % book.blank)
    if args.open and hasattr(os, "startfile"):
        os.startfile(out)  # noqa: S606
    return 0 if not missing_trans else 2


if __name__ == "__main__":
    sys.exit(main())
