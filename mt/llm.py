# -*- coding: utf-8 -*-
"""Replaceable LLM layer for the magic-book translation system.

Every pipeline stage names a *stage* in config.json, never a hard-coded model.
A stage resolves to a candidate chain: primary + fallbacks. Each candidate is
{provider, model, mode}. If models.lock.json exists and a candidate's model is
not in the catalog, it is skipped automatically. Transient errors (429/5xx/
timeout) retry the same candidate; permanent errors (model gone, 400) move to
the next candidate. Every call is logged to <proj>/llm_usage.jsonl.
"""
import base64
import io
import json
import os
import threading
import time

import requests

from . import schedule

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LOG_LOCK = threading.Lock()
_SESSIONS = {}


def _session(cfg):
    """Shared HTTP session.

    By default we BYPASS the OS/system proxy (trust_env=False). A flaky local
    proxy (e.g. clash/v2ray at 127.0.0.1:2080 picked up from Windows WinINET)
    can break the TLS handshake to the gateway (SSL: UNEXPECTED_EOF_WHILE_READING)
    even though a direct connection works fine. The maas gateway is directly
    reachable, so direct is the robust default. Set runtime.use_system_proxy=true
    to honor the system proxy instead (for environments that require it).
    """
    use_proxy = bool(cfg.get("runtime", {}).get("use_system_proxy", False))
    s = _SESSIONS.get(use_proxy)
    if s is None:
        s = requests.Session()
        s.trust_env = use_proxy
        _SESSIONS[use_proxy] = s
    return s


def load_config(path=None):
    path = path or os.path.join(ROOT, "config.json")
    if not os.path.exists(path):
        # fresh clone: config.json is gitignored (it holds the API key);
        # fall back to the sanitized template, key comes from the environment.
        example = os.path.join(ROOT, "config.example.json")
        if os.path.exists(example):
            path = example
    with io.open(path, encoding="utf-8") as f:
        return json.load(f)


def save_config(cfg, path=None):
    path = path or os.path.join(ROOT, "config.json")
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")


def provider_key(cfg, name):
    p = cfg["providers"][name]
    env = p.get("api_key_env")
    if env and os.environ.get(env):
        return os.environ[env]
    key = p.get("api_key") or ""
    if not key or key.startswith("YOUR_"):
        raise RuntimeError(
            "no API key for provider %r: set env %s, or copy config.example.json "
            "to config.json and fill api_key" % (name, env or "(api_key_env)"))
    return key


def load_catalog(cfg):
    lock = os.path.join(ROOT, cfg["runtime"].get("models_lock", "models.lock.json"))
    if os.path.exists(lock):
        with io.open(lock, encoding="utf-8") as f:
            return set(json.load(f).get("models", []))
    return None  # no catalog yet -> trust config


def list_models(cfg, provider="maas"):
    p = cfg["providers"][provider]
    r = _session(cfg).get(p["base_url"].rstrip("/") + "/models",
                     headers={"Authorization": "Bearer " + provider_key(cfg, provider)},
                     timeout=cfg["runtime"].get("timeout_s", 300))
    r.raise_for_status()
    return sorted(m["id"] for m in r.json().get("data", []))


def candidates(cfg, stage, now=None):
    """Resolve a stage to [{provider, model, mode}, ...] primary-first.

    When the night switch is on and the alternate provider is off-peak, its
    model is prepended so it wins; the configured daytime chain stays behind
    it as the fallback.
    """
    s = cfg["stages"][stage]
    out = []

    def norm(entry, base):
        if isinstance(entry, str):
            entry = {"model": entry}
        c = dict(base)
        c.update(entry)
        return c

    base = {"provider": s.get("provider", "maas"),
            "mode": s.get("mode", "chat")}
    out.append(norm({"model": s["model"]}, base))
    for fb in s.get("fallbacks", []):
        out.append(norm(fb, base))
    ov = schedule.night_override(cfg, stage, now)
    if ov:
        out.insert(0, norm(ov, base))
    # dedupe, keep order
    seen, uniq = set(), []
    for c in out:
        k = (c["provider"], c["model"], c.get("mode"))
        if k not in seen:
            seen.add(k)
            uniq.append(c)
    catalog = load_catalog(cfg)
    if catalog is not None:
        # the lock file lists the *maas* catalogue; other providers have their
        # own model ids (deepseek-flash vs deepseek-v4.1-flash) and must not be
        # filtered against it
        kept = [c for c in uniq
                if c["provider"] != "maas" or c["model"] in catalog]
        if kept:
            return kept
    return uniq


class LLMError(RuntimeError):
    pass


def _log(usage_path, rec):
    if not usage_path:
        return
    with _LOG_LOCK:
        os.makedirs(os.path.dirname(usage_path), exist_ok=True)
        with io.open(usage_path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _post(cfg, cand, payload, timeout):
    p = cfg["providers"][cand["provider"]]
    url = p["base_url"].rstrip("/") + "/chat/completions"
    return _session(cfg).post(url,
                         headers={"Authorization": "Bearer " + provider_key(cfg, cand["provider"]),
                                  "Content-Type": "application/json"},
                         json=payload, timeout=timeout)


def chat(cfg, stage, messages, usage_path=None, tag="", max_tokens=None,
         temperature=None, extra=None):
    """Run one chat completion through the stage's candidate chain.

    Returns (text, model_used). Raises LLMError if every candidate fails.
    """
    s = cfg["stages"][stage]
    rt = cfg["runtime"]
    retries = int(rt.get("retries", 2))
    timeout = int(rt.get("timeout_s", 300))
    chain = candidates(cfg, stage)
    errors = []
    for cand in chain:
        payload = {
            "model": cand["model"],
            "messages": messages,
            "temperature": s.get("temperature", 0) if temperature is None else temperature,
            "max_tokens": s.get("max_tokens", 8192) if max_tokens is None else max_tokens,
        }
        # provider-specific knobs (e.g. enable_thinking / thinking_budget) can be
        # set per stage in config.json, overridden per fallback, then per call.
        if s.get("extra"):
            payload.update(s["extra"])
        if cand.get("extra"):
            payload.update(cand["extra"])
        if extra:
            payload.update(extra)
        for attempt in range(retries + 1):
            t0 = time.time()
            rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "stage": stage,
                   "model": cand["model"], "mode": cand.get("mode", "chat"),
                   "provider": cand["provider"],
                   "offpeak": schedule.is_offpeak(
                       ((rt.get("night_switch") or {}).get("offpeak") or {}).get(cand["provider"]),
                       schedule.now_local((rt.get("night_switch") or {}).get("tz"))),
                   "tag": tag, "attempt": attempt + 1}
            try:
                r = _post(cfg, cand, payload, timeout)
            except (requests.Timeout, requests.ConnectionError) as e:
                rec.update(ok=False, error=str(e)[:200], elapsed_s=round(time.time() - t0, 2))
                _log(usage_path, rec)
                errors.append("%s: %s" % (cand["model"], str(e)[:120]))
                if attempt < retries:
                    time.sleep(2 * (attempt + 1))
                    continue
                break
            rec["elapsed_s"] = round(time.time() - t0, 2)
            if r.status_code == 200:
                try:
                    data = r.json()
                    text = data["choices"][0]["message"]["content"]
                except Exception as e:
                    rec.update(ok=False, error="bad response: %s" % str(e)[:120])
                    _log(usage_path, rec)
                    errors.append("%s: bad response" % cand["model"])
                    break
                if not text or not text.strip():
                    rec.update(ok=False, error="empty content")
                    _log(usage_path, rec)
                    errors.append("%s: empty" % cand["model"])
                    if attempt < retries:
                        continue
                    break
                u = data.get("usage") or {}
                det = u.get("prompt_tokens_details") or {}
                rec.update(ok=True, prompt_tokens=u.get("prompt_tokens"),
                           completion_tokens=u.get("completion_tokens"),
                           total_tokens=u.get("total_tokens"),
                           cached_tokens=det.get("cached_tokens"),
                           reasoning_tokens=(u.get("completion_tokens_details") or {}).get("reasoning_tokens"))
                _log(usage_path, rec)
                return text, cand["model"]
            body = r.text[:300]
            rec.update(ok=False, http=r.status_code, error=body)
            _log(usage_path, rec)
            errors.append("%s: HTTP %d %s" % (cand["model"], r.status_code, body[:120]))
            if r.status_code == 401:
                raise LLMError("auth failed (401): check api_key / env. " + body[:160])
            if r.status_code == 429 or r.status_code >= 500:
                if attempt < retries:
                    time.sleep(3 * (attempt + 1))
                    continue
                break
            # 4xx other: permanent for this candidate (bad model id, bad params)
            break
    raise LLMError("stage %s: all candidates failed: %s" % (stage, " | ".join(errors[-6:])))


def image_content(path):
    ext = os.path.splitext(path)[1].lower().lstrip(".") or "png"
    if ext == "jpg":
        ext = "jpeg"
    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    return {"type": "image_url",
            "image_url": {"url": "data:image/%s;base64,%s" % (ext, b64)}}


def vision_messages(system, text, image_paths):
    content = [{"type": "text", "text": text}]
    for p in image_paths:
        content.append(image_content(p))
    msgs = []
    if system:
        msgs.append({"role": "system", "content": system})
    msgs.append({"role": "user", "content": content})
    return msgs


def mt_translate(cfg, text, terms=None, usage_path=None, tag=""):
    """Dedicated MT model call (qwen-mt-*). Returns (translated_text, model).

    terms: [{source, target}] glossary lock. On any failure raises LLMError so
    the caller can fall back to the chat path.
    """
    s = cfg["stages"]["translate"]
    opts = {"source_lang": s.get("source_lang", "English"),
            "target_lang": s.get("target_lang", "Chinese")}
    if terms:
        opts["terms"] = terms
    msgs = [{"role": "user", "content": text}]
    return chat(cfg, "translate", msgs, usage_path=usage_path, tag=tag,
                extra={"translation_options": opts})
