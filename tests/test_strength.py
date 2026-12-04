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
    assert ex["weightValue"] == 60000  # Garmin stores grams
    assert rest["stepType"]["stepTypeKey"] == "rest" and rest["endConditionValue"] == 120

    assert plank["workoutSteps"][0]["endCondition"]["conditionTypeKey"] == "time"

    orders = [bench["stepOrder"], *[s["stepOrder"] for s in bench["workoutSteps"]],
              plank["stepOrder"], *[s["stepOrder"] for s in plank["workoutSteps"]]]
    assert len(orders) == len(set(orders))


@pytest.mark.parametrize("bad", [{"exercise": "Plank", "sets": 3}, {"exercise": "Plank", "sets": 3, "reps": 5, "seconds": 30}])
def test_needs_exactly_one_of_reps_or_seconds(bad):
    with pytest.raises(ValueError):
        build_workout({"name": "x", "exercises": [bad]})
