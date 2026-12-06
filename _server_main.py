"""Entry point that logs to files itself, so it can be spawned without a shell.

WMI (Win32_Process.Create) is used to escape the parent's Windows job object,
but it takes a single command line - nesting cmd.exe quotes plus redirections
there is fragile. Redirecting inside Python avoids the shell entirely.
"""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))


def main():
    out = open(os.path.join(ROOT, "server_out.log"), "ab", buffering=0)
    err = open(os.path.join(ROOT, "server_err.log"), "ab", buffering=0)
    os.dup2(out.fileno(), 1)
    os.dup2(err.fileno(), 2)
    sys.stdout = os.fdopen(1, "w", encoding="utf-8", errors="replace", buffering=1)
    sys.stderr = os.fdopen(2, "w", encoding="utf-8", errors="replace", buffering=1)
    os.chdir(ROOT)
    sys.path.insert(0, ROOT)
    import server
    server.main()


if __name__ == "__main__":
    main()