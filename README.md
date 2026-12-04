# garmin-connector

Let Claude create Garmin **strength workouts** and send them to your watch.

Status: **step 3**. The connector works locally with Claude Desktop, and can be
hosted for free on Render so it works from any Claude chat, including your
phone, for several people (each with their own Garmin account).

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

## Host it for free (Render + Upstash, no card)

One hosted app serves several people. Each person gets a private connector
link and uses their own Garmin account. Free Render apps sleep after 15
minutes idle, so the first request after a break takes about a minute.

**1. Upstash (keeps Garmin sign-ins between restarts).** Sign up at
[console.upstash.com](https://console.upstash.com) (no card), create a Redis
database, and copy its **REST URL** and **REST token**.

**2. Each person signs in to Garmin once, on their own computer.** After the
install steps below:

```
python scripts/login.py --print-tokens
```

The last line it prints is that person's Garmin sign-in. Treat it like a
password: anyone with it can use that Garmin account.

**3. Make a private link secret for each person:**

```
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

**4. Render.** Sign up at [render.com](https://render.com) with GitHub (no
card), then **New > Blueprint**, pick this repository, and fill in:

| Setting | Value |
| --- | --- |
| `UPSTASH_REDIS_REST_URL`, `UPSTASH_REDIS_REST_TOKEN` | from step 1 |
| `MCP_SECRET_AGAM` | Agam's secret from step 3 |
| `GARMIN_TOKENS_AGAM` | Agam's line from step 2 |
| `MCP_SECRET_FRIEND`, `GARMIN_TOKENS_FRIEND` | the same for your friend |

To add more people later, add another `MCP_SECRET_<NAME>` and
`GARMIN_TOKENS_<NAME>` pair under the service's Environment settings.

**5. Add it to Claude.** Each person goes to Claude > Settings > Connectors >
Add custom connector and enters their own link:

```
https://<your-app>.onrender.com/mcp/<their secret>
```

Keep the link private: it is the password to that person's workouts.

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
