"""Build Garmin strength workouts from a simple description.

A workout is described as plain data, which is what Claude will send later:

    {
      "name": "Upper body A",
      "description": "Optional note",
      "exercises": [
        {"exercise": "Barbell Bench Press", "sets": 4, "reps": 8, "weight_kg": 60, "rest_seconds": 120},
        {"exercise": "Plank", "sets": 3, "seconds": 45, "rest_seconds": 60},
      ],
    }

Exercise names must come from Garmin's catalog (see ``find_exercises``),
otherwise the watch can't show or track them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from garminconnect import exercises as catalog
from garminconnect.workout import (
    StrengthWorkout,
    WorkoutSegment,
    create_strength_set,
    create_strength_timed_set,
)

STRENGTH_SPORT = {"sportTypeId": 5, "sportTypeKey": "strength_training", "displayOrder": 5}

# Rough time per rep, used only for Garmin's "estimated duration" field.
_SECONDS_PER_REP = 4


class ExerciseNotFound(ValueError):
    """Raised when an exercise name isn't in Garmin's catalog."""

    def __init__(self, name: str, suggestions: list[str]):
        self.name = name
        self.suggestions = suggestions
        hint = f" Did you mean: {', '.join(suggestions)}?" if suggestions else ""
        super().__init__(f"'{name}' isn't a Garmin exercise.{hint}")


def find_exercises(term: str, limit: int = 20) -> list[dict[str, str]]:
    """Search Garmin's exercise catalog by name (case-insensitive).

    Every word in ``term`` must appear in the name, so "row dumbbell" finds
    "Dumbbell Row".
    """
    words = term.lower().split()
    hits = [e for e in catalog.EXERCISES if all(w in e["name"].lower() for w in words)]
    hits.sort(key=lambda e: (len(e["name"]), e["name"]))
    return hits[:limit]


def resolve_exercise(name: str) -> dict[str, str]:
    """Return the catalog entry for an exercise name, ignoring case."""
    entry = catalog.resolve(name)
    if entry:
        return entry
    lowered = name.strip().lower()
    for e in catalog.EXERCISES:
        if e["name"].lower() == lowered:
            return e
    raise ExerciseNotFound(name, [e["name"] for e in find_exercises(name, limit=5)])


@dataclass
class ExerciseBlock:
    exercise: str
    sets: int
    rest_seconds: float = 90
    reps: int | None = None
    seconds: float | None = None
    weight_kg: float | None = None
    note: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ExerciseBlock:
        block = cls(
            exercise=d["exercise"],
            sets=int(d.get("sets", 1)),
            rest_seconds=float(d.get("rest_seconds", 90)),
            reps=int(d["reps"]) if d.get("reps") is not None else None,
            seconds=float(d["seconds"]) if d.get("seconds") is not None else None,
            weight_kg=float(d["weight_kg"]) if d.get("weight_kg") is not None else None,
            note=d.get("note"),
        )
        if (block.reps is None) == (block.seconds is None):
            raise ValueError(f"{block.exercise}: give exactly one of 'reps' or 'seconds'")
        if block.sets < 1:
            raise ValueError(f"{block.exercise}: sets must be at least 1")
        return block

    def estimated_seconds(self) -> float:
        work = self.seconds if self.seconds is not None else (self.reps or 0) * _SECONDS_PER_REP
        return self.sets * (work + self.rest_seconds)


def build_workout(spec: dict[str, Any]) -> StrengthWorkout:
    """Turn a workout description into a Garmin StrengthWorkout."""
    blocks = [ExerciseBlock.from_dict(e) for e in spec.get("exercises", [])]
    if not blocks:
        raise ValueError("A workout needs at least one exercise")

    steps = []
    order = 1
    for b in blocks:
        entry = resolve_exercise(b.exercise)
        common = dict(
            category=entry["category"],
            step_order=order,
            sets=b.sets,
            rest_seconds=b.rest_seconds,
            exercise_name=entry["exercise"],
            weight_kg=b.weight_kg,
            description=b.note,
        )
        if b.reps is not None:
            steps.append(create_strength_set(reps=b.reps, **common))
        else:
            steps.append(create_strength_timed_set(duration_seconds=b.seconds, **common))
        order += 3  # each block uses three step numbers (group, exercise, rest)

    return StrengthWorkout(
        workoutName=spec["name"],
        description=spec.get("description"),
        estimatedDurationInSecs=int(sum(b.estimated_seconds() for b in blocks)),
        workoutSegments=[
            WorkoutSegment(segmentOrder=1, sportType=STRENGTH_SPORT, workoutSteps=steps)
        ],
    )
