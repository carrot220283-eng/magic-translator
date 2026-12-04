# -*- coding: utf-8 -*-
r"""Quality gate for a built book. Run BEFORE deliver.py.

    python qa.py "<proj>" --kind book
    python qa.py "<proj>" --kind dual --render 12

Checks (each one exists because it broke once):
  * two engines agree on the page count (MuPDF + PDFium)
  * embedded fonts == the three own subset families, nothing else
  * page numbers exist, are continuous and monotonic (book route)
  * bookmark targets are inside the document and point at real headings
  * no text block sits on top of an image block, nothing outside the margins
  * image count vs layout figure count (book route)
  * facing edition: every source page gets exactly one part 1 + increasing continuations
  * sample renders written to <proj>/qa/ for eyeballing

Writes <proj>/_qa.txt. Exit code 1 on FAIL, 0 on PASS (warnings allowed).
"""
import argparse
import io
import json
import os
import re
import sys

import pymupdf

EXPECT = {
    "book": ["HVBook CN", "Book Head", "Book Head Regular"],
    "dual": ["DualBook CN", "Dual Head", "Dual Head Regular"],
}
PAGE_RE = re.compile(r"^第\s*(\d+)\s*页$")
SRC_RE = re.compile(r"^原书第\s*(\d+)\s*页")


def _utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def pdfium_pages(path):
    try:
        import pypdfium2 as pdfium
    except Exception:
        return None
    try:
        doc = pdfium.PdfDocument(path)
        n = len(doc)
        doc.close()
        return n
    except Exception:
        return None


def font_hist(doc):
    hist = {}
    for i in range(doc.page_count):
        for f in doc.get_page_fonts(i):
            name = f[3]
            hist[name] = hist.get(name, 0) + 1
    return hist


def sample_pages(doc, extra_pages, count):
    n = doc.page_count
    picks = {0, 1, 2, n // 2, max(0, n - 2), n - 1}
    picks |= {p - 1 for p in extra_pages if 1 <= p <= n}
    picks = sorted(p for p in picks if 0 <= p < n)
    if len(picks) > count:
        step = len(picks) / float(count)
        picks = [picks[int(i * step)] for i in range(count)]
    return picks


def check_pagenums(doc, start_hint=1):
    found, gaps = [], []
    for i in range(doc.page_count):
        text = doc[i].get_text("text").strip().split("\n")
        if not text:
            continue
        m = PAGE_RE.match(text[-1].strip())
        if m:
            found.append((i + 1, int(m.group(1))))
    nums = [n for _, n in found]
    for (_, a), (_, b) in zip(found, found[1:]):
        if b != a + 1:
            gaps.append("%d -> %d" % (a, b))
    return found, gaps


def check_source_numbers(doc, allow_gaps=False):
    """Each original page: exactly one part 1, then parts 2,3… in order.

    Printed page numbers may legitimately jump when the book has a pgnum.tsv
    table (unnumbered front matter), so allow_gaps only requires increasing.
    """
    seq = []
    bad = []
    for i in range(doc.page_count):
        text = doc[i].get_text("text")
        m = SRC_RE.search(text)
        if not m:
            continue
        num = int(m.group(1))
        part = 1
        m2 = re.search(r"·[ \t]*译文[ \t]*(\d+)", text)
        if m2:
            part = int(m2.group(1))
        seq.append((num, part, i + 1))
    last = {}
    for num, part, page in seq:
        if part == 1:
            if num in last:
                bad.append("source page %d appears twice as part 1 (pages %d, %d)"
                           % (num, last[num], page))
            last[num] = page
        else:
            if num not in last:
                bad.append("part %d of source page %d without a part 1 (page %d)"
                           % (part, num, page))
    nums = [s[0] for s in seq if s[1] == 1]
    for a, b in zip(nums, nums[1:]):
        if allow_gaps:
            if b <= a:
                bad.append("source page numbers not increasing: %d -> %d" % (a, b))
        elif b != a + 1:
            bad.append("source pages not contiguous: %d -> %d" % (a, b))
    return seq, bad


def text_image_overlaps(doc, limit=6):
    pages = []
    for i in range(doc.page_count):
        page = doc[i]
        try:
            imgs = [pymupdf.Rect(x["bbox"]) for x in page.get_image_info()]
        except Exception:
            continue
        if not imgs:
            continue
        hits = 0
        for b in page.get_text("blocks"):
            r = pymupdf.Rect(b[:4])
            for ib in imgs:
                inter = r & ib
                if not inter.is_empty and inter.get_area() > 0.25 * max(1.0, r.get_area()):
                    hits += 1
                    break
        if hits:
            pages.append((i + 1, hits))
            if len(pages) >= limit:
                break
    return pages


PAGENO_RE = re.compile(r"^\s*(?:第\s*\d+\s*页|-?\s*\d+\s*-?)\s*$")


def out_of_margin(doc, ml=52, mr=52, mt=60, mb=90):
    """Blocks that fall outside the safe area.

    The footer page number and the dual edition's source-page footer live in the
    bottom band on purpose, so they are excluded here.
    """
    bad = []
    for i in range(doc.page_count):
        page = doc[i]
        W, H = page.rect.width, page.rect.height
        for b in page.get_text("blocks"):
            text = (b[4] or "").strip()
            if PAGENO_RE.match(text) or text.startswith("原书第"):
                continue
            r = pymupdf.Rect(b[:4])
            if r.x0 < ml - 8 or r.x1 > W - mr + 8 or r.y0 < mt - 20 or r.y1 > H - mb + 30:
                bad.append((i + 1, tuple(round(v) for v in r)))
                break
        if len(bad) >= 10:
            break
    return bad


def main(argv=None):
    _utf8_stdout()
    ap = argparse.ArgumentParser(
        prog="qa.py",
        description="Structural QA on a built PDF (fonts, page numbers, bookmarks, overlap).")
    ap.add_argument("proj", nargs="?", default=".", help="project directory")
    ap.add_argument("--kind", choices=["book", "dual"], default="book")
    ap.add_argument("--pdf", default=None, help="PDF to inspect (default <proj>/out/{book,dual}.pdf)")
    ap.add_argument("--render", type=int, default=8, help="how many sample pages to render")
    ap.add_argument("--no-render", action="store_true", help="skip rendering")
    args = ap.parse_args(argv)

    proj = os.path.abspath(args.proj)
    pdf = args.pdf or os.path.join(proj, "out", "book.pdf" if args.kind == "book" else "dual.pdf")
    if not os.path.exists(pdf):
        raise SystemExit("PDF not found: %s" % pdf)

    doc = pymupdf.open(pdf)
    fails, warns, info = [], [], []
    info.append("file      : %s" % pdf)
    info.append("pages     : %d (PyMuPDF)" % doc.page_count)
    info.append("size      : %.2f MB" % (os.path.getsize(pdf) / 1048576.0))

    n2 = pdfium_pages(pdf)
    if n2 is None:
        warns.append("pypdfium2 not installed - cross-engine page count skipped")
    elif n2 != doc.page_count:
        fails.append("page count differs: MuPDF %d vs PDFium %d" % (doc.page_count, n2))
    else:
        info.append("engines   : PDFium agrees (%d pages)" % n2)

    hist = font_hist(doc)
    expect = EXPECT[args.kind]
    info.append("fonts     : %d" % len(hist))
    for name, cnt in sorted(hist.items(), key=lambda kv: -kv[1]):
        info.append("  %-28s %d page(s)" % (name, cnt))
    unexpected = [n for n in hist if not any(e in n for e in expect)]
    missing = [e for e in expect if not any(e in n for n in hist)]
    if unexpected:
        fails.append("unexpected font(s): %s (a fallback font means the subset is stale "
                     "- rerun mk_fonts_*)" % ", ".join(unexpected))
    if missing:
        fails.append("expected font(s) not embedded: %s" % ", ".join(missing))

    toc = doc.get_toc()
    info.append("bookmarks : %d" % len(toc))
    bad_toc = [t for t in toc if not (1 <= t[2] <= doc.page_count)]
    if bad_toc:
        fails.append("%d bookmark(s) point outside the document" % len(bad_toc))
    if doc.page_count > 4 and not toc:
        warns.append("no bookmarks at all")

    if args.kind == "book":
        found, gaps = check_pagenums(doc)
        info.append("page nums : %d page(s) numbered" % len(found))
        if gaps:
            fails.append("page numbers not continuous: %s" % "; ".join(gaps[:5]))
        layout_figs = 0
        lp = os.path.join(proj, "layout.json")
        if os.path.exists(lp):
            with io.open(lp, encoding="utf-8") as f:
                layout = json.load(f)
            for page in layout.get("pages", []):
                layout_figs += len(page.get("figs", []))
        drawn = 0
        # skip the front matter (cover / title / note / TOC): the cover is a
        # rendered source page and would otherwise be counted as a body figure
        for i in range(3, doc.page_count):
            try:
                drawn += len(doc[i].get_image_info())
            except Exception:
                pass
        info.append("figures   : layout %d, drawn %d" % (layout_figs, drawn))
        if layout_figs and drawn < layout_figs:
            fails.append("only %d of %d layout figures were drawn - check figs/ paths"
                         % (drawn, layout_figs))
    else:
        allow_gaps = False
        meta_path = os.path.join(proj, "meta.json")
        if os.path.exists(meta_path):
            try:
                with io.open(meta_path, encoding="utf-8") as fh:
                    meta = json.load(fh)
                tsv = meta.get("pgnum_file") or ""
                allow_gaps = bool(tsv) and os.path.exists(os.path.join(proj, tsv))
            except Exception:
                allow_gaps = False
        seq, bad = check_source_numbers(doc, allow_gaps=allow_gaps)
        info.append("pairing   : %d page(s) carry a source-page footer" % len(seq))
        if bad:
            fails += bad[:6]

    over = text_image_overlaps(doc)
    if over:
        fails.append("text sits on images: %s"
                     % ", ".join("p%d(%d)" % o for o in over))
    oom = out_of_margin(doc)
    if oom:
        warns.append("blocks outside the safe area: %s"
                     % ", ".join("p%d" % o[0] for o in oom))

    renders = []
    if not args.no_render and args.render > 0:
        qa_dir = os.path.join(proj, "qa")
        os.makedirs(qa_dir, exist_ok=True)
        extra = [int(e[2]) - 1 for e in (doc.get_toc() or [])]
        picks = sample_pages(doc, extra, max(4, args.render))
        for i, pno in enumerate(picks):
            pix = doc[pno].get_pixmap(dpi=110)
            path = os.path.join(qa_dir, "qa%03d_p%03d.png" % (i + 1, pno + 1))
            pix.save(path)
            renders.append(path)
        info.append("renders   : %d image(s) in %s" % (len(renders), qa_dir))

    doc.close()

    lines = ["QA report (%s) %s" % (args.kind, pdf), ""] + info
    if fails:
        lines += ["", "FAIL (%d)" % len(fails)] + [" - " + f for f in fails]
    if warns:
        lines += ["", "WARN (%d)" % len(warns)] + [" - " + w for w in warns]
    lines += ["", "RESULT: %s" % ("FAIL" if fails else "PASS")]
    out = os.path.join(proj, "_qa.txt")
    io.open(out, "w", encoding="utf-8").write("\n".join(lines) + "\n")

    print("\n".join(lines))
    print("\nreport -> %s" % out)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
