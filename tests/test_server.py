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
    assert {"find_exercises", "create_strength_workout", "send_workout_to_watch"} <= names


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
