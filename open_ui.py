"""Open the magic-translator UI: start the server if needed, then open a browser.

Safe to run repeatedly - if the server is already up it just opens the page.
The server is launched DETACHED so it keeps running after this script (and any
parent console) exits.
"""
import os
import subprocess
import sys
import time
import urllib.request
import webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("MT_PORT", "8610"))
URL = "http://127.0.0.1:%d" % PORT


def alive():
    try:
        with urllib.request.urlopen(URL + "/api/state", timeout=4) as r:
            return r.status == 200
    except Exception:
        return False


def _spawn_detached(cmd):
    """Start the server so it survives the parent console AND the parent's
    process group / Windows job object.

    A plain Popen (or even Start-Process) stays inside the caller's job object;
    when DSH restarts it kills the whole tree, taking the server and every
    running translation with it. Creating the process through WMI makes it a
    child of WmiPrvSE.exe instead, which is outside that job.

    _server_main.py redirects its own stdout/stderr to the log files.
    """
    # Launch python DIRECTLY (no cmd.exe, no .bat): WMI takes one command line
    # and nesting shell quotes plus redirections there fails silently.
    # _server_main.py redirects its own stdout/stderr to the log files.
    target = [cmd[0], "-u", os.path.join(ROOT, "_server_main.py")] + cmd[3:]
    wrapped = subprocess.list2cmdline(target)
    if os.name == "nt":
        try:
            ps = ("$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
                  "-Arguments @{ CommandLine = @'\n" + wrapped + "\n'@; "
                  "CurrentDirectory = '" + ROOT + "' };\n"
                  "if ($r.ReturnValue -ne 0) { exit 1 }; exit 0")
            rc = subprocess.call(["powershell", "-NoProfile", "-Command", ps],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if rc == 0:
                return "wmi"
        except Exception:
            pass
    flags = 0
    if os.name == "nt":
        flags = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED|NEW_GROUP|NO_WINDOW
    with open(os.path.join(ROOT, "server_out.log"), "ab") as o, \
         open(os.path.join(ROOT, "server_err.log"), "ab") as e:
        subprocess.Popen(cmd, cwd=ROOT, stdout=o, stderr=e,
                         creationflags=flags, close_fds=True)
    return "popen"


def main():
    if alive():
        print("server already running:", URL)
    else:
        print("starting server on port %d ..." % PORT)
        cmd = [sys.executable, "-u", os.path.join(ROOT, "server.py"), "--port", str(PORT)]
        how = _spawn_detached(cmd)
        print("spawned via", how)
        for _ in range(40):
            time.sleep(0.5)
            if alive():
                break
        if not alive():
            print("FAILED to start. See server_err.log:")
            p = os.path.join(ROOT, "server_err.log")
            if os.path.exists(p):
                with open(p, "rb") as f:
                    f.seek(max(0, os.path.getsize(p) - 2000))
                    print(f.read().decode("utf-8", "replace"))
            return 1
        print("server up:", URL)
    webbrowser.open(URL)
    print("opened browser. Queue resumes automatically; finished pages are skipped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())