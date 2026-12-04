# -*- coding: utf-8 -*-
"""Generate two synthetic test books (no copyright issues):
  books/test_scan.pdf    route C: image-only pages (no text layer)
  books/test_vector.pdf  route A: real vector text + one embedded figure
Both are 6-page mini magic-instruction books with headings, field labels,
figure captions, cross-page sentence cuts, TOC and full-page illustration.
"""
import os
import textwrap

import pymupdf
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.abspath(__file__))
BOOKS = os.path.join(ROOT, "books")
os.makedirs(BOOKS, exist_ok=True)
TIMES = "C:/Windows/Fonts/times.ttf"
TIMESBD = "C:/Windows/Fonts/timesbd.ttf"

W, H = 1275, 1650          # letter @150dpi
MARGIN = 130

P1 = ("The dribble force is one of the most useful controls in all of card magic. "
      "Hold the deck in the left hand and let the cards dribble slowly into the right hand. "
      "The movement must look casual, as if you were merely shuffling the cards.")
P2 = ("When the spectator calls stop, the left thumb immediately holds a break above the")
P3 = ("selected card. The break is held for only a moment, then the hands separate and "
      "the deck is squared. From this point the selected card is under complete control.")
P4 = ("The same control can be combined with a faro shuffle. After the faro is completed "
      "the selected card remains under control, ready for the pass. Practice the timing "
      "until the whole sequence looks like one continuous shuffle.")
EFF = ("The spectator names any card. The magician instantly produces that very card "
       "from his pocket, without any visible movement.")
MET = ("A palm is used. The card is stolen during the dribble and loaded into the pocket "
       "while the audience watches the other hand.")
CAP = "Figure 1: The position of the hands just before the dribble begins."
EXTRA1 = ("Grip the deck firmly but without tension. The fingers should rest lightly along "
          "the outer edge, and the thumb should lie across the top card. Many beginners "
          "squeeze the deck too hard, which makes the dribble stiff and unnatural. Relax "
          "the hand completely before you begin, and let gravity do most of the work. "
          "The wrist stays soft, the elbow stays close to the body.")
EXTRA2 = ("A common mistake is to rush the dribble. The cards must fall one at a time, in a "
          "steady rhythm, so that the spectator can genuinely choose any moment. If the "
          "cards fall in clumps, the force loses its fairness and the audience will "
          "suspect a trick. Slow the action down until each card is clearly separate, "
          "then keep that rhythm for every performance.")
STEPS = [
    "1. Hold the deck in the left hand in dealing position.",
    "2. Let the cards dribble into the right hand, asking the spectator to say stop.",
    "3. When he calls stop, hold a break and square the deck.",
]


# ---------------- route C: image-only ----------------
def draw_page(items, path):
    """items: (text, pt_size, bold, align, gap_after_px)"""
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    y = MARGIN
    for text, size, bold, align, gap in items:
        f = ImageFont.truetype(TIMESBD if bold else TIMES, size)
        if align == "center":
            for line in text.split("\n"):
                w = d.textlength(line, font=f)
                d.text(((W - w) / 2, y), line, fill="black", font=f)
                y += size + 10
        else:
            for para in text.split("\n"):
                for line in textwrap.wrap(para, width=88):
                    d.text((MARGIN, y), line, fill="black", font=f)
                    y += size + 8
        y += gap
    img.save(path, quality=92)


def illustration(path):
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    # schematic card fan, no text
    for i in range(6):
        x = 300 + i * 90
        d.rounded_rectangle([x, 500 + i * 20, x + 260, 900 + i * 20],
                            radius=18, outline="black", width=4)
    d.ellipse([420, 1050, 860, 1250], outline="black", width=5)
    d.line([430, 1150, 850, 1150], fill="black", width=4)
    d.line([640, 1060, 640, 1240], fill="black", width=4)
    img.save(path, quality=92)


def make_scan():
    tmp = os.path.join(BOOKS, "_scan_pages")
    os.makedirs(tmp, exist_ok=True)
    pages = [
        [("THE ART OF\nCARD CONTROL", 64, True, "center", 60),
         ("by J. Testwell", 30, False, "center", 0)],
        [("CONTENTS", 40, True, "center", 50),
         ("CHAPTER ONE   The Dribble Force ......... 3\n"
          "CHAPTER TWO   The Faro Shuffle ......... 9", 26, False, "left", 0)],
        [("CHAPTER ONE", 48, True, "center", 50),
         ("The Dribble Force", 40, True, "center", 0)],
        [(P1, 26, False, "left", 26),
         ("EFFECT:", 26, True, "left", 6), (EFF, 26, False, "left", 26),
         ("METHOD:", 26, True, "left", 6), (MET, 26, False, "left", 26),
         (CAP, 24, False, "left", 26), (P2, 26, False, "left", 0)],
        [(P3, 26, False, "left", 26)] + [(s, 26, False, "left", 10) for s in STEPS] +
        [(P4, 26, False, "left", 0)],
    ]
    files = []
    for i, items in enumerate(pages):
        p = os.path.join(tmp, "p%d.jpg" % (i + 1))
        draw_page(items, p)
        files.append(p)
    p = os.path.join(tmp, "p6.jpg")
    illustration(p)
    files.append(p)

    doc = pymupdf.open()
    for p in files:
        page = doc.new_page(width=612, height=792)
        page.insert_image(page.rect, filename=p)
    out = os.path.join(BOOKS, "test_scan.pdf")
    doc.save(out, deflate=True)
    doc.close()
    print("wrote", out)


# ---------------- route A: vector ----------------
def make_vector():
    doc = pymupdf.open()

    def tb(page, rect, text, size, align=0, bold=False):
        rc = page.insert_textbox(pymupdf.Rect(*rect), text, fontsize=size,
                                 fontname="tibo" if bold else "tiro", align=align)
        if rc < 0:
            raise RuntimeError("textbox overflow: %r" % text[:40])

    # p1 cover
    pg = doc.new_page(width=612, height=792)
    tb(pg, (72, 280, 540, 330), "THE ART OF CARD CONTROL", 26, align=1)
    tb(pg, (72, 350, 540, 380), "J. Testwell", 13, align=1)
    # p2 chapter
    pg = doc.new_page(width=612, height=792)
    tb(pg, (72, 200, 540, 240), "CHAPTER ONE", 22, align=1)
    tb(pg, (72, 250, 540, 290), "The Dribble Force", 20, align=1)
    # p3 section + body + running header/footer
    pg = doc.new_page(width=612, height=792)
    tb(pg, (72, 28, 540, 42), "THE ART OF CARD CONTROL", 8, align=1)
    tb(pg, (72, 80, 540, 105), "THE BASIC GRIP", 15, align=1)
    tb(pg, (72, 120, 540, 300), P1, 10.5)
    tb(pg, (72, 320, 540, 500), EFF, 10.5)
    tb(pg, (72, 520, 540, 730), EXTRA1, 10.5)
    tb(pg, (280, 755, 330, 770), "3", 8, align=1)
    # p4 body + figure + caption
    pg = doc.new_page(width=612, height=792)
    tb(pg, (72, 60, 540, 200), MET, 10.5)
    fig = os.path.join(BOOKS, "_fig.jpg")
    im = Image.new("RGB", (300, 200), "white")
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([20, 30, 140, 170], radius=10, outline="black", width=3)
    d.rounded_rectangle([150, 50, 280, 180], radius=10, outline="black", width=3)
    d.line([40, 100, 120, 100], fill="black", width=3)
    im.save(fig, quality=90)
    pg.insert_image(pymupdf.Rect(150, 260, 450, 460), filename=fig)
    tb(pg, (72, 480, 540, 510), CAP, 9.5)
    tb(pg, (72, 540, 540, 720), P4, 10.5)
    # p5 labels + mid-sentence cut
    pg = doc.new_page(width=612, height=792)
    tb(pg, (72, 60, 540, 80), "EFFECT:", 10.5, bold=True)
    tb(pg, (72, 85, 540, 200), EFF, 10.5)
    tb(pg, (72, 220, 540, 240), "METHOD:", 10.5, bold=True)
    tb(pg, (72, 245, 540, 360), MET, 10.5)
    tb(pg, (72, 400, 540, 700),
       "There is one final subtlety. When the spectator calls stop, the left thumb "
       "immediately holds a break above the", 10.5)
    # p6 continuation + steps
    pg = doc.new_page(width=612, height=792)
    tb(pg, (72, 60, 540, 200), P3, 10.5)
    y = 220
    for s in STEPS:
        tb(pg, (72, y, 540, y + 30), s, 10.5)
        y += 34
    tb(pg, (72, y + 20, 540, y + 160),
       "Master this sequence and the dribble force will serve you for a lifetime of "
       "card work. The next chapter takes the same idea into the faro shuffle.", 10.5)
    tb(pg, (72, y + 180, 540, y + 380), EXTRA2, 10.5)
    tb(pg, (280, 755, 330, 770), "6", 8, align=1)

    out = os.path.join(BOOKS, "test_vector.pdf")
    doc.save(out, deflate=True)
    doc.close()
    print("wrote", out)


if __name__ == "__main__":
    make_scan()
    make_vector()
