# -*- coding: utf-8 -*-
"""Smoke 2: MT whole-page line preservation + audit-stage vision capability."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from mt import llm, prompts, translate  # noqa: E402

cfg = llm.load_config()
usage = os.path.join(os.path.dirname(os.path.abspath(__file__)), "work", "_smoke2.jsonl")
g = {"keep_english": ["dribble", "faro", "palm", "break"],
     "translate_pairs": [{"source": "spectator", "target": "观众"},
                         {"source": "deck", "target": "一副牌"}],
     "notes": "card magic instruction"}

src = [
    "## CHAPTER ONE",
    "# The Dribble Force",
    "The dribble force is one of the most useful controls in card magic. Hold the deck in the left hand and let the cards dribble into the right hand.",
    "Ask the spectator to say stop at any moment. When he does, stop the dribble and hold a break above the stopped-at card.",
    "[NOTE] (Table of contents.)",
    "Figure 7: The position of the hands just before the faro shuffle is completed.",
    "Effect: The spectator names a card. The magician instantly produces it from the pocket.",
    "Method: A palm is used. The card is stolen during the dribble and loaded into the pocket.",
]
print("== MT page test ==")
trans, model = translate.translate_page(cfg, src, g, usage_path=usage, tag="smoke2")
fails, warns = translate.validate_page(src, trans)
print("model:", model)
for a, b in zip(src, trans):
    print("SRC:", a[:70])
    print("TR :", b[:70])
print("fails:", fails, "warns:", warns)

print("\n== audit vision test (qwen4-max image support?) ==")
from PIL import Image, ImageDraw, ImageFont  # noqa: E402
img = Image.new("RGB", (640, 200), "white")
d = ImageDraw.Draw(img)
f = ImageFont.truetype("C:/Windows/Fonts/times.ttf", 28)
d.text((20, 40), "Layout audit probe: left text, right scan.", fill="black", font=f)
d.text((20, 100), "No tofu boxes should appear here.", fill="black", font=f)
p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "work", "_probe.png")
os.makedirs(os.path.dirname(p), exist_ok=True)
img.save(p)
try:
    text, model = llm.chat(cfg, "audit",
                           llm.vision_messages(prompts.AUDIT_VISUAL_SYSTEM,
                                               "Audit this rendered page.", [p]),
                           usage_path=usage, tag="smoke2:visual")
    print("vision audit answered by:", model)
    print(text[:300])
except llm.LLMError as e:
    print("vision audit FAILED:", str(e)[:300])
