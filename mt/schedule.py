"""Off-peak detection and the night model switch.

Two different peak calendars are in play, and they do NOT agree:

  * Aliyun Bailian (and resellers of it): peak 08:00-22:00 every day,
    off-peak 22:00-08:00 -> half price.
  * DeepSeek official: peak is Beijing Mon-Fri 09:00-12:00 and 14:00-18:00,
    excluding Chinese public holidays. Everything else - nights, weekends,
    holidays - is off-peak at half price.

So "run it at night" is only half the story: on a Sunday the DeepSeek direct
route is half price all day, while the Bailian route is still at peak until
22:00. The switch therefore asks the *target provider's* calendar, not a
single global window.

Nothing here changes a running job: candidates() is consulted per call, and
a job that already started keeps whatever it resolved unless it re-resolves.
"""
import datetime

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

DEFAULT_TZ = "Asia/Shanghai"


def now_local(tz=None):
    tz = tz or DEFAULT_TZ
    if ZoneInfo is not None:
        try:
            return datetime.datetime.now(ZoneInfo(tz))
        except Exception:  # noqa: BLE001
            pass
    # fixed +08:00 fallback
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))


def _hhmm(s):
    h, _, m = str(s).partition(":")
    return int(h) * 60 + int(m or 0)


def is_offpeak(rule, now=None):
    """True when `rule` says the current moment is the cheap half of the day.

    rule types:
      {"type": "daily", "start": "22:00", "end": "08:00"}
          off-peak window, may wrap midnight.
      {"type": "weekday_peak", "peak_hours": [[9,12],[14,18]],
       "peak_days": [0,1,2,3,4], "holidays": ["2026-10-01", ...]}
          off-peak = anything NOT inside a peak hour on a peak day.
    Unknown / missing rule -> False (never guess a discount).
    """
    if not rule:
        return False
    now = now or now_local()
    kind = rule.get("type", "daily")
    if kind == "daily":
        cur = now.hour * 60 + now.minute
        a, b = _hhmm(rule.get("start", "22:00")), _hhmm(rule.get("end", "08:00"))
        return (cur >= a or cur < b) if a > b else (a <= cur < b)
    if kind == "weekday_peak":
        day = now.strftime("%Y-%m-%d")
        if day in (rule.get("holidays") or []):
            return True
        if day in (rule.get("extra_workdays") or []):
            pass  # 调休: a weekend day that counts as a workday
        elif now.weekday() not in (rule.get("peak_days") or [0, 1, 2, 3, 4]):
            return True
        h = now.hour + now.minute / 60.0
        for lo, hi in (rule.get("peak_hours") or [[9, 12], [14, 18]]):
            if lo <= h < hi:
                return False
        return True
    return False


def night_override(cfg, stage, now=None):
    """Return the alternate {provider, model, mode} for `stage`, or None.

    Fires only when the switch is enabled, the stage is listed, and the
    alternate's provider is currently off-peak.
    """
    rt = (cfg or {}).get("runtime", {}) or {}
    sw = rt.get("night_switch") or {}
    if not sw.get("enabled"):
        return None
    alt = (sw.get("stages") or {}).get(stage)
    if not alt:
        return None
    prov = alt.get("provider") or (cfg["stages"][stage].get("provider", "maas"))
    rule = (sw.get("offpeak") or {}).get(prov)
    if rule is None:
        # fall back to a single global window if the user only set that
        rule = sw.get("window")
    now = now or now_local(sw.get("tz"))
    if not is_offpeak(rule, now):
        return None
    out = {"provider": prov, "model": alt["model"]}
    if alt.get("mode"):
        out["mode"] = alt["mode"]
    if alt.get("extra"):
        out["extra"] = alt["extra"]
    return out


def describe(cfg, now=None):
    """Human-readable state, for the CLI and the UI."""
    rt = (cfg or {}).get("runtime", {}) or {}
    sw = rt.get("night_switch") or {}
    now = now or now_local(sw.get("tz"))
    rows = []
    for prov, rule in (sw.get("offpeak") or {}).items():
        rows.append({"provider": prov, "offpeak_now": is_offpeak(rule, now),
                     "rule": rule})
    active = {}
    for stage in (sw.get("stages") or {}):
        ov = night_override(cfg, stage, now)
        active[stage] = ov
    return {"enabled": bool(sw.get("enabled")), "now": now.isoformat(timespec="seconds"),
            "weekday": now.strftime("%A"), "providers": rows, "active": active}