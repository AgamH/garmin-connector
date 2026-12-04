"""Step 1 check: upload one strength workout to Garmin Connect.

    python scripts/push_test_workout.py --dry-run          # just print the JSON
    python scripts/push_test_workout.py                    # upload it and send it to your watch
    python scripts/push_test_workout.py --date 2026-12-06  # ...and put it on your calendar
    python scripts/push_test_workout.py --send-only latest # send your newest workout
    python scripts/push_test_workout.py --send-only 12345  # send a workout by its ID

"Send to watch" is the same as pressing "Send to Device" in Garmin Connect: it
goes to the watch that synced most recently. Sync the watch (or wait for it
to sync over Bluetooth) and the workout appears under Training > Workouts.
"""

import argparse
import json

from garmin_connector.strength import build_workout

TEST_WORKOUT = {
    "name": "Claude test - full body",
    "description": "Test workout created by garmin-connector",
    "exercises": [
        {"exercise": "Barbell Back Squat", "sets": 3, "reps": 10, "weight_kg": 40, "rest_seconds": 90},
        {"exercise": "Barbell Bench Press", "sets": 3, "reps": 8, "weight_kg": 40, "rest_seconds": 90},
        {"exercise": "Romanian Deadlift", "sets": 3, "reps": 10, "weight_kg": 40, "rest_seconds": 90},
        {"exercise": "Plank", "sets": 2, "seconds": 45, "rest_seconds": 45},
    ],
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="print the workout JSON and stop")
    parser.add_argument("--date", help="also schedule it on this date (YYYY-MM-DD)")
    parser.add_argument("--no-send", action="store_true", help="upload only, don't send to the watch")
    parser.add_argument("--send-only", metavar="WORKOUT_ID", help="send an existing workout to the watch and stop ('latest' = your newest workout)")
    args = parser.parse_args()

    if args.send_only:
        from garmin_connector.auth import connect

        api = connect()
        workout_id = args.send_only
        if workout_id.lower() == "latest":
            newest = api.get_workouts(start=0, limit=1)
            if not newest:
                raise SystemExit("You don't have any workouts in Garmin Connect yet.")
            workout_id = newest[0]["workoutId"]
            print(f"Newest workout: {newest[0]['workoutName']} ({workout_id})")
        send_to_watch(api, workout_id)
        return

    workout = build_workout(TEST_WORKOUT)
    if args.dry_run:
        print(json.dumps(workout.to_dict(), indent=2))
        return

    from garmin_connector.auth import connect

    api = connect()
    result = api.upload_strength_workout(workout)
    workout_id = result["workoutId"]
    print(f"Uploaded workout {workout_id}: https://connect.garmin.com/modern/workout/{workout_id}")

    if args.date:
        api.schedule_workout(workout_id, args.date)
        print(f"Scheduled for {args.date}.")
    if not args.no_send:
        send_to_watch(api, workout_id)


def send_to_watch(api, workout_id) -> None:
    device = api.get_device_last_used()
    api.push_workout_to_device(workout_id, device["userDeviceId"])
    name = device.get("lastUsedDeviceName") or device.get("deviceName") or "your watch"
    print(f"Sent to {name}. Sync the watch in the Garmin Connect app if it doesn't show up within a minute.")


if __name__ == "__main__":
    main()
