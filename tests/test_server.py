import json

import anyio
import pytest

from mcp import Client

from garmin_connector import server


class FakeGarmin:
    def __init__(self):
        self.uploaded = []
        self.scheduled = []
        self.pushed = []

    def upload_strength_workout(self, workout):
        self.uploaded.append(workout.to_dict())
        return {"workoutId": 111}

    def upload_running_workout(self, workout):
        self.uploaded.append(workout.to_dict())
        return {"workoutId": 222}

    def schedule_workout(self, workout_id, date):
        self.scheduled.append((workout_id, date))

    def get_device_last_used(self):
        return {"userDeviceId": 999, "lastUsedDeviceName": "Forerunner 965"}

    def push_workout_to_device(self, workout_id, device_id):
        self.pushed.append((workout_id, device_id))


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


def test_lists_tools():
    async def go():
        async with Client(server.mcp) as c:
            return {t.name for t in (await c.list_tools()).tools}

    names = anyio.run(go)
    assert {"find_exercises", "create_strength_workout", "send_workout_to_watch", "create_running_workout", "create_running_plan"} <= names


def test_find_exercises():
    r = call("find_exercises", {"query": "romanian deadlift"})
    assert "Romanian Deadlift" in text(r)


def test_create_uploads_schedules_and_sends(fake):
    r = call(
        "create_strength_workout",
        {
            "name": "Legs",
            "date": "2026-12-06",
            "exercises": [
                {"exercise": "Barbell Back Squat", "sets": 3, "reps": 5, "weight_kg": 80},
                {"exercise": "Plank", "sets": 2, "seconds": 60},
            ],
        },
    )
    assert not r.is_error, text(r)
    out = json.loads(text(r))
    assert out["workout_id"] == 111 and out["sent_to"] == "Forerunner 965"
    assert fake.scheduled == [(111, "2026-12-06")]
    assert fake.pushed == [(111, 999)]
    assert fake.uploaded[0]["workoutName"] == "Legs"


def test_unknown_exercise_is_a_helpful_error(fake):
    r = call("create_strength_workout", {"name": "x", "exercises": [{"exercise": "Bench Pres", "sets": 3, "reps": 5}]})
    assert r.is_error
    assert "find_exercises" in text(r)
    assert fake.uploaded == []


def test_garmin_failure_is_readable(fake, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("device offline")

    monkeypatch.setattr(fake, "push_workout_to_device", boom)
    r = call("send_workout_to_watch", {"workout_id": 5})
    assert r.is_error and "device offline" in text(r)


def test_create_with_superset_warmup_and_pyramid(fake):
    r = call(
        "create_strength_workout",
        {
            "name": "Upper",
            "warmup": {"seconds": 300, "note": "rower"},
            "exercises": [
                {"exercise": "Barbell Bench Press", "reps_per_set": [10, 8, 6], "weight_kg_per_set": [50, 55, 60]},
                {"rounds": 3, "exercises": [{"exercise": "Pull-up", "reps": 8}, {"exercise": "Push-up", "reps": 15}]},
            ],
            "send_to_watch": False,
        },
    )
    assert not r.is_error, text(r)
    steps = fake.uploaded[0]["workoutSegments"][0]["workoutSteps"]
    assert steps[0]["stepType"]["stepTypeKey"] == "warmup"
    assert steps[-1]["type"] == "RepeatGroupDTO" and steps[-1]["numberOfIterations"] == 3
    assert fake.pushed == []


def test_plan_creates_and_schedules_each_day(fake):
    day = {"exercises": [{"exercise": "Push-up", "sets": 3, "reps": 10}]}
    r = call(
        "create_strength_plan",
        {"workouts": [{"name": "Mon", "date": "2026-12-07", **day}, {"name": "Thu", "date": "2026-12-10", **day}]},
    )
    assert not r.is_error, text(r)
    out = json.loads(text(r))
    assert [w["scheduled_for"] for w in out["workouts"]] == ["2026-12-07", "2026-12-10"]
    assert fake.scheduled == [(111, "2026-12-07"), (111, "2026-12-10")]
    assert len(fake.uploaded) == 2 and len(fake.pushed) == 2


def test_plan_checks_everything_before_uploading(fake):
    r = call(
        "create_strength_plan",
        {
            "workouts": [
                {"name": "Mon", "date": "2026-12-07", "exercises": [{"exercise": "Push-up", "sets": 3, "reps": 10}]},
                {"name": "Thu", "date": "2026-12-10", "exercises": [{"exercise": "Bench Pres", "sets": 3, "reps": 10}]},
            ]
        },
    )
    assert r.is_error and "Thu" in text(r)
    assert fake.uploaded == []


def test_create_running_workout(fake):
    r = call(
        "create_running_workout",
        {
            "name": "Intervals",
            "date": "2026-12-08",
            "warmup": {"minutes": 15, "hr_zone": 2},
            "steps": [{"repeat": 5, "steps": [{"meters": 1000, "pace": "4:10-4:20"}, {"type": "recover", "minutes": 2}]}],
            "cooldown": {},
        },
    )
    assert not r.is_error, text(r)
    out = json.loads(text(r))
    assert out["workout_id"] == 222 and out["sent_to"] == "Forerunner 965"
    assert fake.scheduled == [(222, "2026-12-08")] and fake.pushed == [(222, 999)]
    w = fake.uploaded[0]
    assert w["sportType"]["sportTypeKey"] == "running"
    warm, rep, cool = w["workoutSegments"][0]["workoutSteps"]
    assert warm["zoneNumber"] == 2 and rep["numberOfIterations"] == 5
    assert cool["endCondition"]["conditionTypeKey"] == "lap.button"


def test_bad_run_is_a_readable_error(fake):
    r = call("create_running_workout", {"name": "Tempo", "steps": [{"km": 5, "pace": "quick"}]})
    assert r.is_error and "Tempo" in text(r) and "4:30" in text(r)
    assert fake.uploaded == []


def test_running_plan(fake):
    r = call(
        "create_running_plan",
        {
            "runs": [
                {"name": "Easy", "date": "2026-12-07", "steps": [{"minutes": 40, "hr_zone": 2}]},
                {"name": "Long", "date": "2026-12-12", "steps": [{"km": 16, "pace": "5:40-6:00"}]},
            ],
            "send_to_watch": False,
        },
    )
    assert not r.is_error, text(r)
    assert fake.scheduled == [(222, "2026-12-07"), (222, "2026-12-12")]
    assert len(fake.uploaded) == 2 and fake.pushed == []
