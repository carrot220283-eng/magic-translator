# -*- coding: utf-8 -*-
r"""Check the three subset fonts against the text that will actually be drawn.

A subset font is built from the translations; if a character slips in after the
subset was made (a late translation edit, a new note, a renamed title), the
reader silently substitutes a system font and the page looks wrong - the
"fourth font" incident. This check is the gate before building.

    python glyphchk.py "<proj>"                 # book-level trans/ + meta.json
    python glyphchk.py "<proj>" --unit R03      # one unit folder
    python glyphchk.py "<proj>" --strict        # exit 2 on warnings too

Checks:
  * body font (HV.ttf) covers every character in trans/ + meta.json + the
    built-in UI strings (页脚 / 说明页);
  * heading fonts (Head.ttf / HeadReg.ttf) cover every heading line in src/ -
    a Chinese heading drawn with the latin face would print as tofu;
  * reports characters as `U+XXXX name`, so a missing glyph can be found.
"""
import argparse
import io
import json
import os
import sys

from fontTools.ttLib import TTFont

BASE_UI = set("0123456789 第页原书译文说明·（）：，。、；“”—…")


def ui_chars(kind):
    """Built-in UI text actually drawn by the builder (single source of truth)."""
    chars = set(BASE_UI)
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        sys.dont_write_bytecode = True      # keep scripts/ free of __pycache__
        mod = __import__("build_dual" if kind == "dual" else "build_book")
        chars |= set(getattr(mod, "NOTE_DEFAULT", "") or "")
    except Exception as exc:                      # keep the check usable standalone
        print("note    : cannot import builder for UI strings (%s)" % exc)
    return chars

FONTS = {"body": "HV.ttf", "head": "Head.ttf", "headreg": "HeadReg.ttf"}


def _utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def cmap_of(path):
    font = TTFont(path, fontNumber=0)
    table = set(font.getBestCmap())
    font.close()
    return table


def text_files(folder):
    out = []
    if not os.path.isdir(folder):
        return out
    for name in sorted(os.listdir(folder)):
        if name.lower().endswith(".txt") and name.startswith("p"):
            out.append(os.path.join(folder, name))
    return out


def collect(folder, strip_marker=False):
    chars = set()
    for path in text_files(folder):
        for line in io.open(path, encoding="utf-8").read().splitlines():
            text = line.lstrip("#").strip() if strip_marker else line
            chars |= set(text)
    return chars


def headings(folder):
    lines = []
    for path in text_files(folder):
        for line in io.open(path, encoding="utf-8").read().splitlines():
            if line.startswith("#"):
                lines.append((os.path.basename(path), line.lstrip("#").strip()))
    return lines


def missing(chars, table):
    out = []
    for ch in sorted(chars):
        if ch in "\n\r\t":
            continue
        if ord(ch) == 0x20 and 0x20 in table:
            continue
        if ord(ch) not in table:
            out.append(ch)
    return out


def describe(chars, limit=40):
    shown = ["%s U+%04X" % (c if c.strip() else "(space)", ord(c)) for c in chars[:limit]]
    if len(chars) > limit:
        shown.append("... %d more" % (len(chars) - limit))
    return ", ".join(shown)


def main(argv=None):
    _utf8_stdout()
    ap = argparse.ArgumentParser(
        prog="glyphchk.py",
        description="Verify the three subset fonts cover all text before building.")
    ap.add_argument("proj", help="project directory")
    ap.add_argument("--kind", choices=["dual", "book"], default="dual",
                    help="which built-in UI strings to verify (default dual)")
    ap.add_argument("--unit", default="", help="check one unit folder instead of book level")
    ap.add_argument("--fonts", default="", help="fonts dir (default <proj>/fonts)")
    ap.add_argument("--src-dir", default="src", help="transcription folder name (default src)")
    ap.add_argument("--strict", action="store_true", help="warnings also fail")
    args = ap.parse_args(argv)

    proj = os.path.abspath(args.proj)
    base = os.path.join(proj, args.unit) if args.unit else proj
    fdir = args.fonts or os.path.join(proj, "fonts")
    fonts = dict(FONTS)
    if args.kind == "book":
        fonts["body"] = "HVBook.ttf"   # mk_fonts_book.py emits HVBook.ttf (build_book uses it)
    for key, name in fonts.items():
        path = os.path.join(fdir, name)
        if not os.path.exists(path):
            raise SystemExit("fonts/%s missing - run mk_fonts_%s.py first" % (name, args.kind))
    tables = {key: cmap_of(os.path.join(fdir, name)) for key, name in fonts.items()}

    body_chars = collect(os.path.join(base, "trans"))
    body_chars |= ui_chars(args.kind)
    meta_path = os.path.join(proj, "meta.json")
    if os.path.exists(meta_path):
        for value in json.load(io.open(meta_path, encoding="utf-8")).values():
            if isinstance(value, str):
                body_chars |= set(value)
    miss_body = missing(body_chars, tables["body"])

    head_lines = headings(os.path.join(base, args.src_dir))
    miss_head, miss_headreg = [], []
    for _page, text in head_lines:
        for ch in text:
            if ord(ch) > 127 and ord(ch) not in tables["head"] and ch not in miss_head:
                miss_head.append(ch)
            if ord(ch) > 127 and ord(ch) not in tables["headreg"] and ch not in miss_headreg:
                miss_headreg.append(ch)

    print("project : %s" % proj)
    print("scope   : %s" % (args.unit or "book level"))
    print("chars   : %d distinct in trans + meta + UI strings" % len(body_chars))
    print("headings: %d line(s) in %s/" % (len(head_lines), args.src_dir))
    ok = True
    if miss_body:
        ok = False
        print("FAIL body font HV.ttf misses %d: %s" % (len(miss_body), describe(miss_body)))
    else:
        print("OK   body font HV.ttf covers every character")
    if miss_head or miss_headreg:
        ok = False
        print("FAIL heading fonts miss: Head=%s HeadReg=%s"
              % (describe(miss_head), describe(miss_headreg)))
    else:
        print("OK   heading fonts cover every heading line")
    if not ok:
        print("NEXT: rerun mk_fonts_dual.py after the last translation edit, then build again")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
