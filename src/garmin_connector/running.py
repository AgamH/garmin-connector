"""Build Garmin running workouts from a simple description.

A run is a list of steps, plus optional warm-up and cool-down::

    {
      "name": "6 x 800 m",
      "warmup": {"minutes": 15, "hr_zone": 2},
      "steps": [
        {"repeat": 6, "steps": [
            {"meters": 800, "pace": "3:50-4:00"},
            {"type": "recover", "seconds": 90},
        ]},
      ],
      "cooldown": {"minutes": 10},
    }

Each step ends after ``seconds`` / ``minutes``, ``meters`` / ``km``, or (with
none of those) when the runner presses the lap button. It can have one target:

- ``pace``: "4:30" (a 10 second band around it) or "4:25-4:35", per km by
  default or per mile with the workout's ``pace_unit: "mi"``.
- ``hr_zone``: 1 to 5, the user's own Garmin heart-rate zones.
- ``hr_bpm``: "150-160" (or a single number, a 10 bpm band around it).

Step ``type`` is "run" (default), "recover", "rest", "warmup", "cooldown" or
"other". A ``repeat`` item repeats its own ``steps``; Garmin also allows a
repeat inside a repeat. Everything here is plain data, so it is tested without
a Garmin account.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from garminconnect.workout import (
    ConditionType,
    ExecutableStep,
    RepeatGroup,
    RunningWorkout,
    StepType,
    TargetType,
    WorkoutSegment,
    create_repeat_group,
)

RUNNING_SPORT = {"sportTypeId": 1, "sportTypeKey": "running", "displayOrder": 1}

STEP_TYPES = {
    "warmup": (StepType.WARMUP, 1),
    "cooldown": (StepType.COOLDOWN, 2),
    "run": (StepType.INTERVAL, 3),
    "interval": (StepType.INTERVAL, 3),
    "recover": (StepType.RECOVERY, 4),
    "recovery": (StepType.RECOVERY, 4),
    "rest": (StepType.REST, 5),
    "other": (StepType.OTHER, 7),
}
# Garmin's key for each step type id.
_TYPE_KEYS = {StepType.WARMUP: "warmup", StepType.COOLDOWN: "cooldown", StepType.INTERVAL: "interval",
              StepType.RECOVERY: "recovery", StepType.REST: "rest", StepType.OTHER: "other"}

UNIT_METERS = {"km": 1000.0, "mi": 1609.344}

# Pace assumed for the estimated duration of distance steps without a pace target (6:00/km).
_DEFAULT_SPEED = 1000 / 360
_LAP_BUTTON_GUESS = 300
_PACE_BAND = 5  # seconds either side of a single pace
_HR_BAND = 5  # bpm either side of a single heart rate


def parse_pace(text: str) -> float:
    """'4:30' -> 270 seconds."""
    m = re.fullmatch(r"\s*(\d{1,2}):([0-5]\d)\s*", str(text))
    if not m:
        raise ValueError(f"pace '{text}' should look like '4:30' (minutes:seconds)")
    seconds = int(m.group(1)) * 60 + int(m.group(2))
    if not 120 <= seconds <= 1200:
        raise ValueError(f"pace '{text}' is outside 2:00 to 20:00")
    return seconds


def _split_range(value: Any) -> list[str]:
    parts = [p for p in re.split(r"\s*(?:-|–|to)\s*", str(value).strip()) if p]
    if not 1 <= len(parts) <= 2:
        raise ValueError(f"'{value}' should be one value or a range like 'a-b'")
    return parts


def pace_range(value: Any) -> tuple[float, float]:
    """Seconds per unit, (fast, slow). A single pace gets a small band."""
    parts = [parse_pace(p) for p in _split_range(value)]
    if len(parts) == 1:
        return parts[0] - _PACE_BAND, parts[0] + _PACE_BAND
    return min(parts), max(parts)


def bpm_range(value: Any) -> tuple[float, float]:
    try:
        parts = [float(p) for p in _split_range(value)]
    except ValueError as err:
        raise ValueError(f"heart rate '{value}' should be bpm like '150-160'") from err
    if len(parts) == 1:
        parts = [parts[0] - _HR_BAND, parts[0] + _HR_BAND]
    low, high = min(parts), max(parts)
    if low < 60 or high > 230:
        raise ValueError(f"heart rate '{value}' is outside 60 to 230 bpm")
    return low, high


def _num(d: dict[str, Any], key: str) -> float | None:
    v = d.get(key)
    if v is None:
        return None
    v = float(v)
    if v <= 0:
        raise ValueError(f"'{key}' must be more than 0")
    return v


@dataclass
class RunStep:
    kind: str = "run"
    seconds: float | None = None
    meters: float | None = None
    pace: tuple[float, float] | None = None  # seconds per unit, fast then slow
    hr_zone: int | None = None
    hr_bpm: tuple[float, float] | None = None
    note: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any], default_kind: str = "run") -> RunStep:
        kind = (d.get("type") or default_kind).lower()
        if kind not in STEP_TYPES:
            raise ValueError(f"step type '{kind}' should be one of: run, recover, rest, warmup, cooldown, other")
        seconds, minutes = _num(d, "seconds"), _num(d, "minutes")
        meters, km = _num(d, "meters"), _num(d, "km")
        if seconds is not None and minutes is not None:
            raise ValueError("give 'seconds' or 'minutes', not both")
        if meters is not None and km is not None:
            raise ValueError("give 'meters' or 'km', not both")
        seconds = seconds if seconds is not None else (minutes * 60 if minutes is not None else None)
        meters = meters if meters is not None else (km * 1000 if km is not None else None)
        if seconds is not None and meters is not None:
            raise ValueError("a step ends after a time or a distance, not both")

        hr_zone = d.get("hr_zone")
        hr_zone = int(hr_zone) if hr_zone is not None else None
        if hr_zone is not None and not 1 <= hr_zone <= 5:
            raise ValueError("hr_zone must be 1 to 5")
        step = cls(
            kind=kind,
            seconds=seconds,
            meters=meters,
            pace=pace_range(d["pace"]) if d.get("pace") else None,
            hr_zone=hr_zone,
            hr_bpm=bpm_range(d["hr_bpm"]) if d.get("hr_bpm") else None,
            note=d.get("note"),
        )
        if sum(x is not None for x in (step.pace, step.hr_zone, step.hr_bpm)) > 1:
            raise ValueError("a step has at most one target: 'pace', 'hr_zone' or 'hr_bpm'")
        return step

    def estimated_seconds(self, unit_m: float) -> float:
        if self.seconds is not None:
            return self.seconds
        if self.meters is not None:
            speed = unit_m / (sum(self.pace) / 2) if self.pace else _DEFAULT_SPEED
            return self.meters / speed
        return _LAP_BUTTON_GUESS


@dataclass
class Repeat:
    times: int
    steps: list[RunStep | Repeat] = field(default_factory=list)
    skip_last_rest: bool = False

    @classmethod
    def from_dict(cls, d: dict[str, Any], depth: int = 0) -> Repeat:
        if depth >= 2:
            raise ValueError("repeats can only be nested one level deep")
        times = int(d["repeat"])
        if not 1 <= times <= 99:
            raise ValueError("repeat must be 1 to 99")
        steps = [parse_step(s, depth + 1) for s in d.get("steps") or []]
        if not steps:
            raise ValueError("a repeat needs its own 'steps'")
        return cls(times=times, steps=steps, skip_last_rest=bool(d.get("skip_last_rest")))

    def estimated_seconds(self, unit_m: float) -> float:
        one = sum(s.estimated_seconds(unit_m) for s in self.steps)
        total = self.times * one
        last = self.steps[-1]
        if self.skip_last_rest and isinstance(last, RunStep) and last.kind in ("recover", "recovery", "rest"):
            total -= last.estimated_seconds(unit_m)
        return total


def parse_step(d: dict[str, Any], depth: int = 0) -> RunStep | Repeat:
    if d.get("repeat") is not None:
        return Repeat.from_dict(d, depth)
    return RunStep.from_dict(d)


def parse_phase(v: Any, kind: str) -> RunStep | None:
    """Warm-up / cool-down: a number of minutes, True (lap button) or a step."""
    if v is None or v is False:
        return None
    if v is True:
        return RunStep(kind=kind)
    if isinstance(v, (int, float)):
        return RunStep(kind=kind, seconds=float(v) * 60)
    if isinstance(v, dict):
        return RunStep.from_dict({**v, "type": kind})
    raise ValueError(f"{kind} must be minutes or a step like {{'minutes': 10, 'hr_zone': 2}}")


class _Builder:
    def __init__(self, unit_m: float):
        self.unit_m = unit_m
        self.order = 0

    def next(self) -> int:
        self.order += 1
        return self.order

    def step(self, s: RunStep) -> ExecutableStep:
        type_id, display = STEP_TYPES[s.kind]
        if s.seconds is not None:
            end = {"conditionTypeId": ConditionType.TIME, "conditionTypeKey": "time", "displayOrder": 2, "displayable": True}
            value = s.seconds
        elif s.meters is not None:
            end = {"conditionTypeId": ConditionType.DISTANCE, "conditionTypeKey": "distance", "displayOrder": 3, "displayable": True}
            value = s.meters
        else:
            end = {"conditionTypeId": ConditionType.LAP_BUTTON, "conditionTypeKey": "lap.button", "displayOrder": 1, "displayable": True}
            value = None

        target = {"workoutTargetTypeId": TargetType.NO_TARGET, "workoutTargetTypeKey": "no.target", "displayOrder": 1}
        one = two = zone = None
        if s.pace:
            fast, slow = s.pace
            target = {"workoutTargetTypeId": TargetType.PACE_ZONE, "workoutTargetTypeKey": "pace.zone", "displayOrder": 6}
            # Garmin stores pace as speed in m/s, slower (smaller) value first.
            one, two = self.unit_m / slow, self.unit_m / fast
        elif s.hr_zone is not None:
            target = {"workoutTargetTypeId": TargetType.HEART_RATE_ZONE, "workoutTargetTypeKey": "heart.rate.zone", "displayOrder": 4}
            zone = s.hr_zone
        elif s.hr_bpm:
            target = {"workoutTargetTypeId": TargetType.HEART_RATE_ZONE, "workoutTargetTypeKey": "heart.rate.zone", "displayOrder": 4}
            one, two = s.hr_bpm

        return ExecutableStep(
            stepOrder=self.next(),
            stepType={"stepTypeId": type_id, "stepTypeKey": _TYPE_KEYS[type_id], "displayOrder": display},
            endCondition=end,
            endConditionValue=value,
            targetType=target,
            targetValueOne=one,
            targetValueTwo=two,
            zoneNumber=zone,
            description=s.note,
        )

    def item(self, x: RunStep | Repeat) -> ExecutableStep | RepeatGroup:
        if isinstance(x, RunStep):
            return self.step(x)
        order = self.next()  # Garmin numbers the repeat before its children.
        children = [self.item(c) for c in x.steps]
        return create_repeat_group(x.times, children, order, skip_last_rest_step=True if x.skip_last_rest else None)


def build_running_workout(spec: dict[str, Any]) -> RunningWorkout:
    """Turn a run description into a Garmin RunningWorkout."""
    unit = (spec.get("pace_unit") or "km").lower()
    if unit not in UNIT_METERS:
        raise ValueError("pace_unit must be 'km' or 'mi'")
    unit_m = UNIT_METERS[unit]

    items = [parse_step(s) for s in spec.get("steps") or []]
    if not items:
        raise ValueError("A run needs at least one step")
    warmup = parse_phase(spec.get("warmup"), "warmup")
    cooldown = parse_phase(spec.get("cooldown"), "cooldown")
    everything = ([warmup] if warmup else []) + items + ([cooldown] if cooldown else [])

    b = _Builder(unit_m)
    steps = [b.item(x) for x in everything]
    seconds = sum(x.estimated_seconds(unit_m) for x in everything)
    return RunningWorkout(
        workoutName=spec["name"],
        description=spec.get("description"),
        estimatedDurationInSecs=int(seconds),
        workoutSegments=[WorkoutSegment(segmentOrder=1, sportType=RUNNING_SPORT, workoutSteps=steps)],
    )

