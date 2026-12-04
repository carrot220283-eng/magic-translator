# -*- coding: utf-8 -*-
"""Apply the defensive patches to the freshly fetched upstream mirror.

Run after fetch_upstream.ps1:
    python apply_patches.py

Patches (quality gates untouched; builders/robustness only):
  - glyphchk.py   : --kind book now checks HVBook.ttf (mk_fonts_book output),
                    upstream hard-coded HV.ttf so the book route always failed.
  - build_dual.py : normalize TOC hierarchy before set_toc (item 0 must be
                    level 1, no level jumps) to avoid ValueError on books
                    whose first heading is a section.
  - build_book.py : same TOC normalization for bookmarks.
  - check_book.py : quote-balance judged per page (not per paragraph) so a quote
                    split across OCR fragments is not falsely failed.
  - qa.py         : part-number footer regex uses [ \t]* not \s* so it cannot
                    cross the newline and swallow the body's numbered step
                    (e.g. "译文\n10. ..." misread as part 10 -> false FAIL).
"""
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "patches")
DST = os.path.join(ROOT, "upstream", "scripts")


def main():
    if not os.path.isdir(DST):
        print("upstream/scripts not found - run fetch_upstream.ps1 first")
        return 1
    n = 0
    for name in sorted(os.listdir(SRC)):
        if name.endswith(".py"):
            shutil.copy2(os.path.join(SRC, name), os.path.join(DST, name))
            print("patched:", name)
            n += 1
    print("done: %d file(s)" % n)
    return 0


if __name__ == "__main__":
    sys.exit(main())