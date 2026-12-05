import json
from datetime import date

import anyio
import pytest
from mcp import Client

from garmin_connector import server, sleep

# 2026-12-05 06:45 local, stored by Garmin as "local" epoch ms
WAKE_LOCAL = 1796453100000
WAKE_GMT = WAKE_LOCAL - 2 * 3600 * 1000


def night(day, score=78, total=7 * 3600 + 30 * 60):
    return {
        "dailySleepDTO": {
            "calendarDate": day,
            "sleepTimeSeconds": total,
            "deepSleepSeconds": 5400,
            "lightSleepSeconds": 13500,
            "remSleepSeconds": 8100,
            "awakeSleepSeconds": 1200,
            "napTimeSeconds": 0,
            "sleepStartTimestampLocal": WAKE_LOCAL - (total + 1200) * 1000,
            "sleepEndTimestampLocal": WAKE_LOCAL,
            "sleepEndTimestampGMT": WAKE_GMT,
            "awakeCount": 2,
            "avgSleepStress": 14.0,
            "averageRespirationValue": 14.2,
            "sleepScoreFeedback": "POSITIVE_LONG_AND_DEEP",
            "sleepScoreInsight": "NONE",
            "sleepNeed": {"actual": 480},
            "sleepScores": {
                "overall": {"value": score, "qualifierKey": "FAIR"},
                "remPercentage": {"value": 30, "qualifierKey": "EXCELLENT", "optimalStart": 21.0, "optimalEnd": 31.0},
                "awakeCount": {"value": 2, "qualifierKey": "GOOD"},
            },
        },
        "restingHeartRate": 52,
        "avgOvernightHrv": 48.0,
        "hrvStatus": "BALANCED",
        "bodyBatteryChange": 55,
    }


class FakeGarmin:
    def __init__(self, nights=None):
        self.nights = nights if nights is not None else {}

    def get_sleep_data(self, day):
        return self.nights.get(day, {"dailySleepDTO": {"calendarDate": day, "sleepTimeSeconds": None}})

    def get_hrv_data(self, day):
        return {"hrvSummary": {"lastNightAvg": 48, "weeklyAvg": 51, "status": "BALANCED", "feedbackPhrase": "HRV_BALANCED_2",
                               "baseline": {"balancedLow": 45, "balancedUpper": 60}}}

    def get_morning_training_readiness(self, day):
        return {"score": 63, "level": "MODERATE", "feedbackShort": "GOOD_SLEEP_HISTORY", "recoveryTime": 600,
                "recoveryTimeChangePhrase": "DECREASING", "acuteLoad": 410}

    def get_body_battery(self, day):
        return [{"date": day, "charged": 60, "drained": 12,
                 "bodyBatteryValuesArray": [[WAKE_GMT - 3600000, 70], [WAKE_GMT, 82], [WAKE_GMT + 3600000, 78]]}]


def test_parse_night():
    n = sleep.parse_night(night("2026-12-05"))
    assert n["score"] == 78 and n["rating"] == "fair"
    assert n["duration"] == "7h 30m" and n["sleep_minutes"] == 450
    assert n["stages"]["deep"] == {"minutes": 90, "percent": 20}
    assert n["stages"]["awake"] == {"minutes": 20}
    assert n["wake_time"] == "06:45" and n["bedtime"] == "22:55"
    assert n["sleep_need"] == "8h 00m"
    assert n["score_breakdown"]["rem_percentage"] == {"value": 30, "rating": "excellent", "ideal_range": "21-31"}
    assert n["feedback"] == "positive long and deep"
    assert n["resting_hr"] == 52 and n["overnight_hrv_ms"] == 48.0 and n["hrv_status"] == "balanced"
    assert n["body_battery_gained"] == 55
    assert "naps_minutes" not in n


def test_no_sleep_is_none():
    assert sleep.parse_night({"dailySleepDTO": {"sleepTimeSeconds": None}}) is None
    assert sleep.parse_night(None) is None


def test_report_combines_sources():
    r = sleep.sleep_report(FakeGarmin({"2026-12-05": night("2026-12-05")}), "2026-12-05")
    assert r["sleep"]["score"] == 78
    assert r["hrv"]["balanced_range_ms"] == "45-60" and r["hrv"]["status"] == "balanced"
    assert r["training_readiness"] == {"score": 63, "level": "moderate", "feedback": "good sleep history",
                                       "recovery_hours_left": 10.0, "acute_load": 410}
    assert r["body_battery"] == {"latest": 78, "at_wake": 82, "charged": 60, "drained": 12}


def test_report_survives_missing_extras():
    class Broken(FakeGarmin):
        def get_hrv_data(self, day):
            raise RuntimeError("404")

        def get_morning_training_readiness(self, day):
            return None

    r = sleep.sleep_report(Broken(), "2026-12-05")
    assert r["sleep"] is None and "No sleep recorded" in r["note"]
    assert "hrv" not in r and "training_readiness" not in r
    assert r["body_battery"]["latest"] == 78


def test_trend():
    nights = {f"2026-12-0{d}": night(f"2026-12-0{d}", score=60 + 3 * d) for d in range(1, 6)}
    nights["2026-11-30"] = night("2026-11-30", score=55)
    out = sleep.sleep_trend(FakeGarmin(nights), 7, date(2026, 12, 5))
    assert [n["date"] for n in out["nights"]][0] == "2026-11-29" and out["nights"][0]["sleep"] is None
    assert out["nights"][-1]["score"] == 75 and out["nights"][-1]["deep_minutes"] == 90
    s = out["summary"]
    assert s["nights_recorded"] == 6 and s["avg_duration"] == "7h 30m"
    assert s["score_change"] > 0


@pytest.fixture
def fake(monkeypatch):
    f = FakeGarmin({"2026-12-05": night("2026-12-05")})
    monkeypatch.setattr(server.clients, "_clients", {"default": f})
    return f


def call(name, args):
    async def go():
        async with Client(server.mcp) as c:
            return await c.call_tool(name, args)

    return anyio.run(go)


def text(result):
    return "".join(getattr(c, "text", "") for c in result.content)


def test_sleep_tools_over_mcp(fake):
    r = call("sleep_report", {"date": "2026-12-05"})
    assert not r.is_error, text(r)
    assert json.loads(text(r))["sleep"]["score"] == 78

    r = call("sleep_trend", {"nights": 3, "end_date": "2026-12-05"})
    assert not r.is_error, text(r)
    assert json.loads(text(r))["summary"]["nights_recorded"] == 1

    r = call("sleep_report", {"date": "yesterday"})
    assert r.is_error and "YYYY-MM-DD" in text(r)


def test_server_name():
    assert server.mcp.name == "Garmin Connector"
