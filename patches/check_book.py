# -*- coding: utf-8 -*-
r"""Per-page check of route-A translations (trans/pNNNN.txt vs layout.json).

    python check_book.py "<proj>"            # check every page of the project
    python check_book.py "<proj>" --pages 12-40
    python check_book.py "<proj>" --strict   # treat warnings as failures too

Catches, per page: missing / duplicated / extra `[id]` keys, order drift, empty
text, keys that leaked into the body, ASCII double quotes, unbalanced “ ”,
markdown debris (`**`, `|`, bullets), untranslated paragraphs, bad characters.
Exit code 1 when any FAIL is found, so a translator can run it every 5-10 pages.

Report -> `<proj>/_check_book.txt` (UTF-8).
"""
import argparse
import glob
import io
import json
import os
import re
import sys

LINE_RE = re.compile(r"^\[([A-Za-z0-9_]+)\]\s+(\S.*)$")
BAD_CHARS = set("|`*_<>\\{}^~")
SKIP_KINDS = {"figlabel_img"}   # kinds that never appear in trans/


def _utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def cjk_lat(text):
    cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    lat = sum(1 for c in text if "a" <= c.lower() <= "z")
    return cjk, lat


def load_layout(proj):
    path = os.path.join(proj, "layout.json")
    if not os.path.exists(path):
        raise SystemExit("layout.json not found in %s" % proj)
    with io.open(path, encoding="utf-8") as f:
        return json.load(f)


def page_ids(page, skip_kinds):
    out = []
    for p in page.get("paras", []):
        if p.get("kind") in skip_kinds or p.get("skip"):
            continue
        out.append(p["id"])
    return out


def pages_of(layout):
    pages = layout.get("pages", layout if isinstance(layout, list) else [])
    if isinstance(pages, dict):
        pages = list(pages.values())
    return pages


def parse_range(spec, valid):
    if not spec:
        return sorted(valid)
    keep = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            lo, hi = int(a), int(b)
            keep |= {p for p in valid if lo <= p <= hi}
        else:
            keep.add(int(part))
    return sorted(keep)


def trans_path(proj, num):
    """trans/p0001.txt is the documented name, but p1.txt / p001.txt are accepted."""
    tdir = os.path.join(proj, "trans")
    for pat in ("p%04d.txt" % num, "p%03d.txt" % num, "p%d.txt" % num):
        cand = os.path.join(tdir, pat)
        if os.path.exists(cand):
            return cand
    return None


def check_page(proj, page, ids, strict):
    num = page["page"]
    fails, warns = [], []
    kinds = {p["id"]: p.get("kind", "body") for p in page.get("paras", [])}
    path = trans_path(proj, num)
    if not path:
        return ["missing trans/p%04d.txt" % num], []
    with io.open(path, encoding="utf-8") as f:
        raw = f.read()
    if raw.startswith("\ufeff"):
        warns.append("file starts with BOM")
        raw = raw.lstrip("\ufeff")
    lines = [ln.rstrip("\r") for ln in raw.split("\n")]
    lines = [ln for ln in lines if ln.strip()]

    seen, order, texts = [], [], {}
    for ln in lines:
        m = LINE_RE.match(ln)
        if not m:
            if ln.lstrip().startswith("["):
                fails.append("malformed line: %s" % ln[:60])
            else:
                fails.append("line without [id]: %s" % ln[:60])
            continue
        key, text = m.group(1), m.group(2).strip()
        if key in texts:
            fails.append("duplicate id %s" % key)
            continue
        texts[key] = text
        seen.append(key)
        order.append(key)
        if not text:
            fails.append("empty text for %s" % key)
        if "\"" in text:
            fails.append("ASCII double quote in %s" % key)
        if text.count("“") != text.count("”"):
            warns.append("unbalanced “ ” within %s (may span paragraphs)" % key)
        bad = sorted({c for c in text if c in BAD_CHARS})
        if bad:
            fails.append("bad chars %s in %s" % ("".join(bad), key))
        if "[" in text[1:] or "]" in text:
            warns.append("brackets inside text of %s" % key)
        c, l = cjk_lat(text)
        if kinds.get(key, "body") == "body" and c == 0 and l > 0:
            warns.append("untranslated body fragment %s (cjk=0 lat=%d)" % (key, l))
        if l > 40 and l > c * 1.5:
            warns.append("maybe untranslated %s (cjk=%d lat=%d)" % (key, c, l))
        if len(text) > 600:
            warns.append("very long line %s (%d chars)" % (key, len(text)))

    expected = [i for i in ids]
    missing = [i for i in expected if i not in texts]
    extra = [i for i in seen if i not in expected]
    if missing:
        fails.append("missing ids: %s" % " ".join(missing[:12]) + (" …" if len(missing) > 12 else ""))
    if extra:
        fails.append("extra ids: %s" % " ".join(extra[:12]))
    common = [i for i in seen if i in expected]
    exp_order = [i for i in expected if i in texts]
    if common != exp_order:
        for a, b in zip(common, exp_order):
            if a != b:
                fails.append("order drift: got %s, expected %s" % (a, b))
                break
    # Page-level curly-quote balance: a quotation may legitimately span several
    # extracted paragraphs (dialogue split mid-sentence), so per-paragraph
    # imbalance is only a warning. The page as a whole must still balance.
    page_open = sum(t.count("“") for t in texts.values())
    page_close = sum(t.count("”") for t in texts.values())
    if page_open != page_close:
        fails.append("page unbalanced “ ” (open=%d close=%d)" % (page_open, page_close))
    if strict and warns:
        fails += ["(warn) " + w for w in warns]
    return fails, warns


def main(argv=None):
    _utf8_stdout()
    ap = argparse.ArgumentParser(
        prog="check_book.py",
        description="Check route-A per-page translations against layout.json.")
    ap.add_argument("proj", nargs="?", default=".", help="project directory (has layout.json, trans/)")
    ap.add_argument("--pages", default="", help="page range filter, e.g. 1-40,60")
    ap.add_argument("--strict", action="store_true", help="warnings count as failures")
    ap.add_argument("--quiet", action="store_true", help="only print the summary")
    args = ap.parse_args(argv)

    proj = os.path.abspath(args.proj)
    layout = load_layout(proj)
    pages = pages_of(layout)
    if not pages:
        raise SystemExit("layout.json has no pages")
    by_num = {p["page"]: p for p in pages}
    sel = parse_range(args.pages, set(by_num))
    files = sorted(glob.glob(os.path.join(proj, "trans", "p*.txt")))
    print("project : %s" % proj)
    print("pages   : %d in layout, %d trans files, checking %d page(s)"
          % (len(pages), len(files), len(sel)))

    total_fail = total_warn = 0
    report = ["project: %s" % proj, "pages in layout: %d" % len(pages)]
    for num in sel:
        page = by_num[num]
        fails, warns = check_page(proj, page, page_ids(page, SKIP_KINDS), args.strict)
        total_fail += len(fails)
        total_warn += len(warns)
        tag = "OK  " if not fails else "FAIL"
        if fails or not args.quiet:
            print("p%04d %s %s" % (num, tag, "" if not fails else fails[0]))
        for f in fails:
            report.append("p%04d FAIL %s" % (num, f))
        for w in warns:
            report.append("p%04d warn %s" % (num, w))

    out = os.path.join(proj, "_check_book.txt")
    io.open(out, "w", encoding="utf-8").write("\n".join(report) + "\n")
    print("\n%d page(s) checked: %d failure(s), %d warning(s)" % (len(sel), total_fail, total_warn))
    print("report -> %s" % out)
    if total_fail:
        print("FIX these before mk_fonts_book.py / build_book.py")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
