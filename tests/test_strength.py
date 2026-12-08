import pytest

from garmin_connector.strength import ExerciseNotFound, build_workout, find_exercises, resolve_exercise


def test_resolve_is_case_insensitive():
    assert resolve_exercise("barbell back squat")["exercise"] == "BARBELL_BACK_SQUAT"


def test_unknown_exercise_suggests_names():
    with pytest.raises(ExerciseNotFound) as err:
        resolve_exercise("Bench Pres")
    assert err.value.suggestions


def test_find_matches_all_words():
    names = [e["name"] for e in find_exercises("dumbbell row")]
    assert names and all("dumbbell" in n.lower() and "row" in n.lower() for n in names)


def test_build_workout_steps():
    w = build_workout(
        {
            "name": "Test",
            "exercises": [
                {"exercise": "Barbell Bench Press", "sets": 4, "reps": 8, "weight_kg": 60, "rest_seconds": 120},
                {"exercise": "Plank", "sets": 3, "seconds": 45, "rest_seconds": 60},
            ],
        }
    ).to_dict()

    assert w["sportType"]["sportTypeKey"] == "strength_training"
    bench, plank = w["workoutSegments"][0]["workoutSteps"]

    assert bench["numberOfIterations"] == 4
    ex, rest = bench["workoutSteps"]
    assert (ex["category"], ex["exerciseName"]) == ("BENCH_PRESS", "BARBELL_BENCH_PRESS")
    assert ex["endCondition"]["conditionTypeKey"] == "reps" and ex["endConditionValue"] == 8
    assert ex["weightValue"] == 60  # workout steps take kg, not grams
    assert ex["weightUnit"]["unitKey"] == "kilogram"
    assert rest["stepType"]["stepTypeKey"] == "rest" and rest["endConditionValue"] == 120

    assert plank["workoutSteps"][0]["endCondition"]["conditionTypeKey"] == "time"

    orders = [bench["stepOrder"], *[s["stepOrder"] for s in bench["workoutSteps"]],
              plank["stepOrder"], *[s["stepOrder"] for s in plank["workoutSteps"]]]
    assert len(orders) == len(set(orders))


@pytest.mark.parametrize("bad", [{"exercise": "Plank", "sets": 3}, {"exercise": "Plank", "sets": 3, "reps": 5, "seconds": 30}])
def test_needs_exactly_one_of_reps_or_seconds(bad):
    with pytest.raises(ValueError):
        build_workout({"name": "x", "exercises": [bad]})


def _steps(spec):
    return build_workout({"name": "x", **spec}).to_dict()["workoutSegments"][0]["workoutSteps"]


def _all_orders(steps):
    for s in steps:
        yield s["stepOrder"]
        yield from _all_orders(s.get("workoutSteps") or [])


def test_warmup_and_cooldown():
    steps = _steps(
        {
            "warmup": {"seconds": 300, "note": "easy row"},
            "cooldown": {"note": "stretch"},
            "exercises": [{"exercise": "Push-up", "sets": 2, "reps": 10}],
        }
    )
    warm, main, cool = steps
    assert warm["stepType"]["stepTypeKey"] == "warmup" and warm["endConditionValue"] == 300
    assert warm["description"] == "easy row"
    assert cool["stepType"]["stepTypeKey"] == "cooldown"
    assert cool["endCondition"]["conditionTypeKey"] == "lap.button"
    assert main["numberOfIterations"] == 2
    assert list(_all_orders(steps)) == list(range(1, 6))


def test_per_set_weights_and_reps_are_spelled_out():
    steps = _steps(
        {"exercises": [{"exercise": "Barbell Back Squat", "reps_per_set": [8, 6, 4], "weight_kg_per_set": [60, 70, 80], "rest_seconds": 120}]}
    )
    work = [s for s in steps if s["stepType"]["stepTypeKey"] == "interval"]
    rests = [s for s in steps if s["stepType"]["stepTypeKey"] == "rest"]
    assert [s["endConditionValue"] for s in work] == [8, 6, 4]
    assert [s["weightValue"] for s in work] == [60, 70, 80]
    assert len(rests) == 3 and all(r["endConditionValue"] == 120 for r in rests)
    assert list(_all_orders(steps)) == list(range(1, 7))


def test_ramp_weights_with_fixed_reps():
    steps = _steps({"exercises": [{"exercise": "Barbell Bench Press", "sets": 3, "reps": 5, "weight_kg_per_set": [50, 55, 60]}]})
    work = [s for s in steps if s["stepType"]["stepTypeKey"] == "interval"]
    assert [(s["endConditionValue"], s["weightValue"]) for s in work] == [(5, 50), (5, 55), (5, 60)]


def test_per_set_length_must_match_sets():
    with pytest.raises(ValueError, match="sets is 4"):
        build_workout({"name": "x", "exercises": [{"exercise": "Push-up", "sets": 4, "reps_per_set": [10, 8]}]})


def test_superset_is_one_repeat_group():
    steps = _steps(
        {
            "exercises": [
                {"exercise": "Barbell Bench Press", "sets": 3, "reps": 5},
                {
                    "rounds": 3,
                    "rest_seconds": 60,
                    "exercises": [
                        {"exercise": "Pull-up", "reps": 8},
                        {"exercise": "Push-up", "reps": 15, "rest_seconds": 10},
                        {"exercise": "Plank", "seconds": 30, "weight_kg": 10},
                    ],
                },
            ]
        }
    )
    _, circuit = steps
    assert circuit["type"] == "RepeatGroupDTO" and circuit["numberOfIterations"] == 3
    kinds = [(s["stepType"]["stepTypeKey"], s["endConditionValue"]) for s in circuit["workoutSteps"]]
    assert kinds == [("interval", 8), ("interval", 15), ("rest", 10), ("interval", 30), ("rest", 60)]
    assert circuit["workoutSteps"][3]["weightValue"] == 10
    orders = list(_all_orders(steps))
    assert orders == sorted(orders) and len(set(orders)) == len(orders)


def test_circuit_needs_two_exercises():
    with pytest.raises(ValueError, match="at least two"):
        build_workout({"name": "x", "exercises": [{"rounds": 3, "exercises": [{"exercise": "Push-up", "reps": 5}]}]})


def test_estimated_duration_counts_everything():
    w = build_workout(
        {
            "name": "x",
            "warmup": {"seconds": 300},
            "exercises": [{"rounds": 2, "rest_seconds": 60, "exercises": [{"exercise": "Push-up", "reps": 10}, {"exercise": "Plank", "seconds": 30}]}],
        }
    )
    assert w.estimatedDurationInSecs == 300 + 2 * (40 + 30 + 60)


def test_resolve_ignores_spaces_and_hyphens():
    assert resolve_exercise("Pull Up")["name"] == "Pull-up"
