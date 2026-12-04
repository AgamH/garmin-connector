"""Sign in to Garmin once and save tokens to ~/.garminconnect.

    python scripts/login.py                 # sign in and save tokens
    python scripts/login.py --print-tokens  # also print them, for a hosted server's GARMIN_TOKENS secret
"""

import argparse

from garmin_connector.auth import DEFAULT_TOKENSTORE, connect

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--print-tokens", action="store_true", help="print tokens as one line (keep them secret)")
    args = parser.parse_args()
    api = connect()
    print(f"Signed in as {api.get_full_name()}. Tokens saved in {DEFAULT_TOKENSTORE}.")
    if args.print_tokens:
        print(api.client.dumps())
