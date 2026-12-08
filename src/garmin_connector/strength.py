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

Richer options (all optional):

- ``warmup`` / ``cooldown``: ``{"seconds": 300, "note": "easy row"}``. Leave
  out ``seconds`` to end the step with the watch's lap button instead.
- Per-set values for pyramids and ramps: ``reps_per_set: [12, 10, 8]`` and/or
  ``weight_kg_per_set: [40, 50, 60]`` (``sets`` then defaults to their length).
- Supersets and circuits: an item with ``rounds`` and its own ``exercises``
  list. Each round runs the exercises back to back (``rest_seconds`` after an
  exercise, default 0), then rests ``rest_seconds`` (default 90) before the
  next round::

      {"rounds": 3, "rest_seconds": 90, "exercises": [
          {"exercise": "Pull-up", "reps": 8},
          {"exercise": "Push-up", "reps": 15},
      ]}

Exercise names must come from Garmin's catalog (see ``find_exercises``),
otherwise the watch can't show or track them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from garminconnect import exercises as catalog
from garminconnect.workout import (
    ConditionType,
    ExecutableStep,
    RepeatGroup,
    StepType,
    StrengthWorkout,
    WorkoutSegment,
    create_repeat_group,
    create_strength_exercise_step,
    create_strength_rest_step,
    create_strength_timed_step,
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


def _squash(name: str) -> str:
    """Lowercase letters and digits only, so "Pull Up" matches "Pull-up"."""
    return "".join(c for c in name.lower() if c.isalnum())


def resolve_exercise(name: str) -> dict[str, str]:
    """Return the catalog entry for an exercise name, ignoring case."""
    entry = catalog.resolve(name)
    if entry:
        return entry
    key = _squash(name)
    for e in catalog.EXERCISES:
        if _squash(e["name"]) == key:
            return e
    raise ExerciseNotFound(name, [e["name"] for e in find_exercises(name, limit=5)])


def _opt(d: dict[str, Any], key: str, cast):
    return cast(d[key]) if d.get(key) is not None else None


def _opt_list(d: dict[str, Any], key: str, cast) -> list | None:
    v = d.get(key)
    return [cast(x) for x in v] if v else None


@dataclass
class ExerciseBlock:
    """One exercise done for all its sets before moving on."""

    exercise: str
    sets: int
    rest_seconds: float = 90
    reps: int | None = None
    seconds: float | None = None
    weight_kg: float | None = None
    note: str | None = None
    reps_per_set: list[int] | None = None
    weight_kg_per_set: list[float] | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ExerciseBlock:
        name = d["exercise"]
        reps_per_set = _opt_list(d, "reps_per_set", int)
        weight_kg_per_set = _opt_list(d, "weight_kg_per_set", float)
        lists = [x for x in (reps_per_set, weight_kg_per_set) if x]
        sets = d.get("sets")
        sets = int(sets) if sets is not None else (len(lists[0]) if lists else 1)
        block = cls(
            exercise=name,
            sets=sets,
            rest_seconds=float(d["rest_seconds"]) if d.get("rest_seconds") is not None else 90,
            reps=_opt(d, "reps", int),
            seconds=_opt(d, "seconds", float),
            weight_kg=_opt(d, "weight_kg", float),
            note=d.get("note"),
            reps_per_set=reps_per_set,
            weight_kg_per_set=weight_kg_per_set,
        )
        if block.sets < 1:
            raise ValueError(f"{name}: sets must be at least 1")
        if block.reps is not None and block.reps_per_set:
            raise ValueError(f"{name}: give 'reps' or 'reps_per_set', not both")
        if block.weight_kg is not None and block.weight_kg_per_set:
            raise ValueError(f"{name}: give 'weight_kg' or 'weight_kg_per_set', not both")
        has_reps = block.reps is not None or bool(block.reps_per_set)
        if has_reps == (block.seconds is not None):
            raise ValueError(f"{name}: give exactly one of 'reps' (or 'reps_per_set') or 'seconds'")
        for label, values in (("reps_per_set", reps_per_set), ("weight_kg_per_set", weight_kg_per_set)):
            if values and len(values) != block.sets:
                raise ValueError(f"{name}: {label} has {len(values)} values but sets is {block.sets}")
        return block

    def reps_for(self, i: int) -> int | None:
        return self.reps_per_set[i] if self.reps_per_set else self.reps

    def weight_for(self, i: int) -> float | None:
        return self.weight_kg_per_set[i] if self.weight_kg_per_set else self.weight_kg

    @property
    def varies(self) -> bool:
        return bool(self.reps_per_set or self.weight_kg_per_set)

    def estimated_seconds(self) -> float:
        total = 0.0
        for i in range(self.sets):
            reps = self.reps_for(i)
            work = self.seconds if self.seconds is not None else (reps or 0) * _SECONDS_PER_REP
            total += work + self.rest_seconds
        return total


@dataclass
class CircuitExercise:
    exercise: str
    reps: int | None = None
    seconds: float | None = None
    weight_kg: float | None = None
    rest_seconds: float = 0
    note: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> CircuitExercise:
        ex = cls(
            exercise=d["exercise"],
            reps=_opt(d, "reps", int),
            seconds=_opt(d, "seconds", float),
            weight_kg=_opt(d, "weight_kg", float),
            rest_seconds=float(d.get("rest_seconds") or 0),
            note=d.get("note"),
        )
        if (ex.reps is None) == (ex.seconds is None):
            raise ValueError(f"{ex.exercise}: give exactly one of 'reps' or 'seconds'")
        return ex

    def estimated_seconds(self) -> float:
        work = self.seconds if self.seconds is not None else (self.reps or 0) * _SECONDS_PER_REP
        return work + self.rest_seconds


@dataclass
class CircuitBlock:
    """A superset or circuit: exercises back to back, repeated for ``rounds``."""

    rounds: int
    exercises: list[CircuitExercise]
    rest_seconds: float = 90
    name: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> CircuitBlock:
        exercises = [CircuitExercise.from_dict(e) for e in d.get("exercises") or []]
        if len(exercises) < 2:
            raise ValueError("A superset or circuit needs at least two exercises")
        block = cls(
            rounds=int(d.get("rounds", 1)),
            exercises=exercises,
            rest_seconds=float(d["rest_seconds"]) if d.get("rest_seconds") is not None else 90,
            name=d.get("name"),
        )
        if block.rounds < 1:
            raise ValueError("rounds must be at least 1")
        return block

    def estimated_seconds(self) -> float:
        return self.rounds * (sum(e.estimated_seconds() for e in self.exercises) + self.rest_seconds)


@dataclass
class Phase:
    """A warm-up or cool-down step: timed, or ended with the lap button."""

    seconds: float | None = None
    note: str | None = None

    @classmethod
    def from_value(cls, v: Any) -> Phase | None:
        if v is None or v is False:
            return None
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return cls(seconds=float(v))
        if isinstance(v, dict):
            return cls(seconds=_opt(v, "seconds", float), note=v.get("note"))
        if v is True:
            return cls()
        raise ValueError("warmup/cooldown must be an object like {'seconds': 300, 'note': '...'}")

    def estimated_seconds(self) -> float:
        return self.seconds if self.seconds is not None else 300


def parse_block(d: dict[str, Any]) -> ExerciseBlock | CircuitBlock:
    if d.get("rounds") is not None or (d.get("exercises") and "exercise" not in d):
        return CircuitBlock.from_dict(d)
    return ExerciseBlock.from_dict(d)


class _Steps:
    """Hands out step orders in the order Garmin lists steps (parents first)."""

    def __init__(self):
        self.order = 0

    def next(self) -> int:
        self.order += 1
        return self.order

    def phase(self, phase: Phase, step_type: int, key: str, display: int) -> ExecutableStep:
        if phase.seconds is not None:
            end = {"conditionTypeId": ConditionType.TIME, "conditionTypeKey": "time", "displayOrder": 2, "displayable": True}
            value = phase.seconds
        else:
            end = {"conditionTypeId": ConditionType.LAP_BUTTON, "conditionTypeKey": "lap.button", "displayOrder": 1, "displayable": True}
            value = None
        return ExecutableStep(
            stepOrder=self.next(),
            stepType={"stepTypeId": step_type, "stepTypeKey": key, "displayOrder": display},
            endCondition=end,
            endConditionValue=value,
            targetType={"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target", "displayOrder": 1},
            description=phase.note,
        )

    def exercise(self, name: str, reps: int | None, seconds: float | None, weight_kg: float | None, note: str | None) -> ExecutableStep:
        entry = resolve_exercise(name)
        common = dict(exercise_name=entry["exercise"], weight_kg=weight_kg, description=note)
        if reps is not None:
            step = create_strength_exercise_step(entry["category"], self.next(), reps, **common)
        else:
            step = create_strength_timed_step(entry["category"], self.next(), seconds, **common)
        if weight_kg is not None:
            # Workout steps take weightValue in kg (with the kilogram unit).
            # garminconnect 0.3.21 multiplied by 1000 (grams, as in recorded
            # activities), so the watch showed no usable weight. Set it here so
            # the library version can't change it.
            step.weightValue = float(weight_kg)
        return step

    def rest(self, seconds: float) -> ExecutableStep:
        return create_strength_rest_step(seconds, self.next())

    def group(self, iterations: int, fill) -> RepeatGroup:
        order = self.next()
        return create_repeat_group(iterations, fill(), order)

    def block(self, b: ExerciseBlock | CircuitBlock) -> list[ExecutableStep | RepeatGroup]:
        if isinstance(b, CircuitBlock):
            def round_steps():
                steps = []
                for e in b.exercises:
                    steps.append(self.exercise(e.exercise, e.reps, e.seconds, e.weight_kg, e.note))
                    if e.rest_seconds:
                        steps.append(self.rest(e.rest_seconds))
                if b.rest_seconds:
                    steps.append(self.rest(b.rest_seconds))
                return steps

            return [self.group(b.rounds, round_steps)]

        def one_set(i: int):
            steps = [self.exercise(b.exercise, b.reps_for(i), b.seconds, b.weight_for(i), b.note)]
            if b.rest_seconds:
                steps.append(self.rest(b.rest_seconds))
            return steps

        if not b.varies:
            return [self.group(b.sets, lambda: one_set(0))]
        # Different reps or weight each set: spell every set out.
        steps: list[ExecutableStep | RepeatGroup] = []
        for i in range(b.sets):
            steps.extend(one_set(i))
        return steps


def build_workout(spec: dict[str, Any]) -> StrengthWorkout:
    """Turn a workout description into a Garmin StrengthWorkout."""
    blocks = [parse_block(e) for e in spec.get("exercises") or []]
    if not blocks:
        raise ValueError("A workout needs at least one exercise")
    warmup = Phase.from_value(spec.get("warmup"))
    cooldown = Phase.from_value(spec.get("cooldown"))

    s = _Steps()
    steps: list[ExecutableStep | RepeatGroup] = []
    if warmup:
        steps.append(s.phase(warmup, StepType.WARMUP, "warmup", 1))
    for b in blocks:
        steps.extend(s.block(b))
    if cooldown:
        steps.append(s.phase(cooldown, StepType.COOLDOWN, "cooldown", 2))

    seconds = sum(b.estimated_seconds() for b in blocks)
    seconds += sum(p.estimated_seconds() for p in (warmup, cooldown) if p)
    return StrengthWorkout(
        workoutName=spec["name"],
        description=spec.get("description"),
        estimatedDurationInSecs=int(seconds),
        workoutSegments=[
            WorkoutSegment(segmentOrder=1, sportType=STRENGTH_SPORT, workoutSteps=steps)
        ],
    )
