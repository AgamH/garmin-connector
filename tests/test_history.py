import json
from datetime import date

import anyio
import pytest
from mcp import Client

from garmin_connector import history, server


def ex_set(category, name, reps, grams, set_type="ACTIVE", duration=30.0):
    return {
        "exercises": [{"probability": 97.0, "category": category, "name": name}, {"probability": 2.0, "category": "CURL", "name": None}],
        "repetitionCount": reps,
        "weight": grams,
        "duration": duration,
        "setType": set_type,
    }


REST = {"exercises": [], "setType": "REST", "duration": 90.0, "repetitionCount": None, "weight": None}

SETS = {
    1: {"exerciseSets": [
        ex_set("BENCH_PRESS", "BARBELL_BENCH_PRESS", 8, 60000.0), REST,
        ex_set("BENCH_PRESS", "BARBELL_BENCH_PRESS", 8, 60000.0), REST,
        ex_set("PLANK", "PLANK", None, 0.0, duration=45.0),
    ]},
    2: {"exerciseSets": [
        ex_set("BENCH_PRESS", "BARBELL_BENCH_PRESS", 6, 65000.0), REST,
        ex_set("SQUAT", "BARBELL_BACK_SQUAT", 5, 100000.0),
    ]},
}

ACTIVITIES = [
    {"activityId": 2, "activityName": "Strength", "startTimeLocal": "2026-12-03 18:00:00", "duration": 3000.0,
     "totalSets": 2, "totalReps": 11, "activityType": {"typeKey": "strength_training"},
     "summarizedExerciseSets": [{"category": "BENCH_PRESS", "subCategory": "BARBELL_BENCH_PRESS", "reps": 6, "volume": 390000.0, "sets": 1}]},
    {"activityId": 1, "activityName": "Strength", "startTimeLocal": "2026-11-28 18:00:00", "duration": 2400.0,
     "totalSets": 3, "totalReps": 16, "activityType": {"typeKey": "strength_training"}},
    {"activityId": 8, "activityName": "Elliptical", "startTimeLocal": "2026-12-02 07:00:00", "activityType": {"typeKey": "elliptical"}},
    {"activityId": 9, "activityName": "Run", "startTimeLocal": "2026-12-01 07:00:00", "activityType": {"typeKey": "running"}},
]


class FakeGarmin:
    def __init__(self):
        self.asked = []

    def get_activities_by_date(self, start, end, activitytype):
        self.asked.append((start, end, activitytype))
        return ACTIVITIES

    def get_activity_exercise_sets(self, activity_id):
        return SETS.get(int(activity_id), {"exerciseSets": []})


def test_exercise_names_map_to_catalog():
    assert history.exercise_name("BENCH_PRESS", "BARBELL_BENCH_PRESS") == "Barbell Bench Press"
    assert history.exercise_name("BENCH_PRESS", None) == "Bench Press"
    assert history.exercise_name("MADE_UP", "SOME_THING") == "Some Thing"
    assert history.exercise_name(None, None) == "Unknown Exercise"


def test_weights_are_grams_and_zero_is_bodyweight():
    assert history.weight_kg(62500.0) == 62.5
    assert history.weight_kg(0) is None
    assert history.weight_kg(None) is None


def test_parse_sets_groups_and_skips_rest():
    groups = history.parse_sets(SETS[1])
    assert [g["exercise"] for g in groups] == ["Barbell Bench Press", "Plank"]
    bench = groups[0]
    assert bench["set_count"] == 2 and bench["top_weight_kg"] == 60 and bench["volume_kg"] == 960
    assert bench["best_e1rm_kg"] == 76.0  # 60 * (1 + 8/30)
    assert groups[1]["sets"] == [{"reps": None, "weight_kg": None, "seconds": 45}]


def test_exercise_history_tracks_progress_oldest_first():
    api = FakeGarmin()
    out = history.exercise_history(api, "bench", days=30, max_activities=10, today=date(2026, 12, 4))
    assert api.asked == [("2026-11-04", "2026-12-04", "fitness_equipment")]
    assert out["activities_checked"] == 2  # the run and elliptical are ignored
    [bench] = out["exercises"]
    assert [s["date"] for s in bench["sessions"]] == ["2026-11-28", "2026-12-03"]
    assert bench["sessions"][1]["sets"] == ["6 x 65 kg"]
    assert bench["heaviest_kg"] == 65
    assert bench["e1rm_change_kg"] == 2.0  # 76.0 -> 78.0


def test_summarize_activity():
    s = history.summarize_activity(ACTIVITIES[0])
    assert s["date"] == "2026-12-03" and s["minutes"] == 50
    assert s["exercises"][0] == {"exercise": "Barbell Bench Press", "sets": 1, "reps": 6, "volume_kg": 390.0}


@pytest.fixture
def fake(monkeypatch):
    f = FakeGarmin()
    monkeypatch.setattr(server.clients, "_clients", {"default": f})
    return f


def call(name, args):
    async def go():
        async with Client(server.mcp) as c:
            return await c.call_tool(name, args)

    return anyio.run(go)


def text(result):
    return "".join(getattr(c, "text", "") for c in result.content)


def test_history_tools_over_mcp(fake):
    r = call("list_strength_activities", {"days": 14})
    assert not r.is_error, text(r)
    assert [a["activity_id"] for a in r.structured_content["result"]] == [2, 1]

    r = call("get_strength_activity", {"activity_id": 2})
    assert not r.is_error, text(r)
    assert json.loads(text(r))["exercises"][1]["exercise"] == "Barbell Back Squat"

    r = call("exercise_history", {})
    names = {e["exercise"] for e in json.loads(text(r))["exercises"]}
    assert names == {"Barbell Bench Press", "Plank", "Barbell Back Squat"}


def test_empty_activity_is_a_clear_error(fake):
    r = call("get_strength_activity", {"activity_id": 5})
    assert r.is_error and "No exercise sets" in text(r)
