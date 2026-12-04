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
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Annotated, Any

from pydantic import BaseModel, Field

from garmin_connector.remote_store import UpstashStore
from garmin_connector.users import DEFAULT_USER, GarminClients, load_users, user_for_secret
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
or `seconds` (for holds and carries)."""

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
def today() -> str:
    """Today's date (YYYY-MM-DD) in the user's time zone, for scheduling."""
    tz = os.getenv("TZ")
    return datetime.now(ZoneInfo(tz) if tz else None).date().isoformat()


class SecretPathRouter:
    """Serve each person at /mcp/<their secret>, and nothing else.

    Rewrites the path to /mcp and records who is calling, so tools use that
    person's Garmin account.
    """

    def __init__(self, app, users):
        self.app = app
        self.users = users

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/healthz":
            await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
            await send({"type": "http.response.body", "body": b"ok"})
            return
        if scope["type"] == "http":
            parts = scope["path"].strip("/").split("/")
            user = user_for_secret(self.users, parts[1]) if len(parts) == 2 and parts[0] == "mcp" else None
            if user is None:
                await send({"type": "http.response.start", "status": 404, "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"Not found"})
                return
            scope = {**scope, "path": "/mcp", "raw_path": b"/mcp", "state": {**scope.get("state", {}), "garmin_user": user.name}}
        await self.app(scope, receive, send)


def build_http_app(users, public: bool):
    """The HTTP app: one /mcp/<secret> URL per person (or plain /mcp locally with no users)."""
    clients.__init__(users, UpstashStore.from_env())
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
    return SecretPathRouter(app, users) if users else app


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
        if not users and not local:
            raise SystemExit("Set MCP_SECRET_<NAME> for each person before serving on a public address.")
        app = build_http_app(users, public=not local)
        # access_log=False: request logs would print the secret URL.
        uvicorn.run(app, host=args.host, port=args.port, access_log=False)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
