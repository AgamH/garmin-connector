"""Keep Garmin sign-in tokens in Upstash Redis (free, no card).

Free hosts like Render wipe their files on every restart, but Garmin replaces
the sign-in tokens each time they refresh. Without somewhere to keep the new
ones, the connector would fall back to the original tokens and eventually be
signed out. Set UPSTASH_REDIS_REST_URL and UPSTASH_REDIS_REST_TOKEN to use it.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.request

log = logging.getLogger(__name__)


class UpstashStore:
    def __init__(self, url: str, token: str):
        self.url = url.rstrip("/")
        self.token = token

    @classmethod
    def from_env(cls) -> UpstashStore | None:
        url = os.getenv("UPSTASH_REDIS_REST_URL", "").strip()
        token = os.getenv("UPSTASH_REDIS_REST_TOKEN", "").strip()
        return cls(url, token) if url and token else None

    def _command(self, *args: str):
        req = urllib.request.Request(
            self.url,
            data=json.dumps(list(args)).encode(),
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read())
        if "error" in body:
            raise RuntimeError(f"Upstash error: {body['error']}")
        return body.get("result")

    def get(self, key: str) -> str | None:
        return self._command("GET", key)

    def set(self, key: str, value: str) -> None:
        self._command("SET", key, value)

    def delete(self, key: str) -> None:
        self._command("DEL", key)


def key_for(user: str) -> str:
    return f"garmin-connector:tokens:{user}"


def keep_tokens_in_sync(api, store: UpstashStore, user: str, last_saved: str | None) -> None:
    """Save the client's tokens now if they changed, and again after every refresh."""
    key = key_for(user)

    def save() -> None:
        try:
            store.set(key, api.client.dumps())
        except Exception as err:  # noqa: BLE001 - never fail a workout over this
            log.warning("Could not save refreshed Garmin tokens for %s: %s", user, err)

    if api.client.dumps() != last_saved:
        save()

    original = api.client._persist_tokens

    def persist_and_save() -> None:
        original()
        save()

    api.client._persist_tokens = persist_and_save
