# Garmin Connector

Let Claude create Garmin **strength and running workouts**, send them to your
watch, and read your **sleep and recovery** to comment on it and adjust training.

Status: **step 3**. The connector works locally with Claude Desktop, and can be
hosted for free on Render so it works from any Claude chat, including your
phone, for several people (each with their own Garmin account).

## What Claude can do with it

| Tool | What it does |
| --- | --- |
| `find_exercises` | Search Garmin's ~1,500 strength exercises for exact names |
| `create_strength_workout` | Build a workout (supersets, circuits, pyramids, warm-up and cool-down), upload it, send it to your watch, optionally schedule it |
| `create_strength_plan` | Create several dated workouts at once, e.g. a whole week, and put them on your calendar |
| `create_running_workout` | Build a run (easy, tempo, intervals with repeats) with time, distance or lap-button steps and pace or heart-rate targets, send it to your watch, optionally schedule it |
| `create_running_plan` | Create several dated runs at once, e.g. a week of running |
| `list_workouts` | Show your newest Garmin workouts |
| `send_workout_to_watch` | Send an existing workout to the watch |
| `schedule_workout` | Put a workout on your Garmin calendar |
| `delete_workout` | Delete a workout |
| `today` | Today's date, for scheduling |
| `list_strength_activities` | Your recent strength sessions recorded on the watch |
| `get_strength_activity` | Set-by-set reps and weights for one session |
| `exercise_history` | Per exercise: what you lifted each session, heaviest weight, estimated 1RM and its trend, so Claude can pick next weights |
| `sleep_report` | One night in detail: sleep score, duration, deep/light/REM/awake, bed and wake time, resting HR, overnight HRV and HRV status, body battery, morning training readiness |
| `sleep_trend` | Up to 14 nights, one line each, with averages and whether your sleep score is trending up or down |

Ask things like "how did I sleep, and should I still do heavy squats today?", "look at my last month of bench press and build Monday's push day with a small weight increase", or "put 6 x 800 m at 3:50-4:00 per km with 90 s jog recoveries on my watch for Tuesday, with a 15 minute warm-up".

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

One hosted app serves several people. Each person signs in to Garmin on a web
page and gets their own private connector link. Free Render apps sleep after
15 minutes idle, so the first request after a break takes about a minute.

**1. Upstash (keeps Garmin sign-ins between restarts).** Sign up at
[console.upstash.com](https://console.upstash.com) (no card), create a Redis
database, and copy its **REST URL** and **REST token**.

**2. Render.** Sign up at [render.com](https://render.com) with GitHub (no
card), then **New > Blueprint**, pick this repository, and fill in:

| Setting | Value |
| --- | --- |
| `UPSTASH_REDIS_REST_URL`, `UPSTASH_REDIS_REST_TOKEN` | from step 1 |
| `SIGNUP_CODE` | an invite code you make up and give to people you want to let in |

**3. Each person signs in.** Send them `https://<your-app>.onrender.com/connect`
and the invite code. They enter the code and their Garmin email and password
(and the two-step code if Garmin asks). The page shows their private connector
link. Their password is only used to sign in and is never saved.

**4. Add it to Claude.** Claude > Settings > Connectors > Add custom
connector, name it **Garmin Connector**, paste the link, and leave OAuth empty. Keep the link private: it is
the password to that person's workouts. Signing in again on `/connect` gives a
new link and turns off the old one.

**Renaming it.** The name in Claude's connector list is the one you typed
when adding it; the server can't change it. To rename an existing connector,
open Claude > Settings > Connectors, remove it, and add it again with the same
link, calling it **Garmin Connector**. The link stays valid.

**Staying awake.** `.github/workflows/keep-awake.yml` pings the app every 10
minutes so it doesn't fall asleep. If your Render URL differs, set a repository
variable `HEALTHCHECK_URL` (Settings > Secrets and variables > Actions >
Variables) to `https://<your-app>.onrender.com/healthz`.

### Older setup: settings per person

`MCP_SECRET_<NAME>` plus `GARMIN_TOKENS_<NAME>` (from
`python scripts/login.py --print-tokens`) still work, for people added by hand.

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

Richer workouts:

```python
build_workout({
    "name": "Push day",
    "warmup": {"seconds": 300, "note": "easy row, band pull-aparts"},
    "exercises": [
        # Pyramid / ramp-up: different reps or weight each set
        {"exercise": "Barbell Bench Press", "reps_per_set": [10, 8, 6], "weight_kg_per_set": [50, 55, 60], "rest_seconds": 120},
        # Superset (2 exercises) or circuit (3+): back to back, rest after each round
        {"rounds": 3, "rest_seconds": 90, "exercises": [
            {"exercise": "Pull-up", "reps": 8},
            {"exercise": "Push-up", "reps": 15},
        ]},
    ],
    "cooldown": {"note": "stretch"},  # no seconds: press lap when done
})
```

## Tests

```bash
pip install -e '.[dev]'
pytest
```
