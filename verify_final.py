import sys, os, io, json, re, glob
sys.path.insert(0, ".")
import pymupdf

def load(p):
    return json.load(io.open(p, encoding="utf-8"))

def check(proj, label):
    g = load(os.path.join(proj, "GLOSSARY.json"))
    keep = [t.lower() for t in g.get("keep_english", []) if len(t) >= 3]
    files = sorted(glob.glob(os.path.join(proj, "trans", "p*.txt")))
    alltext = ""
    for f in files:
        alltext += io.open(f, encoding="utf-8").read() + "\n"
    low = alltext.lower()
    preserved = [t for t in keep if t in low]
    print("== %s ==" % label)
    print("  keep-terms preserved: %d/%d -> %s" % (len(preserved), len(keep), preserved))
    # field labels / figure numbers must stay English
    for pat in ["EFFECT:", "METHOD:", "Figure 1", "Figure 2"]:
        print("  %-10s present: %s" % (pat, pat in alltext))
    # any leftover ASCII straight quotes (should be none)
    print("  ascii-quote count:", alltext.count('"'))
    return alltext

check("work/test_scan", "ROUTE C facing-page (test_scan)")
check("work/test_vector", "ROUTE A reflowed (test_vector)")

# render a content page from each FINAL delivered pdf
pairs = [
    ("deliver/纸牌控制的艺术 中文对照版（20261204-145700）.pdf", "work/verify_C.png", 3),
    ("deliver/纸牌控制的艺术 中文版（20261204-145548）.pdf", "work/verify_A.png", 3),
]
for pdf, out, idx in pairs:
    d = pymupdf.open(pdf)
    print("render %s : %d pages" % (os.path.basename(pdf), d.page_count))
    pg = d[idx]
    pix = pg.get_pixmap(dpi=110)
    pix.save(out)
    print("  ->", out, pix.width, "x", pix.height)
    d.close()