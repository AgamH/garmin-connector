import pytest

from garmin_connector.running import build_running_workout, pace_range


def steps_of(w):
    return w.to_dict()["workoutSegments"][0]["workoutSteps"]


def test_easy_run_hr_zone():
    w = build_running_workout({"name": "Easy", "steps": [{"minutes": 40, "hr_zone": 2}]})
    d = w.to_dict()
    assert d["sportType"]["sportTypeKey"] == "running"
    (step,) = steps_of(w)
    assert step["stepType"]["stepTypeKey"] == "interval"
    assert step["endCondition"]["conditionTypeKey"] == "time" and step["endConditionValue"] == 2400
    assert step["targetType"]["workoutTargetTypeKey"] == "heart.rate.zone" and step["zoneNumber"] == 2
    assert d["estimatedDurationInSecs"] == 2400


def test_intervals_with_warmup_cooldown_and_pace():
    w = build_running_workout(
        {
            "name": "6 x 800",
            "warmup": {"minutes": 15},
            "steps": [
                {"repeat": 6, "skip_last_rest": True, "steps": [
                    {"meters": 800, "pace": "4:00-3:50"},
                    {"type": "recover", "seconds": 90},
                ]},
            ],
            "cooldown": True,
        }
    )
    warm, rep, cool = steps_of(w)
    assert warm["stepType"]["stepTypeKey"] == "warmup" and warm["endConditionValue"] == 900
    assert cool["stepType"]["stepTypeKey"] == "cooldown" and cool["endCondition"]["conditionTypeKey"] == "lap.button"
    assert rep["type"] == "RepeatGroupDTO" and rep["numberOfIterations"] == 6 and rep["skipLastRestStep"] is True
    fast, rec = rep["workoutSteps"]
    assert fast["endCondition"]["conditionTypeKey"] == "distance" and fast["endConditionValue"] == 800
    assert fast["targetType"]["workoutTargetTypeKey"] == "pace.zone"
    # m/s, slower pace first: 1000/240 then 1000/230
    assert fast["targetValueOne"] == pytest.approx(1000 / 240)
    assert fast["targetValueTwo"] == pytest.approx(1000 / 230)
    assert rec["stepType"]["stepTypeKey"] == "recovery"
    # parents numbered before children, all unique
    assert [warm["stepOrder"], rep["stepOrder"], fast["stepOrder"], rec["stepOrder"], cool["stepOrder"]] == [1, 2, 3, 4, 5]


def test_pace_per_mile_and_single_pace_band():
    assert pace_range("8:00") == (475, 485)
    w = build_running_workout({"name": "x", "pace_unit": "mi", "steps": [{"km": 3, "pace": "8:00"}]})
    (step,) = steps_of(w)
    assert step["targetValueOne"] == pytest.approx(1609.344 / 485)
    assert step["endConditionValue"] == 3000


def test_hr_bpm_and_lap_button():
    (step,) = steps_of(build_running_workout({"name": "x", "steps": [{"hr_bpm": "150-160", "note": "hill"}]}))
    assert step["endCondition"]["conditionTypeKey"] == "lap.button"
    assert (step["targetValueOne"], step["targetValueTwo"]) == (150, 160)
    assert "zoneNumber" not in step and step["description"] == "hill"


def test_estimated_duration_uses_pace():
    w = build_running_workout({"name": "x", "steps": [{"km": 5, "pace": "5:00"}]})
    assert w.estimatedDurationInSecs == 1500


@pytest.mark.parametrize(
    "step, message",
    [
        ({"minutes": 10, "km": 2}, "not both"),
        ({"minutes": 10, "pace": "5:00", "hr_zone": 2}, "one target"),
        ({"minutes": 10, "pace": "fast"}, "minutes:seconds"),
        ({"minutes": 10, "hr_zone": 7}, "1 to 5"),
        ({"type": "sprint", "minutes": 1}, "step type"),
        ({"repeat": 3, "steps": []}, "own 'steps'"),
    ],
)
def test_bad_steps(step, message):
    with pytest.raises(ValueError, match=message):
        build_running_workout({"name": "x", "steps": [step]})


def test_needs_steps():
    with pytest.raises(ValueError):
        build_running_workout({"name": "x", "steps": []})
