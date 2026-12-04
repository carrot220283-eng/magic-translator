# -*- coding: utf-8 -*-
"""Smoke-test candidate models on the MaaS gateway."""
import base64, io, json, sys, time
import requests
from PIL import Image, ImageDraw, ImageFont

from mt import llm

_cfg = llm.load_config()
BASE = _cfg["providers"]["maas"]["base_url"]
KEY = llm.provider_key(_cfg, "maas")
H = {"Authorization": "Bearer " + KEY, "Content-Type": "application/json"}

# test image: white bg, black text
img = Image.new("RGB", (640, 200), "white")
d = ImageDraw.Draw(img)
try:
    f = ImageFont.truetype("C:/Windows/Fonts/times.ttf", 40)
except Exception:
    f = ImageFont.load_default()
d.text((30, 40), "THE KNOT  Figure 7", fill="black", font=f)
d.text((30, 110), "Hello magic 123", fill="black", font=f)
buf = io.BytesIO(); img.save(buf, format="PNG")
b64 = base64.b64encode(buf.getvalue()).decode()

def chat(model, messages, extra=None, timeout=90):
    body = {"model": model, "messages": messages, "max_tokens": 300}
    if extra: body.update(extra)
    t0 = time.time()
    try:
        r = requests.post(BASE + "/chat/completions", headers=H, json=body, timeout=timeout)
        dt = time.time() - t0
        if r.status_code != 200:
            return {"model": model, "ok": False, "http": r.status_code, "err": r.text[:300], "s": round(dt,1)}
        j = r.json()
        txt = j["choices"][0]["message"]["content"]
        u = j.get("usage", {})
        return {"model": model, "ok": True, "text": (txt or "")[:160], "usage": u, "s": round(dt,1)}
    except Exception as e:
        return {"model": model, "ok": False, "err": str(e)[:200]}

results = []
# 1 cheap text
results.append(chat("qwen-flash", [{"role":"user","content":"只回复两个字：收到"}]))
# 2 strong text
results.append(chat("qwen4-max", [{"role":"user","content":"只回复两个字：收到"}]))
# 3 vision
results.append(chat("qwen3-vl-plus", [{"role":"user","content":[
    {"type":"text","text":"Transcribe the text in this image exactly, line by line."},
    {"type":"image_url","image_url":{"url":"data:image/png;base64,"+b64}}]}]))
# 4 dedicated MT with glossary terms
results.append(chat("qwen-mt-plus", [{"role":"user","content":"The magician performed a dribble release, then a faro shuffle."}],
    extra={"translation_options":{"source_lang":"English","target_lang":"Chinese",
        "terms":[{"source":"dribble release","target":"dribble release"},{"source":"faro shuffle","target":"faro shuffle"}]}}))
# 5 ocr specialist
results.append(chat("qwen3.5-ocr", [{"role":"user","content":[
    {"type":"text","text":"Transcribe all visible text."},
    {"type":"image_url","image_url":{"url":"data:image/png;base64,"+b64}}]}]))
# 6 deepseek flash cheap alt
results.append(chat("deepseek-v4.1-flash", [{"role":"user","content":"只回复两个字：收到"}]))

for r in results:
    print(json.dumps(r, ensure_ascii=False))
