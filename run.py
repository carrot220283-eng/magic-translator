# -*- coding: utf-8 -*-
"""magic-translator CLI.

  python run.py translate <pdf> [options]     run the full pipeline (resumable)
  python run.py models                        refresh model catalog + validate chains
  python run.py status <proj>                 progress / report / blocked pages
  python run.py check <proj> [--kind dual|book]   re-run the authoritative gate

Options for translate:
  --route auto|dual|book   auto = classify first (A->book, B/C->dual)
  --proj NAME              work dir name (default: pdf stem)
  --workers N              parallel page workers (default runtime.workers)
  --set stage=model        replace a stage's primary model (persisted to config.json)
  --force                  redo cached pages / glossary
  --limit N                first N pages only (pilot)
  --no-deliver             build + QA but do not copy to deliver/
  --no-units               skip unit splitting even for big books
  --dpi N                  page render dpi (default 200, the skill's iron rule)
  --title-cn X --title-en Y --author Z
"""
import argparse
import io
import json
import os
import sys

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from mt import common, llm, schedule, scripts  # noqa: E402


def cmd_models(cfg, args):
    provider = args.provider
    models = llm.list_models(cfg, provider)
    lock = os.path.join(ROOT, cfg["runtime"].get("models_lock", "models.lock.json"))
    common.save_json(lock, {"provider": provider,
                            "fetched_at": __import__("time").strftime("%Y-%m-%dT%H:%M:%S"),
                            "models": models})
    print("catalog: %d models -> %s" % (len(models), lock))
    cat = set(models)
    print("\n%-14s %-22s %s" % ("STAGE", "PRIMARY", "CHAIN (x = not in catalog)"))
    for stage in cfg["stages"]:
        chain = llm.candidates(cfg, stage)
        desc = " -> ".join(("%s%s" % (c["model"], "" if c["model"] in cat else " [x]"))
                           for c in chain)
        print("%-14s %-22s %s" % (stage, cfg["stages"][stage]["model"], desc))
    missing = [s for s in cfg["stages"]
               if not any(c["model"] in cat for c in llm.candidates(cfg, s))]
    if missing:
        print("\nWARNING: stages with NO available model: %s" % ", ".join(missing))
        print("fix: python run.py translate ... --set <stage>=<model>  (or edit config.json)")
    return 0


def cmd_translate(cfg, args):
    from mt import pipeline_book, pipeline_dual
    pdf = os.path.abspath(args.pdf)
    if not os.path.exists(pdf):
        print("no such pdf: %s" % pdf)
        return 2
    opts = {"proj": args.proj, "workers": args.workers, "force": args.force,
            "limit": args.limit, "no_deliver": args.no_deliver, "no_units": args.no_units,
            "dpi": args.dpi, "title_cn": args.title_cn, "title_en": args.title_en,
            "author": args.author}
    route = args.route
    if route == "auto":
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            scripts.run_script("classify_pdf.py", [pdf, "--out", td], check=False)
            rep = common.load_json(os.path.join(td, "classify_report.json"), {})
        entries = rep if isinstance(rep, list) else rep.get("books", [rep])
        cls = ""
        for e in entries:
            if isinstance(e, dict):
                cls = e.get("cls") or e.get("class") or ""
                break
        route = "book" if cls == "A" else "dual"
        print("classify -> %s => route %s" % (cls or "?", route))
    if route == "book":
        res = pipeline_book.run(pdf, cfg, opts)
    else:
        res = pipeline_dual.run(pdf, cfg, opts)
    print("\nRESULT: %s" % json.dumps({k: v for k, v in res.items() if k != "fails"},
                                       ensure_ascii=False))
    if res.get("fails"):
        print("failing pages: %s" % sorted(res["fails"]))
    return 0 if res.get("status") == "ok" else (2 if res.get("status") == "blocked" else 3)


def cmd_status(cfg, args):
    proj = os.path.abspath(args.proj)
    if not os.path.isdir(proj):
        print("no such project: %s" % proj)
        return 2
    for name in ("REPORT.md", "BLOCKED.md"):
        p = os.path.join(proj, name)
        if os.path.exists(p):
            print("== %s ==" % name)
            print(io.open(p, encoding="utf-8").read())
    for sub in ("src", "trans", "pages"):
        d = os.path.join(proj, sub)
        if os.path.isdir(d):
            print("%s: %d file(s)" % (sub, len(os.listdir(d))))
    per, tot = common.usage_summary(os.path.join(proj, "llm_usage.jsonl"))
    print("LLM: %d calls (%d ok), %d in / %d out tokens"
          % (tot["calls"], tot["ok"], tot["prompt"], tot["completion"]))
    for k in sorted(per):
        e = per[k]
        print("  %-34s calls=%-4d ok=%-4d in=%-8d out=%d" % (k, e["calls"], e["ok"], e["prompt"], e["completion"]))
    return 0


def cmd_check(cfg, args):
    proj = os.path.abspath(args.proj)
    name = "check_dual.py" if args.kind == "dual" else "check_book.py"
    p = scripts.run_script(name, [proj], check=False)
    print(p.stdout)
    return p.returncode


def cmd_night(cfg, args):
    """Show or toggle the off-peak model switch."""
    rt = cfg["runtime"]
    sw = rt.setdefault("night_switch", {"enabled": False, "tz": "Asia/Shanghai",
                                       "stages": {}, "offpeak": {}})
    if args.on:
        sw["enabled"] = True
    if args.off:
        sw["enabled"] = False
    if args.on or args.off:
        llm.save_config(cfg)
        print("night_switch enabled = %s (persisted)" % sw["enabled"])
    st = schedule.describe(cfg)
    print("now: %s (%s)" % (st["now"], st["weekday"]))
    for row in st["providers"]:
        r = row["rule"]
        if r.get("type") == "weekday_peak":
            desc = "peak Mon-Fri %s, half price otherwise" % (
                ",".join("%02d-%02d" % (a, b) for a, b in r.get("peak_hours", [])))
        else:
            desc = "off-peak %s-%s daily" % (r.get("start"), r.get("end"))
        print("  %-18s %-5s  %s" % (row["provider"],
                                    "CHEAP" if row["offpeak_now"] else "peak", desc))
    for stage in cfg["stages"]:
        chain = llm.candidates(cfg, stage)
        ov = st["active"].get(stage)
        mark = "  <- night override ACTIVE" if ov else ""
        print("  %-14s -> %s/%s%s" % (stage, chain[0]["provider"], chain[0]["model"], mark))
    return 0


def main():
    ap = argparse.ArgumentParser(prog="run.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    t = sub.add_parser("translate", help="run the full pipeline")
    t.add_argument("pdf")
    t.add_argument("--route", choices=["auto", "dual", "book"], default="auto")
    t.add_argument("--proj", default=None)
    t.add_argument("--workers", type=int, default=None)
    t.add_argument("--set", action="append", default=[], metavar="STAGE=MODEL")
    t.add_argument("--force", action="store_true")
    t.add_argument("--limit", type=int, default=None)
    t.add_argument("--no-deliver", action="store_true")
    t.add_argument("--no-units", action="store_true")
    t.add_argument("--dpi", type=int, default=None)
    t.add_argument("--title-cn", default=None)
    t.add_argument("--title-en", default=None)
    t.add_argument("--author", default=None)

    m = sub.add_parser("models", help="refresh catalog + validate stage chains")
    m.add_argument("--provider", default="maas")

    s = sub.add_parser("status", help="project progress / report")
    s.add_argument("proj")

    c = sub.add_parser("check", help="re-run the authoritative gate")
    c.add_argument("proj")
    c.add_argument("--kind", choices=["dual", "book"], default="dual")

    n = sub.add_parser("night", help="show / toggle the off-peak model switch")
    n.add_argument("--on", action="store_true")
    n.add_argument("--off", action="store_true")

    args = ap.parse_args()
    cfg = llm.load_config()
    if getattr(args, "set", None):
        for kv in args.set:
            if "=" not in kv:
                print("--set wants stage=model, got %r" % kv)
                return 2
            stage, model = kv.split("=", 1)
            if stage not in cfg["stages"]:
                print("unknown stage %r (have: %s)" % (stage, ", ".join(cfg["stages"])))
                return 2
            cfg["stages"][stage]["model"] = model.strip()
            print("stage %s -> %s (persisted)" % (stage, model.strip()))
        llm.save_config(cfg)
    if args.cmd == "models":
        return cmd_models(cfg, args)
    if args.cmd == "translate":
        return cmd_translate(cfg, args)
    if args.cmd == "status":
        return cmd_status(cfg, args)
    if args.cmd == "check":
        return cmd_check(cfg, args)
    if args.cmd == "night":
        return cmd_night(cfg, args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
