"""Who is using the hosted connector.

Each person gets their own secret connector URL and their own Garmin sign-in.
Configure them with environment variables (Fly secrets):

    MCP_SECRET_AGAM=<long random string>     GARMIN_TOKENS_AGAM=<tokens from login.py --print-tokens>
    MCP_SECRET_DANA=<long random string>     GARMIN_TOKENS_DANA=<...>

Agam's connector URL is then https://<app>.fly.dev/mcp/<MCP_SECRET_AGAM>.
Each person's refreshed tokens are kept in GARMINTOKENS/<name>.

A single MCP_SECRET (+ GARMIN_TOKENS) still works and means one user, "default".
Running locally over stdio there is always one user, "default".
"""

from __future__ import annotations

import hmac
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

from garmin_connector import auth
from garmin_connector.remote_store import UpstashStore, keep_tokens_in_sync, key_for

MIN_SECRET_LENGTH = 24
DEFAULT_USER = "default"


@dataclass(frozen=True)
class User:
    name: str
    secret: str
    tokens: str | None  # GARMIN_TOKENS value to seed from, if any
    tokenstore: Path


def load_users(env: dict[str, str] | None = None) -> list[User]:
    env = dict(os.environ if env is None else env)
    base = Path(env.get("GARMINTOKENS", "~/.garminconnect")).expanduser()
    users = []
    for key, secret in env.items():
        m = re.fullmatch(r"MCP_SECRET_([A-Z0-9_]+)", key)
        if not m or not secret.strip():
            continue
        name = m.group(1).lower()
        users.append(User(name, secret.strip(), env.get(f"GARMIN_TOKENS_{m.group(1)}"), base / name))
    if env.get("MCP_SECRET", "").strip():
        users.append(User(DEFAULT_USER, env["MCP_SECRET"].strip(), env.get("GARMIN_TOKENS"), base))

    valid = []
    for u in users:
        if len(u.secret) < MIN_SECRET_LENGTH:
            # Skip this person rather than taking the connector down for everyone.
            print(f"WARNING: skipping '{u.name}': their secret must be at least {MIN_SECRET_LENGTH} characters.", flush=True)
        else:
            valid.append(u)
    users = valid
    secrets = [u.secret for u in users]
    if len(set(secrets)) != len(secrets):
        raise SystemExit("Each person needs a different secret.")
    return sorted(users, key=lambda u: u.name)


def user_for_secret(users: list[User], secret: str) -> User | None:
    for u in users:
        if hmac.compare_digest(u.secret.encode(), secret.encode()):
            return u
    return None


class GarminClients:
    """One signed-in Garmin client per person, created on first use."""

    def __init__(self, users: list[User] | None = None, store: UpstashStore | None = None):
        self._users = {u.name: u for u in (users or [])}
        self._clients: dict[str, object] = {}
        self._lock = threading.Lock()
        self._store = store

    def get(self, name: str = DEFAULT_USER):
        with self._lock:
            if name not in self._clients:
                self._clients[name] = self._connect(name)
            return self._clients[name]

    def forget(self, name: str) -> None:
        """Drop a cached client, e.g. after that person signs in again."""
        with self._lock:
            self._clients.pop(name, None)

    def _connect(self, name: str):
        user = self._users.get(name)
        web = name.startswith("web-")
        if web:
            tokenstore, inline = auth.DEFAULT_TOKENSTORE / name, ""
        else:
            tokenstore = user.tokenstore if user else auth.DEFAULT_TOKENSTORE
            inline = (user.tokens or "") if user else None

        saved = self._store.get(key_for(name)) if self._store else None
        if web and not saved:
            raise RuntimeError("Your Garmin sign-in is missing. Sign in again on the connector's /connect page.")
        if saved:
            # Newest tokens win over the folder (wiped on restart) and the variable (stale).
            auth.save_tokens(tokenstore, saved)

        if user and user.tokens and not saved and not auth.has_tokens(tokenstore):
            check_token_line(name, user.tokens)
        if user and not saved and not user.tokens and not auth.has_tokens(tokenstore):
            raise RuntimeError(
                f"No Garmin sign-in for '{name}'. Run `python scripts/login.py --print-tokens` "
                f"and set GARMIN_TOKENS_{name.upper()} on the host."
            )
        api = auth.connect(tokenstore, interactive=False, inline_tokens=inline)
        if self._store:
            keep_tokens_in_sync(api, self._store, name, saved)
        return api


def check_token_line(name: str, tokens: str) -> None:
    """Explain clearly when GARMIN_TOKENS_<NAME> isn't the line login.py printed."""
    import json

    hint = (
        f"GARMIN_TOKENS_{name.upper()} isn't the Garmin sign-in line. Run "
        "`python scripts/login.py --print-tokens` and paste the whole last line, "
        'which starts with {"di_token":'
    )
    try:
        data = json.loads(tokens)
    except ValueError:
        raise RuntimeError(hint) from None
    if not isinstance(data, dict) or not data.get("di_token") or not data.get("di_refresh_token"):
        raise RuntimeError(hint)
