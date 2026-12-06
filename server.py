# -*- coding: utf-8 -*-
"""magic-translator Web UI server — zero third-party dependencies (stdlib only).

    python server.py [--port 8610]

Serves ui/ and a small JSON API that wraps run.py:
  books upload/classify, pipeline jobs (start/stop/progress/usage),
  per-page preview (original image + translation), final-PDF preview,
  model-routing editor (writes config.json), deliverable downloads.
Binds 127.0.0.1 only.
"""
import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
from mt import common, llm, schedule  # noqa: E402

BOOKS = os.path.join(ROOT, "books")
WORK = os.path.join(ROOT, "work")
DELIVER = os.path.join(ROOT, "deliver")
UI = os.path.join(ROOT, "ui")
JOBS_FILE = os.path.join(WORK, "_ui_jobs.json")
CLASSIFY_CACHE = os.path.join(WORK, "_classify_cache.json")

SAFE = re.compile(r"^[\w\u4e00-\u9fff .,()（）\-]+$")
JOBS = {}
JOBS_LOCK = threading.Lock()
_JID_SEQ = [0]


def _new_jid():
    _JID_SEQ[0] += 1
    return "j%d_%d" % (int(time.time() * 1000), _JID_SEQ[0])


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def safe_name(s):
    s = os.path.basename(str(s or "").replace("\\", "/"))
    if not s or not SAFE.match(s) or ".." in s:
        raise ValueError("bad name: %r" % s)
    return s


def sanitize_proj(s):
    return re.sub(r"[^\w\-]+", "_", str(s or "")).strip("_") or "book"


def _proj_has_data(name):
    d = os.path.join(WORK, name)
    return os.path.isdir(d) and any(
        os.path.exists(os.path.join(d, m))
        for m in ("llm_usage.jsonl", "meta.json", "layout.json", "src", "trans", "pages"))


def resolve_proj(name):
    """Map a display/book name to the real work dir. The pipeline sanitizes the
    book stem (spaces -> underscores) unless --proj is given, so the on-disk dir
    may differ from the job's display proj. Prefer a candidate that actually
    holds pipeline artifacts (an empty watch-log dir must not mask the real one)."""
    name = safe_name(name)
    san = sanitize_proj(name)
    for cand in dict.fromkeys([name, san]):
        if _proj_has_data(cand):
            return cand
    # No artifacts yet: the pipeline always writes to the sanitized dir (the UI
    # never passes --proj), so prefer it over a watch-log-only display dir.
    for cand in dict.fromkeys([san, name]):
        if os.path.isdir(os.path.join(WORK, cand)):
            return cand
    return san


def load_jobs():
    global JOBS
    if os.path.exists(JOBS_FILE):
        try:
            JOBS = common.load_json(JOBS_FILE)
        except Exception:
            JOBS = {}
    for j in JOBS.values():
        if j.get("status") == "running":
            # The server died while this book was running. Re-queue it (oldest
            # first, by its original start time) so the serial queue resumes it
            # automatically on startup - on-disk progress is preserved and the
            # pipeline skips finished pages. Never lose a user's running task.
            j["status"] = "queued"
            j["stage"] = "queued"
            j["resume_priority"] = True
            if not j.get("req"):
                j["req"] = {"name": j.get("book"), "route": j.get("route") or "auto",
                            "titleCn": j.get("titleCn") or ""}
            try:
                j["queued_at"] = time.mktime(time.strptime(j.get("started"), "%Y-%m-%d %H:%M:%S"))
            except Exception:
                j["queued_at"] = 0
            j["pid"] = None
        elif j.get("status") == "stopping":
            j["status"] = "interrupted"
        if "log" not in j or j["log"] is None:
            j["log"] = deque(maxlen=4000)
            pn = safe_name(j.get("proj", ""))
            for cand in dict.fromkeys([pn, sanitize_proj(pn)]):
                lp = os.path.join(WORK, cand, "_ui_run.log")
                if os.path.exists(lp):
                    try:
                        with io.open(lp, encoding="utf-8", errors="replace") as f:
                            for line in f:
                                j["log"].append(line.rstrip("\n"))
                    except Exception:
                        pass
                    break
        if "proc" not in j:
            j["proc"] = None
    save_jobs()


def save_jobs():
    os.makedirs(WORK, exist_ok=True)
    slim = {}
    for k, j in JOBS.items():
        slim[k] = {x: v for x, v in j.items() if x not in ("log", "proc")}
    common.save_json(JOBS_FILE, slim)


def job_public(j):
    return {k: j.get(k) for k in
            ("id", "book", "proj", "route", "status", "started", "ended",
             "stage", "done", "total", "result", "delivered", "exit", "titleCn", "queued_at")}


# ---------------------------------------------------------------- pipeline job
STAGE_HINTS = [
    (re.compile(r"^transcribe:"), "transcribe"),
    (re.compile(r"^glossary frozen"), "glossary"),
    (re.compile(r"^translate:"), "translate"),
    (re.compile(r"^check_(dual|book):"), "gate"),
    (re.compile(r"^audit"), "audit"),
    (re.compile(r"^qa:"), "build"),
    (re.compile(r"^delivered:"), "deliver"),
    (re.compile(r"^extract"), "extract"),
]
WAVE = re.compile(r"\[([\w-]+) (\d+)/(\d+)\]")
# Wave header ("translate: 292 page(s)") - show 0/N immediately instead of 0/0
# while the first pages of a wave are still in flight.
WAVE_HDR = re.compile(r"^([\w-]+): (\d+) page\(s\)")


def _extract_ticker(job, stop):
    """Show page-render progress while extract_pages.py is silent.

    The upstream renderer prints only at start and end, so a 400-page scan
    looks frozen for a quarter of an hour. Count the images it is writing and
    surface that as progress; no upstream change needed.
    """
    proj = job.get("proj") or ""
    pages_dir = os.path.join(WORK, proj, "pages")
    last = -1
    while not stop.is_set():
        try:
            if job.get("stage") in ("classify", "extract", "transcribe") and os.path.isdir(pages_dir):
                n = len([f for f in os.listdir(pages_dir) if f.lower().endswith(".jpg")])
                total = job.get("total") or 0
                if not total:
                    mp = os.path.join(WORK, proj, "meta.json")
                    if os.path.exists(mp):
                        total = common.load_json(mp, {}).get("pages_total", 0) or 0
                if n != last and n > 0:
                    last = n
                    job["stage"] = "extract"
                    job["done"], job["total"] = n, total or n
                    msg = "extract: %d/%s page images rendered" % (n, total or "?")
                    job["log"].append(msg)
                    with io.open(os.path.join(WORK, proj, "_ui_run.log"),
                                 "a", encoding="utf-8", newline="\n") as lf:
                        lf.write(msg + "\n")
        except Exception:
            pass
        stop.wait(5.0)


def watch(job):
    proc = job["proc"]
    logpath = os.path.join(WORK, job["proj"], "_ui_run.log")
    os.makedirs(os.path.dirname(logpath), exist_ok=True)
    stop = threading.Event()
    threading.Thread(target=_extract_ticker, args=(job, stop), daemon=True).start()
    with io.open(logpath, "a", encoding="utf-8", newline="\n") as lf:
        lf.write("\n===== UI run %s =====\n" % _now())
        for raw in proc.stdout:
            line = raw.rstrip("\n")
            job["log"].append(line)
            lf.write(line + "\n")
            lf.flush()
            m = WAVE.search(line)
            if m:
                job["stage"], job["done"], job["total"] = m.group(1), int(m.group(2)), int(m.group(3))
            else:
                h = WAVE_HDR.match(line)
                if h and int(h.group(2)) > 0:
                    job["stage"], job["done"], job["total"] = h.group(1), 0, int(h.group(2))
            for rx, st in STAGE_HINTS:
                if rx.match(line):
                    job["stage"] = st
                    break
            if line.startswith("RESULT: "):
                try:
                    job["result"] = json.loads(line[8:])
                except Exception:
                    pass
    proc.wait()
    stop.set()
    job["exit"] = proc.returncode
    job["ended"] = _now()
    res = job.get("result") or {}
    if job.get("stopped"):
        job["status"] = "stopped"
    elif res.get("status"):
        job["status"] = res["status"]           # ok / blocked / qa_fail
    else:
        job["status"] = "ok" if proc.returncode == 0 else "error"
    job["delivered"] = res.get("delivered") or job.get("delivered")
    job.pop("proc", None)
    with JOBS_LOCK:
        save_jobs()
    pump_queue()


def pump_queue():
    """Serial book queue: start the next queued book only when none is running.
    Called after a job finishes (ok/blocked/qa_fail/error/stopped) and after a
    cancel, so books run one at a time and never pile onto the API rate limit."""
    with JOBS_LOCK:
        if any(j.get("status") in ("running", "stopping") for j in JOBS.values()):
            return
        nxt = None
        nxt_key = None
        for j in JOBS.values():
            if j.get("status") == "queued":
                # A book interrupted mid-run resumes BEFORE books that never
                # started: it already has pages on disk and lost its place only
                # because the server died. Plain FIFO otherwise.
                key = (0 if j.get("resume_priority") else 1, j.get("queued_at", 0))
                if nxt is None or key < nxt_key:
                    nxt, nxt_key = j, key
        if nxt is None:
            return
        body = nxt.get("req") or {}
        proj = nxt["proj"]
        reuse = None
        for j in JOBS.values():
            if j.get("proj") == proj and j.get("status") not in ("running", "stopping", "queued"):
                reuse = j
                break
        jid = reuse["id"] if reuse else nxt["id"]
        log = deque(maxlen=4000)
        if reuse and reuse.get("log"):
            log.extend(list(reuse["log"])[-500:])
        log.append("──── 队列启动（上一本已结束，逐本串行避免撞限流）────")
        try:
            proc = _spawn(body, proj)
        except Exception as e:
            nxt["status"] = "error"
            nxt["ended"] = _now()
            nxt["log"].append("队列启动失败：%s" % e)
            save_jobs()
            return
        job = {"id": jid, "book": nxt["book"], "proj": proj, "route": nxt["route"],
               "titleCn": nxt.get("titleCn") or "",
               "status": "running", "started": _now(), "ended": None,
               "stage": "classify", "done": 0, "total": 0, "resume_priority": False,
               "log": log, "proc": proc, "pid": proc.pid,
               "result": None, "delivered": None, "exit": None, "req": dict(body)}
        if reuse:
            job["delivered"] = reuse.get("delivered")
        JOBS.pop(nxt["id"], None)
        JOBS[jid] = job
        save_jobs()
    threading.Thread(target=watch, args=(job,), daemon=True).start()


def _spawn(body, proj):
    name = safe_name(body.get("name"))
    pdf = os.path.join(BOOKS, name)
    route = body.get("route") or "auto"
    cmd = [sys.executable, "-u", os.path.join(ROOT, "run.py"), "translate", pdf, "--route", route]
    if body.get("force"):
        cmd.append("--force")
    if body.get("workers"):
        cmd += ["--workers", str(int(body["workers"]))]
    for flag, key in (("--title-cn", "titleCn"), ("--title-en", "titleEn"), ("--author", "author")):
        if body.get(key):
            cmd += [flag, str(body[key])]
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    return subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace", env=env)


def start_job(body):
    name = safe_name(body.get("name"))
    pdf = os.path.join(BOOKS, name)
    if not os.path.exists(pdf):
        raise ValueError("book not found: " + name)
    proj = safe_name(body.get("proj") or os.path.splitext(name)[0])
    route = body.get("route") or "auto"
    if route not in ("auto", "dual", "book"):
        raise ValueError("bad route")
    with JOBS_LOCK:
        for j in JOBS.values():
            if j.get("proj") == proj and j.get("status") in ("running", "stopping"):
                raise ValueError("project already running: " + proj)
        busy = any(j.get("status") in ("running", "stopping") for j in JOBS.values())
        reuse = None
        for j in JOBS.values():
            if j.get("proj") == proj and j.get("status") not in ("running", "stopping"):
                reuse = j
                break
        jid = reuse["id"] if reuse else _new_jid()
        if busy:
            # Another book is running -> queue this one. Books run strictly one at
            # a time (serial) so concurrent requests never pile onto the API rate limit.
            log = reuse.get("log") if reuse else None
            if log is None:
                log = deque(maxlen=4000)
            log.append("──── 已加入队列（逐本串行，上一本结束后自动开始）────")
            job = {"id": jid, "book": name, "proj": proj, "route": route,
                   "titleCn": body.get("titleCn") or "",
                   "status": "queued", "started": None, "ended": None,
                   "stage": "queued", "done": 0, "total": 0,
                   "log": log, "proc": None, "pid": None,
                   "result": None, "delivered": reuse.get("delivered") if reuse else None,
                   "exit": None, "queued_at": time.time(), "req": dict(body)}
            JOBS[jid] = job
            save_jobs()
            return job_public(job)
    proc = _spawn(body, proj)
    log = deque(maxlen=4000)
    if reuse and reuse.get("log"):
        log.extend(list(reuse["log"])[-500:])
        log.append("──── 续跑 / 重试（复用本卡片，进度自动续接）────")
    job = {"id": jid, "book": name, "proj": proj, "route": route,
           "titleCn": body.get("titleCn") or "",
           "status": "running", "started": _now(), "ended": None,
           "stage": "classify", "done": 0, "total": 0,
           "log": log, "proc": proc, "pid": proc.pid,
           "result": None, "delivered": reuse.get("delivered") if reuse else None, "exit": None,
           "req": dict(body)}
    with JOBS_LOCK:
        JOBS[jid] = job
        save_jobs()
    threading.Thread(target=watch, args=(job,), daemon=True).start()
    return job_public(job)


def stop_job(jid):
    with JOBS_LOCK:
        j = JOBS.get(jid)
    if not j:
        raise ValueError("job not found")
    if j.get("status") == "queued":
        with JOBS_LOCK:
            j["status"] = "cancelled"
            j["ended"] = _now()
            j["log"].append("──── 已取消排队 ────")
            save_jobs()
        pump_queue()
        return {"ok": True}
    if j.get("status") != "running":
        raise ValueError("job not running")
    j["stopped"] = True
    subprocess.run(["taskkill", "/PID", str(j["pid"]), "/T", "/F"],
                   capture_output=True)
    return {"ok": True}


# ------------------------------------------------------------------ book state
def classify_book(name):
    os.makedirs(WORK, exist_ok=True)
    cache = common.load_json(CLASSIFY_CACHE, {}) if os.path.exists(CLASSIFY_CACHE) else {}
    pdf = os.path.join(BOOKS, name)
    key = "%s:%d" % (name, os.path.getmtime(pdf))
    if key in cache:
        return cache[key]
    import tempfile
    from mt import scripts
    with tempfile.TemporaryDirectory() as td:
        scripts.run_script("classify_pdf.py", [pdf, "--out", td], check=False)
        rep = common.load_json(os.path.join(td, "classify_report.json"), {})
    entries = rep if isinstance(rep, list) else rep.get("books", [rep])
    e = entries[0] if entries else {}
    info = {"cls": e.get("cls", "?"), "pages": e.get("pages", 0),
            "avg_chars": e.get("avg_chars", 0), "notes": e.get("notes", [])}
    cache[key] = info
    common.save_json(CLASSIFY_CACHE, cache)
    return info


def list_books():
    out = []
    cache = common.load_json(CLASSIFY_CACHE, {}) if os.path.exists(CLASSIFY_CACHE) else {}
    if os.path.isdir(BOOKS):
        for f in sorted(os.listdir(BOOKS)):
            if f.lower().endswith(".pdf"):
                p = os.path.join(BOOKS, f)
                info = cache.get("%s:%d" % (f, os.path.getmtime(p)))
                out.append({"name": f, "size_mb": round(os.path.getsize(p) / 1048576.0, 2),
                            "cls": (info or {}).get("cls"), "pages": (info or {}).get("pages")})
    return out


def project_state(proj):
    d = os.path.join(WORK, proj)
    if not os.path.isdir(d):
        return None
    st = {"name": proj, "status": "idle", "pages": 0, "src": 0, "trans": 0, "total": 0,
          "route": "dual" if os.path.exists(os.path.join(d, "meta.json")) else "book",
          "report": None, "blocked": False}
    meta_p = os.path.join(d, "meta.json")
    lay_p = os.path.join(d, "layout.json")
    if os.path.exists(meta_p):
        st["total"] = common.load_json(meta_p, {}).get("pages_total", 0)
    elif os.path.exists(lay_p):
        st["total"] = len(common.load_json(lay_p, {}).get("pages", []))
    # Count by page-file NAME (sets) so a unit-split book is not double counted
    # after merge_units copies unit files up to the book level.
    sets = {"src": set(), "trans": set(), "pages": set()}
    dirs = [d]
    up = os.path.join(d, "units.json")
    if os.path.exists(up):
        # >=120-page books keep progress in <proj>/<UNIT>/{src,trans} until the
        # merge; count those too, otherwise progress/estimates read 0 mid-run.
        try:
            units = common.load_json(up, {}).get("units", []) or []
        except Exception:
            units = []
        for u in units:
            uid = str(u.get("id") or "")
            if uid and re.fullmatch(r"[A-Za-z0-9]+", uid):
                dirs.append(os.path.join(d, uid))
    for base in dirs:
        for sub, key in (("src", "src"), ("trans", "trans"), ("pages", "pages")):
            p = os.path.join(base, sub)
            if os.path.isdir(p):
                sets[key].update(f for f in os.listdir(p) if not f.startswith("_"))
    for key in sets:
        st[key] = len(sets[key])
    if os.path.exists(os.path.join(d, "BLOCKED.md")):
        st["blocked"] = True
        st["status"] = "blocked"
    elif os.path.exists(os.path.join(d, "REPORT.md")):
        st["status"] = "done"
    elif st["src"] or st["trans"]:
        st["status"] = "partial"
    per, tot = common.usage_summary(os.path.join(d, "llm_usage.jsonl"))
    st["tokens"] = tot
    st["models"] = sorted({k.split("/", 1)[1] for k in per})
    cfg = llm.load_config()
    pricing = common.get_pricing(cfg)
    cost = common.usage_cost(per, pricing, common.get_offpeak_pricing(cfg))
    npages = st["trans"] or st["total"] or st["pages"]
    st["cost"] = round(cost, 4)
    st["per100"] = round(cost / npages * 100, 4) if npages else None
    st["currency"] = (cfg.get("runtime", {}) or {}).get("currency", "¥")
    return st


def list_projects():
    out, seen = [], set()
    if os.path.isdir(WORK):
        for name in sorted(os.listdir(WORK)):
            if name.startswith("_"):
                continue
            if not os.path.isdir(os.path.join(WORK, name)):
                continue
            rp = resolve_proj(name)
            if rp in seen:
                continue
            seen.add(rp)
            st = project_state(rp)
            if st:
                out.append(st)
    return out


def list_deliver():
    out = []
    if os.path.isdir(DELIVER):
        for f in sorted(os.listdir(DELIVER)):
            p = os.path.join(DELIVER, f)
            if os.path.isfile(p):
                out.append({"name": f, "size_mb": round(os.path.getsize(p) / 1048576.0, 2),
                            "mtime": time.strftime("%m-%d %H:%M", time.localtime(os.path.getmtime(p)))})
    return out


# ------------------------------------------------------------------- preview
def render_pdf_page(pdf, index, dpi, cache_dir, tag):
    import pymupdf
    os.makedirs(cache_dir, exist_ok=True)
    key = "%s_%d_%d.png" % (tag, index, dpi)
    out = os.path.join(cache_dir, key)
    stamp = os.path.getmtime(pdf)
    if os.path.exists(out) and os.path.getmtime(out) >= stamp:
        return out
    doc = pymupdf.open(pdf)
    if index < 0 or index >= doc.page_count:
        doc.close()
        raise ValueError("page out of range")
    pix = doc[index].get_pixmap(dpi=dpi)
    pix.save(out)
    doc.close()
    return out


def page_text(proj, n):
    d = os.path.join(WORK, proj)
    src_p = os.path.join(d, "src", "p%04d.txt" % n)
    src_j = os.path.join(d, "src", "p%04d.json" % n)
    src = []
    if os.path.exists(src_p):
        src = io.open(src_p, encoding="utf-8").read().splitlines()
    elif os.path.exists(src_j):
        data = common.load_json(src_j)
        src = ["[%s] %s" % (k, v) for k, v in data.get("paras", {}).items()]
    tr_p = os.path.join(d, "trans", "p%04d.txt" % n)
    trans = io.open(tr_p, encoding="utf-8").read().splitlines() if os.path.exists(tr_p) else []
    return {"page": n, "src": src, "trans": trans}


# ---------------------------------------------------------------- HTTP handler
class H(BaseHTTPRequestHandler):
    server_version = "MagicTranslatorUI/1.0"

    def log_message(self, fmt, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        return json.loads(self.rfile.read(n).decode("utf-8"))

    def _read_body(self, n):
        """Read exactly n bytes, looping until complete (a single rfile.read(n)
        can return short on large uploads). Raises on premature disconnect."""
        chunks, got = [], 0
        while got < n:
            b = self.rfile.read(min(n - got, 4 * 1024 * 1024))
            if not b:
                raise IOError("upload incomplete: got %d of %d bytes" % (got, n))
            chunks.append(b)
            got += len(b)
        return b"".join(chunks)

    def _file(self, path, ctype, download=None):
        if not os.path.isfile(path):
            return self._send(404, {"error": "not found"})
        with open(path, "rb") as f:
            data = f.read()
        extra = {}
        if download:
            extra["Content-Disposition"] = "attachment; filename*=UTF-8''" + urllib.parse.quote(download)
        self._send(200, data, ctype, extra)

    # ---- GET
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        p = u.path
        try:
            if p in ("/", "/index.html"):
                return self._file(os.path.join(UI, "index.html"), "text/html; charset=utf-8")
            if p == "/app.js":
                return self._file(os.path.join(UI, "app.js"), "application/javascript; charset=utf-8")
            if p == "/style.css":
                return self._file(os.path.join(UI, "style.css"), "text/css; charset=utf-8")
            if p == "/api/state":
                cfg = llm.load_config()
                cat = llm.load_catalog(cfg)
                stages = {}
                for s in cfg["stages"]:
                    chain = llm.candidates(cfg, s)
                    stages[s] = {"model": cfg["stages"][s]["model"],
                                 "active": chain[0]["model"],
                                 "active_provider": chain[0]["provider"],
                                 "chain": [{"model": c["model"], "provider": c["provider"],
                                            "ok": (cat is None or c["provider"] != "maas"
                                                   or c["model"] in cat)} for c in chain]}
                return self._send(200, {
                    "stages": stages, "catalog": sorted(cat) if cat else [],
                    "night": schedule.describe(cfg),
                    "jobs": [job_public(j) for j in sorted(JOBS.values(), key=lambda x: (x.get("started") or "", x.get("queued_at") or 0), reverse=True)],
                    "projects": list_projects(), "deliver": list_deliver(),
                    "books": list_books(),
                    "pricing": common.get_pricing(cfg),
                    "pricing_offpeak": common.get_offpeak_pricing(cfg),
                    "currency": (cfg.get("runtime", {}) or {}).get("currency", "¥")})
            if p == "/api/job":
                j = JOBS.get(q.get("id", ""))
                if not j:
                    return self._send(404, {"error": "no job"})
                out = job_public(j)
                rp = resolve_proj(j["proj"])
                tail = int(q.get("tail", "0") or 0)
                full = list(j["log"])
                out["log"] = full[-tail:] if tail > 0 else full
                out["log_total"] = len(full)
                per, tot = common.usage_summary(os.path.join(WORK, rp, "llm_usage.jsonl"))
                _cfg = llm.load_config()
                pricing = common.get_pricing(_cfg)
                cost = common.usage_cost(per, pricing, common.get_offpeak_pricing(_cfg))
                out["usage"] = {"per": per, "tot": tot, "cost": round(cost, 4),
                                "currency": (_cfg.get("runtime", {}) or {}).get("currency", "¥")}
                ps = project_state(rp)
                npages = ps.get("trans") or ps.get("total") or ps.get("pages") or 0
                out["usage"]["per100"] = round(cost / npages * 100, 4) if npages else None
                out["project"] = ps
                return self._send(200, out)
            if p == "/api/page":
                return self._send(200, page_text(resolve_proj(q.get("proj")), int(q.get("n", "1"))))
            if p == "/api/report":
                proj = resolve_proj(q.get("proj"))
                for name in ("REPORT.md", "BLOCKED.md"):
                    fp = os.path.join(WORK, proj, name)
                    if os.path.exists(fp):
                        return self._send(200, {"name": name, "text": io.open(fp, encoding="utf-8").read()})
                return self._send(200, {"name": None, "text": ""})
            if p == "/api/img":
                which = q.get("which", "src")
                if which == "src":
                    proj = resolve_proj(q.get("proj"))
                    n = int(q.get("n", "1"))
                    fp = os.path.join(WORK, proj, "pages", "p%04d.jpg" % n)
                    if os.path.exists(fp):
                        return self._file(fp, "image/jpeg")
                    book = q.get("book")
                    src = ""
                    if not book:
                        # fall back to the source PDF recorded in project metadata
                        meta = common.load_json(os.path.join(WORK, proj, "meta.json"), {})
                        bj = common.load_json(os.path.join(WORK, proj, "book.json"), {})
                        src = meta.get("src_pdf") or bj.get("src") or ""
                        if src:
                            book = os.path.basename(src)
                    if book:
                        pdf = os.path.join(BOOKS, safe_name(book))
                        if not os.path.exists(pdf) and src and os.path.isabs(src):
                            pdf = src
                        if os.path.exists(pdf):
                            out = render_pdf_page(pdf, n - 1, 110, os.path.join(WORK, proj, "_uicache"), "orig%d" % n)
                            return self._file(out, "image/png")
                    return self._send(404, {"error": "no page image"})
                if which == "final":
                    fp = os.path.join(DELIVER, safe_name(q.get("file")))
                    k = int(q.get("k", "0"))
                    out = render_pdf_page(fp, k, 110, os.path.join(WORK, "_uicache"),
                                          "fin_%s" % re.sub(r"\W", "_", os.path.splitext(os.path.basename(fp))[0])[:40])
                    return self._file(out, "image/png")
                return self._send(400, {"error": "bad which"})
            if p == "/api/pdfinfo":
                import pymupdf
                fp = os.path.join(DELIVER, safe_name(q.get("file")))
                doc = pymupdf.open(fp)
                n = doc.page_count
                doc.close()
                return self._send(200, {"pages": n})
            if p == "/api/file":
                name = safe_name(q.get("name"))
                return self._file(os.path.join(DELIVER, name), "application/octet-stream", download=name)
            if p == "/api/health":
                return self._send(200, {"ok": True, "time": _now()})
            return self._send(404, {"error": "no route"})
        except Exception as e:
            return self._send(500, {"error": str(e)})

    # ---- PUT (upload)
    def do_PUT(self):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        try:
            if u.path != "/api/upload":
                return self._send(404, {"error": "no route"})
            name = safe_name(q.get("name", ""))
            if not name.lower().endswith(".pdf"):
                return self._send(400, {"error": "only .pdf"})
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > 1024 * 1048576:
                return self._send(400, {"error": "bad size (0-1024MB)"})
            os.makedirs(BOOKS, exist_ok=True)
            data = self._read_body(n)
            if not data[:5].startswith(b"%PDF-"):
                return self._send(400, {"error": "not a PDF file"})
            with open(os.path.join(BOOKS, name), "wb") as f:
                f.write(data)
            return self._send(200, {"name": name, "size_mb": round(n / 1048576.0, 2)})
        except Exception as e:
            sys.stderr.write("[upload] %s: %s\n" % (type(e).__name__, e))
            try:
                return self._send(500, {"error": "%s: %s" % (type(e).__name__, e)})
            except Exception:
                pass

    # ---- POST
    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        try:
            body = self._json_body()
            if u.path == "/api/start":
                return self._send(200, start_job(body))
            if u.path == "/api/stop":
                return self._send(200, stop_job(body.get("id", "")))
            if u.path == "/api/classify":
                return self._send(200, classify_book(safe_name(body.get("name"))))
            if u.path == "/api/stage":
                cfg = llm.load_config()
                stage, model = body.get("stage"), (body.get("model") or "").strip()
                if stage not in cfg["stages"] or not model:
                    return self._send(400, {"error": "bad stage/model"})
                cfg["stages"][stage]["model"] = model
                llm.save_config(cfg)
                return self._send(200, {"ok": True, "stage": stage, "model": model})
            if u.path == "/api/pricing":
                cfg = llm.load_config()
                rt = cfg.setdefault("runtime", {})
                pricing = rt.setdefault("pricing", {})
                for m, v in (body.get("pricing") or {}).items():
                    m = (m or "").strip()
                    if not m:
                        continue
                    try:
                        pricing[m] = [float(v[0]), float(v[1])]
                    except Exception:
                        return self._send(400, {"error": "bad price for %s (need [in, out])" % m})
                if body.get("currency"):
                    rt["currency"] = str(body["currency"])[:4]
                llm.save_config(cfg)
                return self._send(200, {"ok": True, "pricing": pricing,
                                        "currency": rt.get("currency", "¥")})
            if u.path == "/api/night":
                cfg = llm.load_config()
                rt = cfg.setdefault("runtime", {})
                sw = rt.setdefault("night_switch", {"enabled": False,
                                                    "tz": "Asia/Shanghai",
                                                    "stages": {}, "offpeak": {}})
                if "enabled" in body:
                    sw["enabled"] = bool(body["enabled"])
                if body.get("model"):
                    st = body.get("stage") or "translate"
                    if st not in cfg["stages"]:
                        return self._send(400, {"error": "bad stage"})
                    ent = sw.setdefault("stages", {}).setdefault(st, {})
                    ent["model"] = str(body["model"])[:80]
                    ent["provider"] = str(body.get("provider") or "maas")[:40]
                    ent.setdefault("mode", "chat")
                llm.save_config(cfg)
                return self._send(200, {"ok": True, "night": schedule.describe(cfg)})
            if u.path == "/api/refresh_models":
                env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
                p = subprocess.run([sys.executable, os.path.join(ROOT, "run.py"), "models"],
                                   cwd=ROOT, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", env=env, timeout=120)
                return self._send(200, {"ok": p.returncode == 0, "output": p.stdout + p.stderr})
            if u.path == "/api/delete":
                name = safe_name(body.get("proj"))
                rp = resolve_proj(name)
                for j in JOBS.values():
                    if j["status"] in ("running", "stopping") and resolve_proj(j["proj"]) == rp:
                        return self._send(409, {"error": "该项目正在运行，请先停止再删除"})
                removed = []
                for cand in dict.fromkeys([name, sanitize_proj(name)]):
                    d = os.path.join(WORK, cand)
                    if os.path.isdir(d):
                        shutil.rmtree(d)
                        removed.append(cand)
                for jid in [k for k, j in JOBS.items()
                            if j["status"] not in ("running", "stopping")
                            and resolve_proj(j["proj"]) == rp]:
                    del JOBS[jid]
                save_jobs()
                return self._send(200, {"ok": True, "removed": removed})
            if u.path == "/api/delfile":
                name = safe_name(body.get("name"))
                fp = os.path.join(DELIVER, name)
                if not os.path.isfile(fp):
                    return self._send(404, {"error": "no such file"})
                os.remove(fp)
                return self._send(200, {"ok": True, "removed": name})
            return self._send(404, {"error": "no route"})
        except Exception as e:
            return self._send(500, {"error": str(e)})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8610)
    args = ap.parse_args()
    os.makedirs(WORK, exist_ok=True)
    load_jobs()
    pump_queue()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), H)
    print("magic-translator UI: http://127.0.0.1:%d" % args.port, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()