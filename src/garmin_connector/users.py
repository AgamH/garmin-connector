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

    for u in users:
        if len(u.secret) < MIN_SECRET_LENGTH:
            raise SystemExit(f"The secret for '{u.name}' must be at least {MIN_SECRET_LENGTH} characters.")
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

    def __init__(self, users: list[User] | None = None):
        self._users = {u.name: u for u in (users or [])}
        self._clients: dict[str, object] = {}
        self._lock = threading.Lock()

    def get(self, name: str = DEFAULT_USER):
        with self._lock:
            if name not in self._clients:
                user = self._users.get(name)
                if user is None:
                    self._clients[name] = auth.connect(interactive=False)
                else:
                    self._clients[name] = auth.connect(user.tokenstore, interactive=False, inline_tokens=user.tokens or "")
            return self._clients[name]
