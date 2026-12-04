"""Signing in to Garmin Connect.

The first sign-in uses your email and password (plus a two-step verification
code if your account has it). After that, tokens are saved locally so later
runs don't need your password.

For a hosted server, put the saved tokens in the GARMIN_TOKENS environment
variable instead (see `python scripts/login.py --print-tokens`).
"""

from __future__ import annotations

import getpass
import os
from pathlib import Path

from garminconnect import Garmin

DEFAULT_TOKENSTORE = Path(os.getenv("GARMINTOKENS", "~/.garminconnect")).expanduser()


def connect(tokenstore: Path = DEFAULT_TOKENSTORE, interactive: bool = True) -> Garmin:
    """Return a signed-in Garmin client.

    Order: tokens in the GARMIN_TOKENS environment variable, then saved tokens
    in ``tokenstore``, then email and password (GARMIN_EMAIL / GARMIN_PASSWORD,
    or asked for when ``interactive`` is True).
    """
    inline = os.getenv("GARMIN_TOKENS", "").strip()
    if inline:
        api = Garmin()
        api.login(inline)
        return api

    if tokenstore.exists():
        try:
            api = Garmin()
            api.login(str(tokenstore))
            return api
        except Exception:  # noqa: BLE001 - fall back to a fresh sign-in
            if not interactive:
                raise

    email = os.getenv("GARMIN_EMAIL")
    password = os.getenv("GARMIN_PASSWORD")
    if interactive:
        email = email or input("Garmin email: ").strip()
        password = password or getpass.getpass("Garmin password: ")
    if not email or not password:
        raise RuntimeError(
            "Not signed in to Garmin. Run `python scripts/login.py` once on your computer."
        )

    tokenstore.mkdir(parents=True, exist_ok=True)
    try:
        tokenstore.chmod(0o700)
    except OSError:
        pass
    api = Garmin(
        email=email,
        password=password,
        prompt_mfa=(lambda: input("Garmin verification code: ").strip()) if interactive else None,
    )
    # Passing the tokenstore makes the library save tokens after sign-in.
    api.login(str(tokenstore))
    return api
