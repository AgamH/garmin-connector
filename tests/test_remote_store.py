from pathlib import Path

from garmin_connector import auth, users
from garmin_connector.remote_store import key_for
from garmin_connector.users import GarminClients, User

SEED = '{"di_token": "a.b.c", "di_refresh_token": "r", "di_client_id": "c"}'


class FakeStore:
    def __init__(self, data=None):
        self.data = dict(data or {})

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value):
        self.data[key] = value


class FakeClient:
    def __init__(self, tokens):
        self.tokens = tokens
        self.persisted = 0

    def dumps(self):
        return self.tokens

    def _persist_tokens(self):
        self.persisted += 1


class FakeApi:
    def __init__(self, tokens):
        self.client = FakeClient(tokens)


def setup(monkeypatch, store_data, login_tokens):
    saved_to_folder = []
    connects = []
    monkeypatch.setattr(auth, "save_tokens", lambda path, t: saved_to_folder.append((path, t)))

    def fake_connect(tokenstore, interactive, inline_tokens):
        connects.append((tokenstore, inline_tokens))
        return FakeApi(login_tokens)

    monkeypatch.setattr(users.auth, "connect", fake_connect)
    store = FakeStore(store_data)
    user = User("agam", "s" * 30, SEED, Path("/data/garmin/agam"))
    return GarminClients([user], store), store, saved_to_folder, connects


def test_newest_tokens_come_from_the_store(monkeypatch):
    clients, store, saved, connects = setup(monkeypatch, {key_for("agam"): "T1"}, "T1")
    clients.get("agam")
    assert saved == [(Path("/data/garmin/agam"), "T1")]
    assert connects == [(Path("/data/garmin/agam"), SEED)]


def test_refreshed_tokens_are_saved(monkeypatch):
    clients, store, _, _ = setup(monkeypatch, {key_for("agam"): "T1"}, "T1")
    api = clients.get("agam")
    api.client.tokens = "T2"  # Garmin refreshed the tokens
    api.client._persist_tokens()
    assert store.data[key_for("agam")] == "T2"
    assert api.client.persisted == 1  # the library's own save still runs


def test_first_start_saves_seed_tokens(monkeypatch):
    clients, store, saved, _ = setup(monkeypatch, {}, "SEEDED")
    clients.get("agam")
    assert saved == []
    assert store.data[key_for("agam")] == "SEEDED"


def test_bad_token_line_gets_a_clear_message(monkeypatch):
    import pytest

    monkeypatch.setattr(users.auth, "connect", lambda *a, **k: pytest.fail("should not connect"))
    for bad in ["eyJhbGciOi.not-json", '{"di_token": "x"}']:
        user = User("agam", "s" * 30, bad, Path("/nonexistent/agam"))
        with pytest.raises(RuntimeError, match="GARMIN_TOKENS_AGAM"):
            GarminClients([user], FakeStore()).get("agam")
