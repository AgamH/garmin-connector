"""Signing in to Garmin Connect.

The first sign-in uses your email and password (plus a two-step verification
code if your account has it). After that, tokens are saved locally so later
runs don't need your password.
"""

from __future__ import annotations

import getpass
import os
from pathlib import Path

from garminconnect import Garmin

DEFAULT_TOKENSTORE = Path(os.getenv("GARMINTOKENS", "~/.garminconnect")).expanduser()


def connect(tokenstore: Path = DEFAULT_TOKENSTORE, interactive: bool = True) -> Garmin:
    """Return a signed-in Garmin client.

    Tries saved tokens first. If there are none (or they've expired), signs in
    with GARMIN_EMAIL / GARMIN_PASSWORD from the environment, or asks for them
    when ``interactive`` is True.
    """
    if tokenstore.exists():
        try:
            api = Garmin()
            api.login(str(tokenstore))
            return api
        except Exception:  # noqa: BLE001 - fall back to a fresh sign-in
            pass

    email = os.getenv("GARMIN_EMAIL")
    password = os.getenv("GARMIN_PASSWORD")
    if interactive:
        email = email or input("Garmin email: ").strip()
        password = password or getpass.getpass("Garmin password: ")
    if not email or not password:
        raise RuntimeError(
            "No saved Garmin tokens. Run `python scripts/login.py` once, "
            "or set GARMIN_EMAIL and GARMIN_PASSWORD."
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
