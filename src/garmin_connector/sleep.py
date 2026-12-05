"""Sleep and recovery from Garmin, so Claude can comment on sleep and adjust training.

Garmin files a night under the date you woke up: the sleep for 2026-12-05 is
the night of the 4th into the 5th.

``get_sleep_data`` returns a ``dailySleepDTO`` (score, stages in seconds,
times as epoch milliseconds) plus a few top-level fields for the night
(resting heart rate, overnight HRV, HRV status, body battery change). HRV
status and morning training readiness come from their own endpoints. Each
extra source is optional: if one fails or is empty, the rest still comes back.

Everything here is plain data in, plain data out, so it can be tested without
a Garmin account.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable


def _num(v: Any) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def minutes(seconds: Any) -> int | None:
    s = _num(seconds)
    return round(s / 60) if s is not None else None


def hours_text(seconds: Any) -> str | None:
    """7h 32m"""
    m = minutes(seconds)
    if m is None:
        return None
    return f"{m // 60}h {m % 60:02d}m"


def clock(ms: Any) -> str | None:
    """Garmin's 'local' timestamps are epoch ms already shifted to local time."""
    v = _num(ms)
    if not v:
        return None
    return datetime.fromtimestamp(v / 1000, tz=timezone.utc).strftime("%H:%M")


def readable(key: Any) -> str | None:
    """POSITIVE_LONG_AND_DEEP -> 'positive long and deep'."""
    if not key or not isinstance(key, str):
        return None
    return key.replace("_", " ").lower()


def _score(entry: Any) -> dict[str, Any] | None:
    """One sleep sub-score, e.g. {'value': 82, 'qualifierKey': 'GOOD'}."""
    if not isinstance(entry, dict):
        return None
    out: dict[str, Any] = {}
    if entry.get("value") is not None:
        out["value"] = entry["value"]
    if entry.get("qualifierKey"):
        out["rating"] = readable(entry["qualifierKey"])
    if entry.get("optimalStart") is not None and entry.get("optimalEnd") is not None:
        out["ideal_range"] = f"{entry['optimalStart']:g}-{entry['optimalEnd']:g}"
    return out or None


def parse_night(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """The useful parts of one night from get_sleep_data, or None if nothing was recorded."""
    payload = payload or {}
    dto = payload.get("dailySleepDTO") or {}
    total = _num(dto.get("sleepTimeSeconds"))
    if not total:
        return None

    scores = dto.get("sleepScores") or {}
    overall = _score(scores.get("overall")) or {}
    night: dict[str, Any] = {"date": dto.get("calendarDate")}
    if overall.get("value") is not None:
        night["score"] = overall["value"]
    if overall.get("rating"):
        night["rating"] = overall["rating"]
    night["duration"] = hours_text(total)
    night["sleep_minutes"] = minutes(total)

    stages = {}
    for name, key in (("deep", "deepSleepSeconds"), ("light", "lightSleepSeconds"), ("rem", "remSleepSeconds"), ("awake", "awakeSleepSeconds")):
        m = minutes(dto.get(key))
        if m is not None:
            stages[name] = {"minutes": m, **({"percent": round(100 * m / night["sleep_minutes"])} if name != "awake" and night["sleep_minutes"] else {})}
    if stages:
        night["stages"] = stages

    bed, wake = clock(dto.get("sleepStartTimestampLocal")), clock(dto.get("sleepEndTimestampLocal"))
    if bed and wake:
        night["bedtime"], night["wake_time"] = bed, wake

    need = dto.get("sleepNeed") or {}
    if isinstance(need, dict) and need.get("actual"):
        night["sleep_need"] = hours_text(need["actual"] * 60)

    details = {k: v for k, v in ((k, _score(scores.get(k))) for k in scores if k != "overall") if v}
    if details:
        night["score_breakdown"] = {_snake(k): v for k, v in details.items()}

    for out_key, value in (
        ("feedback", readable(dto.get("sleepScoreFeedback"))),
        ("insight", readable(dto.get("sleepScoreInsight"))),
        ("awake_count", dto.get("awakeCount")),
        ("avg_sleep_stress", dto.get("avgSleepStress")),
        ("resting_hr", payload.get("restingHeartRate")),
        ("overnight_hrv_ms", payload.get("avgOvernightHrv") or dto.get("avgSleepHRV")),
        ("hrv_status", readable(payload.get("hrvStatus"))),
        ("body_battery_gained", payload.get("bodyBatteryChange")),
        ("avg_spo2", dto.get("averageSpO2Value") or dto.get("avgSpO2")),
        ("avg_respiration", dto.get("averageRespirationValue")),
        ("naps_minutes", minutes(dto.get("napTimeSeconds")) or None),
    ):
        if value is not None:
            night[out_key] = round(value, 1) if isinstance(value, float) else value
    return night


def _snake(key: str) -> str:
    return "".join("_" + c.lower() if c.isupper() else c for c in key)


def parse_hrv(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    s = (payload or {}).get("hrvSummary") or {}
    if not s:
        return None
    out: dict[str, Any] = {}
    for out_key, key in (("last_night_avg_ms", "lastNightAvg"), ("weekly_avg_ms", "weeklyAvg"), ("last_night_5min_high_ms", "lastNight5MinHigh")):
        if s.get(key) is not None:
            out[out_key] = s[key]
    if s.get("status"):
        out["status"] = readable(s["status"])
    base = s.get("baseline") or {}
    if base.get("balancedLow") is not None and base.get("balancedUpper") is not None:
        out["balanced_range_ms"] = f"{base['balancedLow']:g}-{base['balancedUpper']:g}"
    if s.get("feedbackPhrase"):
        out["feedback"] = readable(s["feedbackPhrase"])
    return out or None


def parse_readiness(entry: dict[str, Any] | None) -> dict[str, Any] | None:
    if not entry:
        return None
    out: dict[str, Any] = {}
    if entry.get("score") is not None:
        out["score"] = entry["score"]
    if entry.get("level"):
        out["level"] = readable(entry["level"])
    if entry.get("feedbackShort"):
        out["feedback"] = readable(entry["feedbackShort"])
    rec = _num(entry.get("recoveryTime"))
    if rec is not None and entry.get("recoveryTimeChangePhrase") != "REACHED_ZERO":
        out["recovery_hours_left"] = round(rec / 60, 1)
    for out_key, key in (("acute_load", "acuteLoad"), ("sleep_history_factor", "sleepHistoryFactorFeedback"), ("hrv_factor", "hrvFactorFeedback"), ("stress_history_factor", "stressHistoryFactorFeedback")):
        v = entry.get(key)
        if v is not None:
            out[out_key] = readable(v) if isinstance(v, str) else v
    return out or None


def _level(point: Any) -> float | None:
    """A body battery sample: [timestamp, level] or [timestamp, status, level, version]."""
    if not isinstance(point, (list, tuple)) or len(point) < 2:
        return None
    for v in (point[1], point[2] if len(point) > 2 else None):
        if isinstance(v, (int, float)) and 0 <= v <= 100:
            return v
    return None


def parse_body_battery(days: list[dict[str, Any]] | None, wake_ms_gmt: Any = None) -> dict[str, Any] | None:
    """Body battery at wake-up (if we know when that was) and the latest reading."""
    entry = (days or [None])[0] or {}
    points = [(p[0], _level(p)) for p in entry.get("bodyBatteryValuesArray") or [] if _level(p) is not None]
    if not points:
        return None
    out: dict[str, Any] = {"latest": points[-1][1]}
    wake = _num(wake_ms_gmt)
    if wake:
        before = [lvl for ts, lvl in points if ts <= wake]
        if before:
            out["at_wake"] = before[-1]
    for k in ("charged", "drained"):
        if entry.get(k) is not None:
            out[k] = entry[k]
    return out


def _try(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except Exception:  # noqa: BLE001 - an optional source failing shouldn't hide the rest
        return None


def sleep_report(api, day: str) -> dict[str, Any]:
    """One night in detail, plus HRV status, morning readiness and body battery for that day."""
    raw = api.get_sleep_data(day)
    night = parse_night(raw)
    report: dict[str, Any] = {"date": day}
    if night:
        report["sleep"] = night
    else:
        report["sleep"] = None
        report["note"] = "No sleep recorded for this night (watch not worn, or not synced yet)."
    for key, value in (
        ("hrv", _try(lambda: parse_hrv(api.get_hrv_data(day)))),
        ("training_readiness", _try(lambda: parse_readiness(api.get_morning_training_readiness(day)))),
        ("body_battery", _try(lambda: parse_body_battery(api.get_body_battery(day), ((raw or {}).get("dailySleepDTO") or {}).get("sleepEndTimestampGMT")))),
    ):
        if value:
            report[key] = value
    return report


TREND_KEYS = ("score", "rating", "duration", "sleep_minutes", "bedtime", "wake_time", "resting_hr", "overnight_hrv_ms", "hrv_status", "body_battery_gained")


def sleep_trend(api, nights: int, end: date) -> dict[str, Any]:
    """The last `nights` nights, one short line each, plus averages."""
    days = [(end - timedelta(days=i)).isoformat() for i in range(nights)][::-1]
    with ThreadPoolExecutor(max_workers=4) as pool:
        raws = list(pool.map(lambda d: _try(lambda: api.get_sleep_data(d)), days))

    rows = []
    for d, raw in zip(days, raws):
        night = parse_night(raw)
        if not night:
            rows.append({"date": d, "sleep": None})
            continue
        row = {"date": d, **{k: night[k] for k in TREND_KEYS if k in night}}
        stages = night.get("stages") or {}
        for s in ("deep", "rem"):
            if s in stages:
                row[f"{s}_minutes"] = stages[s]["minutes"]
        rows.append(row)

    def avg(key: str) -> float | None:
        vals = [r[key] for r in rows if isinstance(r.get(key), (int, float))]
        return round(sum(vals) / len(vals), 1) if vals else None

    recorded = [r for r in rows if r.get("sleep_minutes")]
    summary: dict[str, Any] = {"nights_recorded": len(recorded), "nights_asked": nights}
    for key in ("score", "sleep_minutes", "deep_minutes", "rem_minutes", "resting_hr", "overnight_hrv_ms", "body_battery_gained"):
        v = avg(key)
        if v is not None:
            summary[f"avg_{key}"] = v
    if summary.get("avg_sleep_minutes"):
        summary["avg_duration"] = hours_text(summary["avg_sleep_minutes"] * 60)
    if len(recorded) >= 6:
        half = len(recorded) // 2
        early = [r["score"] for r in recorded[:half] if r.get("score") is not None]
        late = [r["score"] for r in recorded[half:] if r.get("score") is not None]
        if early and late:
            summary["score_change"] = round(sum(late) / len(late) - sum(early) / len(early), 1)
    return {"summary": summary, "nights": rows}
