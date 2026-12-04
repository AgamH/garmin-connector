"""The Claude connector: an MCP server with tools for Garmin strength workouts.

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
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Annotated, Any

from pydantic import BaseModel, Field

import anyio

from garmin_connector.accounts import Accounts
from garmin_connector.remote_store import UpstashStore
from garmin_connector.web import build_signin_app
from garmin_connector.users import DEFAULT_USER, GarminClients, load_users, user_for_secret
from garmin_connector import history
from garmin_connector.strength import ExerciseNotFound, build_workout, find_exercises as _find

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings

INSTRUCTIONS = """\
Create Garmin strength workouts and send them to the user's watch.

Workflow:
1. Pick exercises, then call find_exercises to get Garmin's exact names. Only
   names from Garmin's catalog work; the watch shows them with animations.
2. Call create_strength_workout. By default it is sent to the watch right away.
   Pass `date` to also put it on the Garmin calendar.
3. Tell the user to sync the watch (or wait for Bluetooth sync).

Weights are in kilograms. Each exercise has `sets` and exactly one of `reps`
or `seconds` (for holds and carries).

Progression: before planning weights, call exercise_history to see what the
user actually lifted recently (sets, reps, weights, estimated 1RM), then pick
weights from that instead of guessing. list_strength_activities and
get_strength_activity show past sessions."""

mcp = MCPServer("Garmin Strength", instructions=INSTRUCTIONS)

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
    sets: Annotated[int, Field(ge=1, le=20)]
    reps: Annotated[int | None, Field(ge=1, le=200, description="Reps per set. Give this or `seconds`.")] = None
    seconds: Annotated[float | None, Field(gt=0, le=3600, description="Seconds per set, for holds and carries. Give this or `reps`.")] = None
    weight_kg: Annotated[float | None, Field(ge=0, description="Target weight in kg, if any")] = None
    rest_seconds: Annotated[float, Field(ge=0, le=900, description="Rest after each set")] = 90
    note: Annotated[str | None, Field(description="Short cue shown on the watch, e.g. 'tempo 3-1-1'")] = None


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


@mcp.tool()
@garmin_errors
def create_strength_workout(
    name: str,
    exercises: list[Exercise],
    description: str | None = None,
    date: Annotated[str | None, Field(description="Also schedule on this date, YYYY-MM-DD")] = None,
    send_to_watch: bool = True,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Create a strength workout in Garmin Connect, and by default send it to the watch.

    Exercises run in the order given; each one is done for all its sets
    before moving on.
    """
    spec = {
        "name": name,
        "description": description,
        "exercises": [e.model_dump() for e in exercises],
    }
    try:
        workout = build_workout(spec)
    except ExerciseNotFound as err:
        raise ToolError(f"{err} Use find_exercises to look up the exact name.") from err
    except ValueError as err:
        raise ToolError(str(err)) from err

    api = garmin(ctx)
    result = api.upload_strength_workout(workout)
    workout_id = result["workoutId"]
    out: dict[str, Any] = {
        "workout_id": workout_id,
        "url": f"https://connect.garmin.com/modern/workout/{workout_id}",
        "estimated_minutes": round(workout.estimatedDurationInSecs / 60),
    }
    if date:
        api.schedule_workout(workout_id, date)
        out["scheduled_for"] = date
    if send_to_watch:
        out["sent_to"] = _send_to_watch(api, workout_id)
    return out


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


@mcp.tool()
def today() -> str:
    """Today's date (YYYY-MM-DD) in the user's time zone, for scheduling."""
    tz = os.getenv("TZ")
    return datetime.now(ZoneInfo(tz) if tz else None).date().isoformat()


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
    parser = argparse.ArgumentParser(description="Garmin strength workouts connector for Claude")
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
