# -*- coding: utf-8 -*-
"""Subprocess wrapper for the frozen upstream scripts (zero-LLM gates)."""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "upstream", "scripts")


class ScriptError(RuntimeError):
    def __init__(self, name, code, out, err):
        self.name, self.code, self.out, self.err = name, code, out, err
        super().__init__("upstream %s exited %d\n%s\n%s"
                         % (name, code, (out or "")[-1500:], (err or "")[-800:]))


def run_script(name, args, check=True, timeout=3600, cwd=ROOT):
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    cmd = [sys.executable, os.path.join(SCRIPTS, name)] + [str(a) for a in args]
    p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if check and p.returncode != 0:
        raise ScriptError(name, p.returncode, p.stdout, p.stderr)
    return p


def read_report(proj, name):
    import io
    path = os.path.join(proj, name)
    if not os.path.exists(path):
        return ""
    with io.open(path, encoding="utf-8") as f:
        return f.read()


def fail_pages(report_text):
    """Parse 'pNNNN FAIL reason' lines from _check_dual.txt / _check_book.txt."""
    import re
    out = {}
    for m in re.finditer(r"^p(\d{4}) FAIL (.+)$", report_text, re.M):
        out.setdefault(int(m.group(1)), []).append(m.group(2).strip())
    return out
