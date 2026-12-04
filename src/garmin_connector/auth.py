"""Signing in to Garmin Connect.

The first sign-in uses your email and password (plus a two-step verification
code if your account has it). After that, tokens are saved locally so later
runs don't need your password.

For a hosted server, put the saved tokens in the GARMIN_TOKENS environment
variable (see `python scripts/login.py --print-tokens`). On first start they
are copied into the token folder (GARMINTOKENS, e.g. a mounted disk) and from
then on read from there, because Garmin replaces the tokens as they refresh.
"""

from __future__ import annotations

import getpass
import os
from pathlib import Path

from garminconnect import Garmin
from garminconnect.client.tokens import token_file_path

DEFAULT_TOKENSTORE = Path(os.getenv("GARMINTOKENS", "~/.garminconnect")).expanduser()


def connect(
    tokenstore: Path = DEFAULT_TOKENSTORE,
    interactive: bool = True,
    inline_tokens: str | None = None,
) -> Garmin:
    """Return a signed-in Garmin client.

    Order: ``inline_tokens`` (default: the GARMIN_TOKENS environment variable),
    then saved tokens in ``tokenstore``, then email and password
    (GARMIN_EMAIL / GARMIN_PASSWORD, or asked for when ``interactive`` is True).
    """
    inline = (inline_tokens if inline_tokens is not None else os.getenv("GARMIN_TOKENS", "")).strip()
    if inline and not _has_tokens(tokenstore):
        try:
            _seed_tokens(tokenstore, inline)
        except OSError:
            # Nowhere to save refreshed tokens; use them straight from the variable.
            api = Garmin()
            api.login(inline)
            return api

    if _has_tokens(tokenstore):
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

    _make_private_dir(tokenstore)
    api = Garmin(
        email=email,
        password=password,
        prompt_mfa=(lambda: input("Garmin verification code: ").strip()) if interactive else None,
    )
    # Passing the tokenstore makes the library save tokens after sign-in.
    api.login(str(tokenstore))
    return api


def has_tokens(tokenstore: Path) -> bool:
    """Whether the token folder holds saved Garmin tokens."""
    return _has_tokens(tokenstore)


def _has_tokens(tokenstore: Path) -> bool:
    try:
        return token_file_path(str(tokenstore)).is_file()
    except (OSError, ValueError):
        return False


def _make_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass


def save_tokens(tokenstore: Path, tokens: str) -> None:
    """Write tokens (JSON from `dumps`) into the token folder, replacing any there."""
    _seed_tokens(tokenstore, tokens)


def _seed_tokens(tokenstore: Path, inline: str) -> None:
    """Save tokens from the GARMIN_TOKENS variable into the token folder."""
    _make_private_dir(tokenstore)
    seed = Garmin()
    seed.client.loads(inline)
    seed.client.dump(str(tokenstore))
