# -*- coding: utf-8 -*-
"""Thread-pool page workers. On-disk files are the only truth (skill lesson:
a wave can lose whole slices; never trust an in-memory 'done' list)."""
import concurrent.futures as cf
import threading
import time

_PRINT_LOCK = threading.Lock()


def say(msg):
    with _PRINT_LOCK:
        print(msg, flush=True)


def run_wave(fn, items, workers, label="wave"):
    """fn(item) -> (ok: bool, info: str). Items may be unhashable (dicts);
    results are stored by index. Returns [(item, (ok, info)), ...].

    Exceptions inside fn are captured as failures, never kill the wave.
    """
    items = list(items)
    results = [None] * len(items)
    t0 = time.time()
    done = [0]

    def wrap(idx_item):
        idx, item = idx_item
        try:
            ok, info = fn(item)
        except Exception as e:
            ok, info = False, "%s: %s" % (type(e).__name__, str(e)[:200])
        tag = item.get("page", item.get("id", "?")) if isinstance(item, dict) else item
        with _PRINT_LOCK:
            done[0] += 1
            mark = "ok " if ok else "ERR"
            print("[%s %d/%d] %s %s %s" % (label, done[0], len(items), mark, tag,
                                           "" if ok else info), flush=True)
        return idx, ok, info

    with cf.ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for idx, ok, info in ex.map(wrap, enumerate(items)):
            results[idx] = (ok, info)
    bad = [i for i, r in enumerate(results) if r and not r[0]]
    say("[%s] %d/%d ok in %.1fs%s" % (label, len(items) - len(bad), len(items),
                                      time.time() - t0,
                                      ("; failed idx: %s" % bad[:12]) if bad else ""))
    return list(zip(items, results))
