"""The Claude connector: an MCP server with tools for Garmin strength workouts.

Run locally for Claude Desktop (stdio):      garmin-connector
Run as a web server for a hosted connector:  garmin-connector --http --port 8000
"""

from __future__ import annotations

import argparse
import functools
import threading
from datetime import date
from typing import Annotated, Any

from pydantic import BaseModel, Field

from garmin_connector.auth import connect
from garmin_connector.strength import ExerciseNotFound, build_workout, find_exercises as _find

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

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

_api = None
_api_lock = threading.Lock()


def garmin():
    """Signed-in Garmin client, created on first use."""
    global _api
    with _api_lock:
        if _api is None:
            _api = connect(interactive=False)
        return _api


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

    api = garmin()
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
def list_workouts(limit: int = 20) -> list[dict[str, Any]]:
    """List the newest workouts in the user's Garmin Connect library."""
    workouts = garmin().get_workouts(start=0, limit=limit) or []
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
def send_workout_to_watch(workout_id: int) -> str:
    """Send an existing workout to the user's watch (the one that synced last)."""
    return f"Sent to {_send_to_watch(garmin(), workout_id)}."


@mcp.tool()
@garmin_errors
def schedule_workout(workout_id: int, date: Annotated[str, Field(description="YYYY-MM-DD")]) -> str:
    """Put an existing workout on the Garmin calendar."""
    garmin().schedule_workout(workout_id, date)
    return f"Scheduled for {date}."


@mcp.tool()
@garmin_errors
def delete_workout(workout_id: int) -> str:
    """Delete a workout from Garmin Connect. Only do this when the user asks."""
    garmin().delete_workout(workout_id)
    return "Deleted."


@mcp.tool()
def today() -> str:
    """Today's date (YYYY-MM-DD) on the server, for scheduling."""
    return date.today().isoformat()


def main() -> None:
    parser = argparse.ArgumentParser(description="Garmin strength workouts connector for Claude")
    parser.add_argument("--http", action="store_true", help="serve over HTTP instead of stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.http:
        mcp.run("streamable-http", host=args.host, port=args.port)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
