"""The Claude connector ("Garmin Connector"): an MCP server for Garmin workouts and sleep.

Run locally for Claude Desktop (stdio):      garmin-connector
Run as a web server for a hosted connector:  garmin-connector --http --port 8000

When hosted, each person has a secret connector URL, /mcp/<secret>, so the
URL itself is the password (see users.py).
"""

from __future__ import annotations

import argparse
import functools
import os
import time
import datetime as dt
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

import anyio

from garmin_connector.accounts import Accounts
from garmin_connector.remote_store import UpstashStore
from garmin_connector.web import build_signin_app
from garmin_connector.users import DEFAULT_USER, GarminClients, load_users, user_for_secret
from garmin_connector import history, sleep
from garmin_connector.running import build_running_workout
from garmin_connector.strength import ExerciseNotFound, build_workout, find_exercises as _find

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings

INSTRUCTIONS = """\
Create Garmin strength and running workouts and send them to the user's watch,
and read the user's sleep and recovery to comment on it and adjust training.

Strength workflow:
1. Pick exercises, then call find_exercises to get Garmin's exact names. Only
   names from Garmin's catalog work; the watch shows them with animations.
2. Call create_strength_workout. By default it is sent to the watch right away.
   Pass `date` to also put it on the Garmin calendar. For several days at once
   (e.g. a week of training), call create_strength_plan with one dated entry
   per day.
3. Tell the user to sync the watch (or wait for Bluetooth sync).

Weights are in kilograms. Each exercise has `sets` and exactly one of `reps`
or `seconds` (for holds and carries). Options:
- Pyramids / ramp-up sets: `reps_per_set` and/or `weight_kg_per_set` lists.
- Supersets and circuits: an item with `rounds` and its own `exercises` list;
  the exercises run back to back, then `rest_seconds` before the next round.
- `warmup` / `cooldown`: a step at the start or end, with `seconds` and a
  `note`; leave out `seconds` to end it with the lap button.

Progression: before planning weights, call exercise_history to see what the
user actually lifted recently (sets, reps, weights, estimated 1RM), then pick
weights from that instead of guessing. list_strength_activities and
get_strength_activity show past sessions.

Running: call create_running_workout (or create_running_plan for several
dated runs). A run is a list of `steps`, plus optional `warmup` / `cooldown`.
Each step ends after `minutes`/`seconds`, `km`/`meters`, or (none given) the
lap button, and has at most one target: `pace` ("4:30" or "4:25-4:35", per km
unless pace_unit is "mi"), `hr_zone` (1-5, the user's Garmin zones) or
`hr_bpm` ("150-160"). `type` is run (default), recover, rest or other. For
intervals use an item with `repeat` and its own `steps`, e.g. 6 x (800 m at
3:50-4:00, 90 s recover). Don't guess paces: ask the user for a recent race
time or easy pace if you don't know it, or use heart-rate zones.

Sleep and recovery: sleep_report gives last night (or any night) in detail:
sleep score, duration, stages, bed/wake time, overnight HRV and HRV status,
resting heart rate, body battery and Garmin's morning training readiness.
sleep_trend shows up to 14 nights with averages. Garmin files a night under
the date the user woke up. Before planning a hard session for today, check
sleep_report: after a poor night, low readiness or HRV below its balanced
range, suggest lighter weights, fewer sets or an easy run instead, and say
why. Don't diagnose; these are wellness numbers, not medical ones."""

mcp = MCPServer("Garmin Connector", instructions=INSTRUCTIONS)

clients = GarminClients()


def garmin(ctx: Context | None = None):
    """Signed-in Garmin client for whoever is calling."""
    return clients.get(current_user(ctx))


def current_user(ctx: Context | None) -> str:
    request = getattr(getattr(ctx, "request_context", None), "request", None) if ctx else None
    state = getattr(request, "scope", {}).get("state", {}) if request is not None else {}
    return state.get("garmin_user", DEFAULT_USER)


def garmin_errors(fn):
    """Turn Garmin failures into messages Claude can read and act on."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except Exception as err:  # noqa: BLE001
            raise ToolError(f"Garmin error: {type(err).__name__}: {err}") from err

    return wrapper


class Exercise(BaseModel):
    exercise: Annotated[str, Field(description="Exact Garmin exercise name from find_exercises, e.g. 'Barbell Bench Press'")]
    sets: Annotated[int | None, Field(ge=1, le=20, description="Number of sets. Can be left out when per-set lists are given.")] = None
    reps: Annotated[int | None, Field(ge=1, le=200, description="Reps per set. Give this, `reps_per_set` or `seconds`.")] = None
    seconds: Annotated[float | None, Field(gt=0, le=3600, description="Seconds per set, for holds and carries. Give this or `reps`.")] = None
    weight_kg: Annotated[float | None, Field(ge=0, description="Target weight in kg for every set, if any")] = None
    reps_per_set: Annotated[list[Annotated[int, Field(ge=1, le=200)]] | None, Field(max_length=20, description="Different reps each set, e.g. [12, 10, 8, 6] for a pyramid")] = None
    weight_kg_per_set: Annotated[list[Annotated[float, Field(ge=0)]] | None, Field(max_length=20, description="Different weight each set, e.g. [40, 50, 60, 60] to ramp up")] = None
    rest_seconds: Annotated[float, Field(ge=0, le=900, description="Rest after each set")] = 90
    note: Annotated[str | None, Field(description="Short cue shown on the watch, e.g. 'tempo 3-1-1'")] = None


class CircuitExercise(BaseModel):
    exercise: Annotated[str, Field(description="Exact Garmin exercise name from find_exercises")]
    reps: Annotated[int | None, Field(ge=1, le=200, description="Reps. Give this or `seconds`.")] = None
    seconds: Annotated[float | None, Field(gt=0, le=3600, description="Seconds, for holds and carries. Give this or `reps`.")] = None
    weight_kg: Annotated[float | None, Field(ge=0)] = None
    rest_seconds: Annotated[float, Field(ge=0, le=900, description="Rest after this exercise before the next one (0 = straight into it)")] = 0
    note: str | None = None


class Circuit(BaseModel):
    """A superset (2 exercises) or circuit (3+), done back to back for several rounds."""

    rounds: Annotated[int, Field(ge=1, le=20, description="How many times to go through the exercises")]
    exercises: Annotated[list[CircuitExercise], Field(min_length=2, max_length=12)]
    rest_seconds: Annotated[float, Field(ge=0, le=900, description="Rest after each round")] = 90
    name: Annotated[str | None, Field(description="Optional label, e.g. 'Superset A'")] = None


class Phase(BaseModel):
    seconds: Annotated[float | None, Field(gt=0, le=3600, description="Length of the step. Leave out to end it with the watch's lap button.")] = None
    note: Annotated[str | None, Field(description="What to do, e.g. '5 min easy row, band pull-aparts'")] = None


class Workout(BaseModel):
    name: str
    date: Annotated[str, Field(description="Day to schedule it, YYYY-MM-DD")]
    exercises: list[Exercise | Circuit]
    description: str | None = None
    warmup: Phase | None = None
    cooldown: Phase | None = None


class RunStep(BaseModel):
    model_config = ConfigDict(extra="forbid")  # so a repeat is never read as a plain step

    type: Annotated[Literal["run", "recover", "rest", "other"], Field(description="run = work/steady running, recover = easy jog between reps, rest = standing rest")] = "run"
    minutes: Annotated[float | None, Field(gt=0, le=600, description="Ends after this many minutes")] = None
    seconds: Annotated[float | None, Field(gt=0, le=36000, description="Ends after this many seconds")] = None
    km: Annotated[float | None, Field(gt=0, le=100, description="Ends after this distance in km")] = None
    meters: Annotated[float | None, Field(gt=0, le=100000, description="Ends after this distance in meters, e.g. 400")] = None
    pace: Annotated[str | None, Field(description="Pace target, min:sec per km (or per mile with pace_unit 'mi'): '4:30' or '4:25-4:35'")] = None
    hr_zone: Annotated[int | None, Field(ge=1, le=5, description="Heart-rate zone target (user's Garmin zones)")] = None
    hr_bpm: Annotated[str | None, Field(description="Heart-rate target in bpm: '150-160', or '155' for a band around it")] = None
    note: Annotated[str | None, Field(description="Short cue shown on the watch")] = None


class RunRepeat(BaseModel):
    """Repeat a set of steps, e.g. intervals."""

    repeat: Annotated[int, Field(ge=1, le=99, description="How many times")]
    steps: Annotated[list[RunStep], Field(min_length=1, max_length=20, description="Steps in each repetition, e.g. a fast rep then a recovery")]
    skip_last_rest: Annotated[bool, Field(description="Leave out the recovery/rest after the final repetition")] = False


class RunPhase(BaseModel):
    """Warm-up or cool-down. Leave out time and distance to end it with the lap button."""

    minutes: Annotated[float | None, Field(gt=0, le=120)] = None
    seconds: Annotated[float | None, Field(gt=0, le=7200)] = None
    km: Annotated[float | None, Field(gt=0, le=30)] = None
    meters: Annotated[float | None, Field(gt=0, le=30000)] = None
    pace: str | None = None
    hr_zone: Annotated[int | None, Field(ge=1, le=5)] = None
    hr_bpm: str | None = None
    note: str | None = None


PaceUnit = Annotated[Literal["km", "mi"], Field(description="Paces are per km or per mile")]


class Run(BaseModel):
    name: str
    date: Annotated[str, Field(description="Day to schedule it, YYYY-MM-DD")]
    steps: list[RunStep | RunRepeat]
    description: str | None = None
    warmup: RunPhase | None = None
    cooldown: RunPhase | None = None
    pace_unit: PaceUnit = "km"


def _send_to_watch(api, workout_id: int) -> str:
    device = api.get_device_last_used()
    api.push_workout_to_device(workout_id, device["userDeviceId"])
    return device.get("lastUsedDeviceName") or device.get("deviceName") or "the watch"


@mcp.tool()
def find_exercises(query: str, limit: int = 15) -> list[dict[str, str]]:
    """Search Garmin's strength exercise catalog (about 1,500 exercises).

    Every word in `query` must appear in the name, e.g. "dumbbell row" or
    "squat". Returns exact names to use in create_strength_workout.
    """
    return [{"name": e["name"]} for e in _find(query, limit=limit)]


def _build(spec: dict[str, Any]):
    try:
        return build_workout(spec)
    except ExerciseNotFound as err:
        raise ToolError(f"{spec.get('name')}: {err} Use find_exercises to look up the exact name.") from err
    except ValueError as err:
        raise ToolError(f"{spec.get('name')}: {err}") from err


def _spec(name, exercises, description, warmup, cooldown) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "exercises": [e.model_dump() for e in exercises],
        "warmup": warmup.model_dump() if warmup else None,
        "cooldown": cooldown.model_dump() if cooldown else None,
    }


def _upload(api, workout) -> dict[str, Any]:
    upload = api.upload_running_workout if workout.sportType.get("sportTypeKey") == "running" else api.upload_strength_workout
    workout_id = upload(workout)["workoutId"]
    return {
        "name": workout.workoutName,
        "workout_id": workout_id,
        "url": f"https://connect.garmin.com/modern/workout/{workout_id}",
        "estimated_minutes": round(workout.estimatedDurationInSecs / 60),
    }


@mcp.tool()
@garmin_errors
def create_strength_workout(
    name: str,
    exercises: Annotated[list[Exercise | Circuit], Field(description="Exercises and supersets/circuits, in order")],
    description: str | None = None,
    warmup: Annotated[Phase | None, Field(description="Optional warm-up step at the start")] = None,
    cooldown: Annotated[Phase | None, Field(description="Optional cool-down step at the end")] = None,
    date: Annotated[str | None, Field(description="Also schedule on this date, YYYY-MM-DD")] = None,
    send_to_watch: bool = True,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Create a strength workout in Garmin Connect, and by default send it to the watch.

    Items run in the order given. A plain exercise is done for all its sets
    before moving on; use `reps_per_set` / `weight_kg_per_set` for pyramids
    and ramp-up sets. A superset or circuit (`rounds` + its own `exercises`)
    goes through its exercises back to back, then rests, for each round.
    """
    workout = _build(_spec(name, exercises, description, warmup, cooldown))
    return _create_one(garmin(ctx), workout, date, send_to_watch)


def _create_one(api, workout, date: str | None, send_to_watch: bool) -> dict[str, Any]:
    out = _upload(api, workout)
    out.pop("name")
    workout_id = out["workout_id"]
    if date:
        api.schedule_workout(workout_id, date)
        out["scheduled_for"] = date
    if send_to_watch:
        out["sent_to"] = _send_to_watch(api, workout_id)
    return out


@mcp.tool()
@garmin_errors
def create_strength_plan(
    workouts: Annotated[list[Workout], Field(min_length=1, max_length=14, description="One entry per training day")],
    send_to_watch: bool = True,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Create several strength workouts at once, e.g. a whole week, each on its own date.

    Each workout takes the same fields as create_strength_workout plus a
    required `date`. All workouts are checked before anything is uploaded,
    and each is put on the Garmin calendar (and by default sent to the watch).
    """
    built = [(w.date, _build(_spec(w.name, w.exercises, w.description, w.warmup, w.cooldown))) for w in workouts]
    return _create_many(garmin(ctx), built, send_to_watch)


def _create_many(api, built: list[tuple[str, Any]], send_to_watch: bool) -> dict[str, Any]:
    created = []
    try:
        for date, workout in built:
            item = _upload(api, workout)
            created.append(item)
            api.schedule_workout(item["workout_id"], date)
            item["scheduled_for"] = date
    except Exception as err:  # noqa: BLE001
        done = ", ".join(f"{c['name']} ({c['workout_id']})" for c in created) or "none"
        raise ToolError(f"Garmin error after creating {len(created)} of {len(built)} workouts (created: {done}): {type(err).__name__}: {err}") from err
    out: dict[str, Any] = {"workouts": created}
    if send_to_watch:
        for item in created:
            out["sent_to"] = _send_to_watch(api, item["workout_id"])
    return out


def _run_spec(name, steps, description, warmup, cooldown, pace_unit) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "pace_unit": pace_unit,
        "steps": [s.model_dump(exclude_none=True) for s in steps],
        "warmup": warmup.model_dump(exclude_none=True) or True if warmup else None,
        "cooldown": cooldown.model_dump(exclude_none=True) or True if cooldown else None,
    }


def _build_run(spec: dict[str, Any]):
    try:
        return build_running_workout(spec)
    except ValueError as err:
        raise ToolError(f"{spec.get('name')}: {err}") from err


@mcp.tool()
@garmin_errors
def create_running_workout(
    name: str,
    steps: Annotated[list[RunStep | RunRepeat], Field(description="Steps and repeats, in order")],
    description: str | None = None,
    warmup: Annotated[RunPhase | None, Field(description="Optional warm-up at the start, e.g. {'minutes': 15, 'hr_zone': 2}")] = None,
    cooldown: Annotated[RunPhase | None, Field(description="Optional cool-down at the end")] = None,
    pace_unit: PaceUnit = "km",
    date: Annotated[str | None, Field(description="Also schedule on this date, YYYY-MM-DD")] = None,
    send_to_watch: bool = True,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Create a running workout in Garmin Connect, and by default send it to the watch.

    Easy run: one step, e.g. {"minutes": 40, "hr_zone": 2}. Tempo: warm-up,
    {"km": 5, "pace": "4:40-4:50"}, cool-down. Intervals: a repeat item, e.g.
    {"repeat": 6, "steps": [{"meters": 800, "pace": "3:50-4:00"},
    {"type": "recover", "seconds": 90}]}. Each step ends after a time, a
    distance, or the lap button, with at most one target (pace, hr_zone or
    hr_bpm).
    """
    workout = _build_run(_run_spec(name, steps, description, warmup, cooldown, pace_unit))
    return _create_one(garmin(ctx), workout, date, send_to_watch)


@mcp.tool()
@garmin_errors
def create_running_plan(
    runs: Annotated[list[Run], Field(min_length=1, max_length=14, description="One entry per running day")],
    send_to_watch: bool = True,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Create several running workouts at once, e.g. a week of runs, each on its own date.

    Each run takes the same fields as create_running_workout plus a required
    `date`. All runs are checked before anything is uploaded, and each is put
    on the Garmin calendar (and by default sent to the watch).
    """
    built = [(r.date, _build_run(_run_spec(r.name, r.steps, r.description, r.warmup, r.cooldown, r.pace_unit))) for r in runs]
    return _create_many(garmin(ctx), built, send_to_watch)


@mcp.tool()
@garmin_errors
def list_workouts(limit: int = 20, ctx: Context | None = None) -> list[dict[str, Any]]:
    """List the newest workouts in the user's Garmin Connect library."""
    workouts = garmin(ctx).get_workouts(start=0, limit=limit) or []
    return [
        {
            "workout_id": w.get("workoutId"),
            "name": w.get("workoutName"),
            "sport": (w.get("sportType") or {}).get("sportTypeKey"),
            "updated": w.get("updatedDate"),
        }
        for w in workouts
    ]


@mcp.tool()
@garmin_errors
def send_workout_to_watch(workout_id: int, ctx: Context | None = None) -> str:
    """Send an existing workout to the user's watch (the one that synced last)."""
    return f"Sent to {_send_to_watch(garmin(ctx), workout_id)}."


@mcp.tool()
@garmin_errors
def schedule_workout(workout_id: int, date: Annotated[str, Field(description="YYYY-MM-DD")], ctx: Context | None = None) -> str:
    """Put an existing workout on the Garmin calendar."""
    garmin(ctx).schedule_workout(workout_id, date)
    return f"Scheduled for {date}."


@mcp.tool()
@garmin_errors
def delete_workout(workout_id: int, ctx: Context | None = None) -> str:
    """Delete a workout from Garmin Connect. Only do this when the user asks."""
    garmin(ctx).delete_workout(workout_id)
    return "Deleted."


@mcp.tool()
@garmin_errors
def list_strength_activities(
    days: Annotated[int, Field(ge=1, le=730, description="How far back to look")] = 30,
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
    ctx: Context | None = None,
) -> list[dict[str, Any]]:
    """List the user's recent strength activities recorded on the watch, newest first.

    Each has the date, duration, total sets and reps, and a per-exercise
    summary. Use get_strength_activity for set-by-set weights.
    """
    return [history.summarize_activity(a) for a in history.strength_activities(garmin(ctx), days, limit)]


@mcp.tool()
@garmin_errors
def get_strength_activity(activity_id: int, ctx: Context | None = None) -> dict[str, Any]:
    """Set-by-set detail of one strength activity: exercise, reps, weight (kg), and time.

    Exercises are listed in the order done, with top weight, volume and best
    estimated one-rep max for each.
    """
    api = garmin(ctx)
    groups = history.parse_sets(api.get_activity_exercise_sets(activity_id))
    if not groups:
        raise ToolError("No exercise sets recorded for this activity (is it a strength activity?).")
    return {"activity_id": activity_id, "exercises": groups}


@mcp.tool()
@garmin_errors
def exercise_history(
    exercise: Annotated[str | None, Field(description="Words to match in the exercise name, e.g. 'bench press'. Leave empty for every exercise.")] = None,
    days: Annotated[int, Field(ge=1, le=365, description="How far back to look")] = 90,
    max_activities: Annotated[int, Field(ge=1, le=40, description="Most recent strength activities to read")] = 15,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """What the user actually lifted, per exercise, across recent strength activities.

    For each exercise: every session (oldest first) with its sets like
    '8 x 60 kg', top weight, volume and estimated 1RM, plus the heaviest
    weight, best estimated 1RM and how the estimate changed over the window.
    Use it to choose next weights (progressive overload).
    """
    return history.exercise_history(garmin(ctx), exercise, days, max_activities)


def _today() -> dt.date:
    tz = os.getenv("TZ")
    return datetime.now(ZoneInfo(tz) if tz else None).date()


@mcp.tool()
def today() -> str:
    """Today's date (YYYY-MM-DD) in the user's time zone, for scheduling."""
    return _today().isoformat()


@mcp.tool()
@garmin_errors
def sleep_report(
    date: Annotated[str | None, Field(description="The morning the user woke up, YYYY-MM-DD. Leave empty for last night.")] = None,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """How the user slept on one night, and how recovered they are that day.

    Sleep score and rating, duration, deep/light/REM/awake minutes, bed and
    wake time, Garmin's feedback, resting heart rate, overnight HRV and HRV
    status, body battery gained overnight and at wake-up, and the morning
    training readiness score. Use it to comment on sleep and to decide how
    hard today's workout should be.
    """
    day = date or _today().isoformat()
    _check_date(day)
    return sleep.sleep_report(garmin(ctx), day)


@mcp.tool()
@garmin_errors
def sleep_trend(
    nights: Annotated[int, Field(ge=2, le=14, description="How many recent nights")] = 7,
    end_date: Annotated[str | None, Field(description="Last morning to include, YYYY-MM-DD. Leave empty for today.")] = None,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Sleep over the last several nights: one line per night plus averages.

    Each night has score, duration, deep and REM minutes, bed and wake time,
    resting heart rate, overnight HRV and body battery gained. The summary has
    averages and whether the score is trending up or down. Use it to spot
    sleep debt or a run of bad nights before planning a training week.
    """
    end = _check_date(end_date) if end_date else _today()
    return sleep.sleep_trend(garmin(ctx), nights, end)


def _check_date(text: str) -> dt.date:
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        raise ToolError(f"Date must be YYYY-MM-DD, got {text!r}.") from None


class SecretPathRouter:
    """Serve each person at /mcp/<their secret>, plus the sign-in page.

    Rewrites the path to /mcp and records who is calling, so tools use that
    person's Garmin account. Everything else gets 404.
    """

    def __init__(self, app, users, accounts=None, signin_app=None):
        self.app = app
        self.users = users
        self.accounts = accounts
        self.signin_app = signin_app
        self._known: dict[str, tuple[float, str | None]] = {}

    async def _web_account(self, secret: str) -> str | None:
        hit = self._known.get(secret)
        if hit and time.time() - hit[0] < 600:
            return hit[1]
        account = await anyio.to_thread.run_sync(self.accounts.lookup, secret)
        if len(self._known) > 1000:
            self._known.clear()
        self._known[secret] = (time.time(), account)
        return account

    def forget_links(self) -> None:
        self._known.clear()

    async def _not_found(self, send):
        await send({"type": "http.response.start", "status": 404, "headers": [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": b"Not found"})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        if path == "/healthz" or path == "/connect" or path.startswith("/connect/"):
            if self.signin_app is not None:
                await self.signin_app(scope, receive, send)
            elif path == "/healthz":
                await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"ok"})
            else:
                await self._not_found(send)
            return

        parts = path.strip("/").split("/")
        if len(parts) != 2 or parts[0] != "mcp" or not parts[1]:
            await self._not_found(send)
            return
        user = user_for_secret(self.users, parts[1])
        name = user.name if user else (await self._web_account(parts[1]) if self.accounts else None)
        if name is None:
            await self._not_found(send)
            return
        scope = {**scope, "path": "/mcp", "raw_path": b"/mcp", "state": {**scope.get("state", {}), "garmin_user": name}}
        await self.app(scope, receive, send)


def build_http_app(users, public: bool, store=None, signup_code: str | None = None, flow=None):
    """The HTTP app: /mcp/<secret> per person, and /connect for signing in."""
    store = store if store is not None else UpstashStore.from_env()
    signup_code = signup_code if signup_code is not None else os.getenv("SIGNUP_CODE", "").strip()
    clients.__init__(users, store)
    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        # Stateless: every request stands alone, so the host can stop the
        # machine when idle and start it again on the next request.
        stateless_http=True,
        json_response=True,
        host="0.0.0.0" if public else "127.0.0.1",
        # Behind a public host the secret path is the protection; the
        # localhost-only Host check would reject the real domain.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False) if public else None,
    )
    accounts = Accounts(store) if store else None
    if not users and not accounts:
        return app

    router = SecretPathRouter(app, users, accounts)
    if accounts and signup_code:
        def signed_in(account_id: str) -> None:
            clients.forget(account_id)
            router.forget_links()

        router.signin_app = build_signin_app(accounts, signup_code, signed_in, flow)
    return router


def main() -> None:
    parser = argparse.ArgumentParser(description="Garmin Connector for Claude: workouts and sleep")
    parser.add_argument("--http", action="store_true", help="serve over HTTP instead of stdio")
    parser.add_argument("--host", default=os.getenv("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8000")))
    args = parser.parse_args()
    if args.http:
        import uvicorn

        local = args.host in ("127.0.0.1", "localhost", "::1")
        users = load_users()
        if not users and not local and not UpstashStore.from_env():
            raise SystemExit("Set up Upstash (for the sign-in page) or MCP_SECRET_<NAME> before serving publicly.")
        app = build_http_app(users, public=not local)
        # access_log=False: request logs would print the secret URL.
        uvicorn.run(app, host=args.host, port=args.port, access_log=False)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
