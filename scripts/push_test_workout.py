"""Step 1 check: upload one strength workout to Garmin Connect.

    python scripts/push_test_workout.py --dry-run          # just print the JSON
    python scripts/push_test_workout.py                    # upload it
    python scripts/push_test_workout.py --date 2026-12-06  # upload and put it on your calendar

After uploading, sync your watch in the Garmin Connect app. A scheduled
workout shows up under Training > Workouts (or on that day's calendar).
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
    args = parser.parse_args()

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
    print("Now sync your watch in the Garmin Connect app to get it on the watch.")


if __name__ == "__main__":
    main()
