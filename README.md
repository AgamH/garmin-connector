# garmin-connector

Let Claude create Garmin **strength workouts** and send them to your watch.

Status: **step 2**. The connector (an MCP server) works locally with Claude
Desktop. Next: host it so it works from any Claude chat, including your phone.

## What Claude can do with it

| Tool | What it does |
| --- | --- |
| `find_exercises` | Search Garmin's ~1,500 strength exercises for exact names |
| `create_strength_workout` | Build a workout, upload it, send it to your watch, optionally schedule it |
| `list_workouts` | Show your newest Garmin workouts |
| `send_workout_to_watch` | Send an existing workout to the watch |
| `schedule_workout` | Put a workout on your Garmin calendar |
| `delete_workout` | Delete a workout |
| `today` | Today's date, for scheduling |

## Use it in Claude Desktop (local test)

1. Do the install and `python scripts/login.py` steps below.
2. Open Claude Desktop > Settings > Developer > Edit Config, and add (Windows path shown, adjust to your folder):

```json
{
  "mcpServers": {
    "garmin": {
      "command": "C:\\Users\\agam\\Documents\\garmin-connector\\garmin-connector\\.venv\\Scripts\\garmin-connector.exe"
    }
  }
}
```

3. Restart Claude Desktop and ask something like *"Make me a 45 minute upper body
   workout with dumbbells and send it to my watch."*

`garmin-connector --http --port 8000` serves the same tools over HTTP; that's
what the hosted version will use.

## How it talks to Garmin

Garmin's official Training API is only open to approved businesses, so this
uses the open source [python-garminconnect](https://github.com/cyberjunky/python-garminconnect)
library, which signs in with your own Garmin account. It's unofficial, so a
Garmin change can break it until the library is updated.

## Try it

Needs Python 3.10+.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e .

# 1. Look at the workout without touching Garmin
python scripts/push_test_workout.py --dry-run

# 2. Sign in once (asks for email, password, and a 2-step code if you use one)
python scripts/login.py

# 3. Upload the test workout, send it to your watch, and optionally put it on your calendar
python scripts/push_test_workout.py --date 2026-12-06

# Already uploaded one? Send your newest workout, or pick one by its ID
# (the number at the end of its Garmin Connect URL)
python scripts/push_test_workout.py --send-only latest
```

Sending goes to the watch that synced most recently, same as "Send to Device"
in Garmin Connect. Sync the watch and the workout appears under
Training > Workouts.

On Windows PowerShell, run the commands one per line and activate the venv
with `.venv\Scripts\Activate.ps1`.

Your sign-in tokens are saved in `~/.garminconnect` (outside the repo). Your
password is not stored.

## Describing a workout

```python
from garmin_connector.strength import build_workout, find_exercises

find_exercises("dumbbell row")   # exercise names must come from Garmin's catalog

build_workout({
    "name": "Upper body A",
    "exercises": [
        {"exercise": "Barbell Bench Press", "sets": 4, "reps": 8, "weight_kg": 60, "rest_seconds": 120},
        {"exercise": "Plank", "sets": 3, "seconds": 45, "rest_seconds": 60},
    ],
})
```

Each exercise needs `sets` and exactly one of `reps` or `seconds`.
`weight_kg`, `rest_seconds` (default 90) and `note` are optional.

## Tests

```bash
pip install -e '.[dev]'
pytest
```
