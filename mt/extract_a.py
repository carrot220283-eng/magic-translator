# -*- coding: utf-8 -*-
"""Route-A heuristic extractor (vector PDF -> layout.json / src / chunks / figs).

Implements references/pipeline.md §1.2 with relative font-size classification,
header/footer dropping, cross-page paragraph continuation, and figure
orientation resolved by comparing the placement render against the 8 dihedral
transforms of the embedded image. This is the practical stand-in for the
skill's per-book hand-written extract.py; thresholds live in runtime config
(extract_* keys) so a difficult book can be tuned without code changes.

Outputs (all under proj):
  layout.json   {meta, pages:[{page, paras:[{id,bbox,kind,en}], figs:[...]}]}
  src/pNNNN.json {page, paras:{id: en}}
  chunks/cNNN.txt  10 pages per chunk, "===== PAGE N =====" + "[id] en"
  figs/pNNN_fMM.jpg
  book.json     minimal overrides (title/cover)
"""
import io
import json
import os
import re
import sys

import numpy as np
import pymupdf

FIG_RE = re.compile(r"^(figure|fig\.?|photo|plate|illustration)\s*[\.]?\s*\d+", re.I)
LABEL_RE = re.compile(r"^(effect|method|working|comment|comments|notes|note|presentation|"
                      r"history|credits|source|caution|warning|tip)\s*[:.]?\s*$", re.I)
PART_RE = re.compile(r"^part\s+([ivxlc0-9]+|one|two|three|four|five|six|seven|eight|nine|ten)\b", re.I)
SENT_END = re.compile(r"[.!?;:…”\"')\]]\s*$")


def _weighted_median(pairs):
    pairs = sorted(pairs)
    total = sum(w for _, w in pairs)
    acc = 0
    for v, w in pairs:
        acc += w
        if acc >= total / 2:
            return v
    return pairs[-1][0] if pairs else 11.0


def _block_text(block):
    lines = []
    for ln in block.get("lines", []):
        s = "".join(sp.get("text", "") for sp in ln.get("spans", []))
        lines.append(s)
    out = ""
    for i, s in enumerate(lines):
        s = s.rstrip()
        if not s:
            continue
        if out and out.endswith("-"):
            out += s.lstrip()
        elif out:
            out += " " + s.lstrip()
        else:
            out = s.lstrip()
    return out.strip()


def _block_size(block):
    pairs = []
    for ln in block.get("lines", []):
        for sp in ln.get("spans", []):
            t = sp.get("text", "")
            if t.strip():
                pairs.append((float(sp.get("size", 11)), len(t)))
    return _weighted_median(pairs) if pairs else 0.0


def _gray(arr):
    a = np.asarray(arr, dtype=np.float32)
    if a.ndim == 3:
        a = a[:, :, :3].mean(axis=2)
    return a


def _resize(a, n=48):
    h, w = a.shape
    ys = np.linspace(0, h - 1, n).astype(int)
    xs = np.linspace(0, w - 1, n).astype(int)
    return a[ys][:, xs]


def _orient_and_save(doc, page, xref, rect, out_path):
    """Pick the dihedral transform matching the placement render; save JPEG."""
    try:
        pix = pymupdf.Pixmap(doc, xref)
        if pix.n > 3:
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        g = _gray(img)
        clip_pix = page.get_pixmap(clip=rect, matrix=pymupdf.Matrix(1, 1), colorspace=pymupdf.csGRAY)
        ref = np.frombuffer(clip_pix.samples, dtype=np.uint8).reshape(clip_pix.height, clip_pix.width)
        ref_s = _resize(_gray(ref))
        best, best_err = None, None
        for k in range(4):
            for flip in (False, True):
                cand = np.rot90(g, k)
                if flip:
                    cand = cand[:, ::-1]
                err = float(np.mean((_resize(cand) - ref_s) ** 2))
                if best_err is None or err < best_err:
                    best_err, best = err, cand
        if best is None:
            return False
        from PIL import Image
        arr = np.ascontiguousarray(best.astype(np.uint8))
        Image.fromarray(arr, mode="L").save(out_path, quality=88)
        return True
    except Exception as e:
        sys.stderr.write("[extract_a] figure save failed (xref=%s): %s\n" % (xref, e))
        return False


def extract(pdf, proj, opts=None, rt=None):
    opts = opts or {}
    rt = rt or {}
    os.makedirs(proj, exist_ok=True)
    for sub in ("src", "chunks", "figs", "trans"):
        os.makedirs(os.path.join(proj, sub), exist_ok=True)
    doc = pymupdf.open(pdf)
    n = doc.page_count
    lim = opts.get("limit")
    if lim:
        n = min(n, int(lim))  # sample-first: only the first N pages (mirrors dual --limit)
    f_head = float(rt.get("extract_head", 1.22))
    f_chap = float(rt.get("extract_chap", 1.75))
    f_small = float(rt.get("extract_small", 0.92))
    margin_frac = float(rt.get("extract_margin", 0.12))

    # pass 1: body size median
    pairs = []
    page_blocks = []
    for i in range(n):
        page = doc[i]
        d = page.get_text("dict")
        blocks = [b for b in d.get("blocks", []) if b.get("type") == 0]
        page_blocks.append(blocks)
        for b in blocks:
            for ln in b.get("lines", []):
                for sp in ln.get("spans", []):
                    t = sp.get("text", "")
                    if t.strip() and float(sp.get("size", 0)) >= 5:
                        pairs.append((float(sp["size"]), len(t)))
    med = _weighted_median(pairs) if pairs else 11.0

    pages_out = []
    prev_last = None  # (page_index_in_pages_out, para_dict) for cross-page merge
    for i in range(n):
        page = doc[i]
        ph = page.rect.height
        pw = page.rect.width
        paras, figs = [], []
        seq = 0
        for b in page_blocks[i]:
            text = _block_text(b)
            if not text:
                continue
            size = _block_size(b)
            x0, y0, x1, y1 = b["bbox"]
            rel = size / med if med else 1.0
            top = y0 < ph * margin_frac
            bottom = y1 > ph * (1 - margin_frac)
            # header / footer / page-number rules
            if rel <= f_small and (top or bottom):
                continue
            if re.fullmatch(r"[\divxlcIVXLC0-9\s.\-–—]+", text) and (top or bottom or len(text) <= 6):
                continue
            if (top or bottom) and (y1 - y0) < 0.9 * med and len(text) < 90:
                continue
            centered = abs((x0 + x1) / 2 - pw / 2) < pw * 0.08
            upper = text.isupper()
            if PART_RE.match(text) and rel >= f_head:
                kind = "part"
            elif rel >= f_chap:
                kind = "chapter"
            elif rel >= f_head and (centered or upper) and len(text) < 140:
                kind = "section"
            elif FIG_RE.match(text) and len(text) < 400:
                kind = "figlabel"
            elif LABEL_RE.match(text):
                kind = "label"
            else:
                kind = "body"
            # cross-page continuation: previous page ended mid-sentence, this starts lowercase
            if (kind == "body" and prev_last is not None and not paras
                    and text[:1].islower() and not SENT_END.search(prev_last[1]["en"])):
                prev_last[1]["en"] = prev_last[1]["en"].rstrip() + " " + text
                prev_last = None
                continue
            seq += 1
            para = {"id": "p%03d_%02d" % (i + 1, seq),
                    "bbox": [round(v, 1) for v in (x0, y0, x1, y1)],
                    "kind": kind, "en": text}
            paras.append(para)
            if kind == "body":
                prev_last = (len(pages_out), para)
            elif kind not in ("figlabel",):
                prev_last = None
        # figures
        fseq = 0
        try:
            images = page.get_images(full=True)
        except Exception:
            images = []
        for img in images:
            xref = img[0]
            try:
                rects = page.get_image_rects(xref)
            except Exception:
                rects = []
            for rect in rects:
                if rect.width < 40 or rect.height < 40:
                    continue
                if rect.width * rect.height > 0.92 * pw * ph and len(paras) > 3:
                    continue  # full-page background under text
                fseq += 1
                name = "p%03d_f%02d.jpg" % (i + 1, fseq)
                ok = _orient_and_save(doc, page, xref, rect, os.path.join(proj, "figs", name))
                if not ok:
                    fseq -= 1
                    continue
                figs.append({"file": "figs/" + name,
                             "bbox": [round(rect.x0, 1), round(rect.y0, 1),
                                      round(rect.x1, 1), round(rect.y1, 1)],
                             "kind": "photo" if img[2] * img[3] > 200000 else "art"})
        pages_out.append({"page": i + 1, "paras": paras, "figs": figs})
        # src/pNNNN.json
        with io.open(os.path.join(proj, "src", "p%04d.json" % (i + 1)), "w",
                     encoding="utf-8", newline="\n") as f:
            json.dump({"page": i + 1, "paras": {p["id"]: p["en"] for p in paras}},
                      f, ensure_ascii=False, indent=1)

    title_en = opts.get("title_en") or os.path.splitext(os.path.basename(pdf))[0].replace("_", " ")
    layout = {"meta": {"title_cn": opts.get("title_cn") or title_en,
                       "title_en": title_en,
                       "author": opts.get("author") or "",
                       "subtitle": "",
                       "src": os.path.basename(pdf),
                       "page_w": round(doc[0].rect.width, 1),
                       "page_h": round(doc[0].rect.height, 1)},
              "pages": pages_out}
    with io.open(os.path.join(proj, "layout.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(layout, f, ensure_ascii=False, indent=1)

    # chunks: 10 pages per file, translatable kinds only
    chunk, cno, count = [], 1, 0
    def flush():
        if chunk:
            with io.open(os.path.join(proj, "chunks", "c%03d.txt" % cno), "w",
                         encoding="utf-8", newline="\n") as f:
                f.write("\n".join(chunk) + "\n")
    for pg in pages_out:
        chunk.append("===== PAGE %d =====" % pg["page"])
        for p in pg["paras"]:
            if p["kind"] in ("body", "figlabel"):
                chunk.append("[%s] %s" % (p["id"], p["en"]))
        count += 1
        if count % 10 == 0:
            flush()
            chunk, cno = [], cno + 1
    flush()

    book = {"title_cn": layout["meta"]["title_cn"], "title_en": title_en,
            "src": os.path.basename(pdf)}
    if opts.get("author"):
        book["author"] = opts["author"]
    if opts.get("cover") is not None:
        book["cover"] = int(opts["cover"])
    with io.open(os.path.join(proj, "book.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(book, f, ensure_ascii=False, indent=1)

    n_para = sum(len(p["paras"]) for p in pages_out)
    n_fig = sum(len(p["figs"]) for p in pages_out)
    return {"pages": n, "paras": n_para, "figs": n_fig, "body_size": round(med, 2),
            "layout": os.path.join(proj, "layout.json")}
