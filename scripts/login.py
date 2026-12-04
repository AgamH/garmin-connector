"""Sign in to Garmin once and save tokens to ~/.garminconnect."""

from garmin_connector.auth import DEFAULT_TOKENSTORE, connect

if __name__ == "__main__":
    api = connect()
    print(f"Signed in as {api.get_full_name()}. Tokens saved in {DEFAULT_TOKENSTORE}.")
