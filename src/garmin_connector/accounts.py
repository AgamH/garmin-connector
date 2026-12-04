"""People who signed up on the web page, kept in Upstash.

Each person has a private connector link /mcp/<secret>. Only a hash of the
secret is stored, so the database alone can't be turned into working links.

    garmin-connector:link:<sha256(secret)>  -> account id
    garmin-connector:account:<account id>   -> {"name": ..., "link_hash": ...}
    garmin-connector:tokens:<account id>    -> Garmin tokens (see remote_store)
"""

from __future__ import annotations

import hashlib
import json
import secrets

from garmin_connector.remote_store import UpstashStore, key_for

PREFIX = "garmin-connector"


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def account_id_for(garmin_identity: str) -> str:
    """Stable id per Garmin account, so signing in again updates the same person."""
    return "web-" + hashlib.sha256(garmin_identity.encode()).hexdigest()[:16]


class Accounts:
    def __init__(self, store: UpstashStore):
        self.store = store

    def lookup(self, secret: str) -> str | None:
        """Account id for a connector link secret, or None."""
        return self.store.get(f"{PREFIX}:link:{_hash(secret)}")

    def sign_in(self, account_id: str, name: str, tokens: str) -> str:
        """Save Garmin tokens and issue a new private link secret.

        Signing in again replaces the old link, so a leaked link can be revoked
        by simply signing in again.
        """
        old = self.store.get(f"{PREFIX}:account:{account_id}")
        if old:
            old_hash = json.loads(old).get("link_hash")
            if old_hash:
                self.store.delete(f"{PREFIX}:link:{old_hash}")

        secret = secrets.token_urlsafe(32)
        self.store.set(key_for(account_id), tokens)
        self.store.set(f"{PREFIX}:account:{account_id}", json.dumps({"name": name, "link_hash": _hash(secret)}))
        self.store.set(f"{PREFIX}:link:{_hash(secret)}", account_id)
        return secret
