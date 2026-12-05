"""Read past strength activities from Garmin, so Claude can progress weights.

Garmin records each strength activity as a list of "exercise sets". Each
active set has the exercise (as Garmin enum values), reps, duration and
weight. Weight comes back in grams. Rest periods are sets too, with
``setType`` "REST"; we skip those.

Everything here is plain data in, plain data out, so it can be tested
without a Garmin account.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from garminconnect import exercises as catalog

STRENGTH_TYPE = "strength_training"
# Garmin files strength training under "fitness_equipment" and rejects a
# sub-type in the activityType filter (400), so ask for the parent and keep
# only strength activities ourselves.
PARENT_TYPE = "fitness_equipment"

# (category, exercise) -> display name, e.g. ("BENCH_PRESS", "BARBELL_BENCH_PRESS") -> "Barbell Bench Press"
_NAMES: dict[tuple[str, str], str] = {}
for _e in catalog.EXERCISES:
    _NAMES.setdefault((_e["category"], _e["exercise"] or ""), _e["name"])


def exercise_name(category: str | None, name: str | None) -> str:
    """Garmin's display name for an exercise, falling back to a readable label."""
    category = category or ""
    name = name or ""
    if (category, name) in _NAMES:
        return _NAMES[(category, name)]
    for fallback in ((category, category), (category, "")):
        if not name and fallback in _NAMES:
            return _NAMES[fallback]
    return (name or category or "Unknown exercise").replace("_", " ").title()


def weight_kg(grams: Any) -> float | None:
    """Garmin weights are in grams; 0 or missing means bodyweight."""
    if grams is None:
        return None
    try:
        kg = float(grams) / 1000
    except (TypeError, ValueError):
        return None
    return round(kg, 2) if kg > 0 else None


def estimated_1rm(kg: float | None, reps: int | None) -> float | None:
    """Epley estimate of a one-rep max. Only meaningful for 1 to 12 reps."""
    if not kg or not reps or reps < 1 or reps > 12:
        return None
    return round(kg if reps == 1 else kg * (1 + reps / 30), 1)


def _best_exercise(s: dict[str, Any]) -> tuple[str | None, str | None]:
    options = s.get("exercises") or []
    if not options:
        return None, None
    best = max(options, key=lambda e: e.get("probability") or 0)
    return best.get("category"), best.get("name")


def parse_sets(payload: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Group a Garmin exerciseSets response into exercises with their sets, in order done."""
    groups: list[dict[str, Any]] = []
    for s in (payload or {}).get("exerciseSets") or []:
        if (s.get("setType") or "ACTIVE") != "ACTIVE":
            continue
        name = exercise_name(*_best_exercise(s))
        reps = s.get("repetitionCount")
        seconds = s.get("duration")
        entry: dict[str, Any] = {"reps": int(reps) if reps else None, "weight_kg": weight_kg(s.get("weight"))}
        if seconds:
            entry["seconds"] = round(float(seconds))
        if groups and groups[-1]["exercise"] == name:
            groups[-1]["sets"].append(entry)
        else:
            groups.append({"exercise": name, "sets": [entry]})
    for g in groups:
        g.update(summarize_sets(g["sets"]))
    return groups


def summarize_sets(sets: list[dict[str, Any]]) -> dict[str, Any]:
    """Top weight, total reps, volume (kg x reps) and best estimated 1RM for some sets."""
    weights = [s["weight_kg"] for s in sets if s.get("weight_kg")]
    reps = [s["reps"] for s in sets if s.get("reps")]
    volume = sum((s.get("weight_kg") or 0) * (s.get("reps") or 0) for s in sets)
    e1rms = [e for e in (estimated_1rm(s.get("weight_kg"), s.get("reps")) for s in sets) if e]
    out: dict[str, Any] = {"set_count": len(sets), "total_reps": sum(reps)}
    if weights:
        out["top_weight_kg"] = max(weights)
        out["volume_kg"] = round(volume, 1)
    if e1rms:
        out["best_e1rm_kg"] = max(e1rms)
    return out


def summarize_activity(a: dict[str, Any]) -> dict[str, Any]:
    """The useful parts of a Garmin activity list entry."""
    out: dict[str, Any] = {
        "activity_id": a.get("activityId"),
        "name": a.get("activityName"),
        "date": (a.get("startTimeLocal") or "")[:10] or None,
    }
    if a.get("duration"):
        out["minutes"] = round(float(a["duration"]) / 60)
    if a.get("totalSets") is not None:
        out["sets"] = a.get("totalSets") or a.get("activeSets")
    if a.get("totalReps") is not None:
        out["reps"] = a.get("totalReps")
    summary = a.get("summarizedExerciseSets") or []
    if summary:
        out["exercises"] = [
            {
                "exercise": exercise_name(x.get("category"), x.get("subCategory")),
                "sets": x.get("sets"),
                "reps": x.get("reps"),
                **({"volume_kg": round(x["volume"] / 1000, 1)} if x.get("volume") else {}),
            }
            for x in summary
        ]
    return out


def strength_activities(api, days: int, limit: int, today: date | None = None) -> list[dict[str, Any]]:
    """Raw Garmin strength activities from the last `days` days, newest first."""
    today = today or date.today()
    start = (today - timedelta(days=days)).isoformat()
    acts = api.get_activities_by_date(start, today.isoformat(), PARENT_TYPE) or []
    acts = [a for a in acts if ((a.get("activityType") or {}).get("typeKey") or STRENGTH_TYPE) == STRENGTH_TYPE]
    acts.sort(key=lambda a: a.get("startTimeLocal") or "", reverse=True)
    return acts[:limit]


def _matches(name: str, query: str | None) -> bool:
    if not query:
        return True
    words = query.lower().split()
    return all(w in name.lower() for w in words)


def exercise_history(api, exercise: str | None, days: int, max_activities: int, today: date | None = None) -> dict[str, Any]:
    """Per exercise, every session in the window with its sets and best numbers, oldest first."""
    acts = strength_activities(api, days, max_activities, today)
    by_exercise: dict[str, list[dict[str, Any]]] = {}
    for a in reversed(acts):  # oldest first
        groups = parse_sets(api.get_activity_exercise_sets(a["activityId"]))
        for g in groups:
            if not _matches(g["exercise"], exercise):
                continue
            session = {
                "date": (a.get("startTimeLocal") or "")[:10],
                "activity_id": a["activityId"],
                "sets": [_compact(s) for s in g["sets"]],
                **{k: v for k, v in g.items() if k not in ("exercise", "sets")},
            }
            by_exercise.setdefault(g["exercise"], []).append(session)

    result = []
    for name, sessions in by_exercise.items():
        item: dict[str, Any] = {"exercise": name, "sessions": sessions, "last_done": sessions[-1]["date"]}
        e1rms = [s["best_e1rm_kg"] for s in sessions if s.get("best_e1rm_kg")]
        tops = [s["top_weight_kg"] for s in sessions if s.get("top_weight_kg")]
        if tops:
            item["heaviest_kg"] = max(tops)
        if e1rms:
            item["best_e1rm_kg"] = max(e1rms)
            if len(e1rms) >= 2:
                item["e1rm_change_kg"] = round(e1rms[-1] - e1rms[0], 1)
        result.append(item)
    result.sort(key=lambda x: x["last_done"], reverse=True)
    return {"activities_checked": len(acts), "since": ((today or date.today()) - timedelta(days=days)).isoformat(), "exercises": result}


def _compact(s: dict[str, Any]) -> str:
    """One set as short text, e.g. '8 x 60 kg', '10 reps', '45 s'."""
    if s.get("reps"):
        return f"{s['reps']} x {s['weight_kg']:g} kg" if s.get("weight_kg") else f"{s['reps']} reps"
    if s.get("seconds"):
        return f"{s['seconds']} s" + (f" @ {s['weight_kg']:g} kg" if s.get("weight_kg") else "")
    return "set"
