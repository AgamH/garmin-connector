import json


from garmin_connector import auth


def test_tokens_from_env_are_saved_once(tmp_path, monkeypatch):
    store = tmp_path / "garmin"
    tokens = {"di_token": "a.b.c", "di_refresh_token": "r1", "di_client_id": "cid"}
    monkeypatch.setenv("GARMIN_TOKENS", json.dumps(tokens))

    logins = []

    class FakeGarmin:
        def __init__(self, *a, **k):
            from garminconnect import Garmin

            self.client = Garmin().client

        def login(self, tokenstore=None):
            logins.append(tokenstore)

    monkeypatch.setattr(auth, "Garmin", FakeGarmin)

    auth.connect(store, interactive=False)
    assert auth._has_tokens(store)
    assert logins == [str(store)]  # logs in from the folder, so refreshes are saved there

    # A later start must not overwrite refreshed tokens with the old variable.
    saved = auth.token_file_path(str(store))
    saved.write_text(json.dumps({**tokens, "di_refresh_token": "r2"}))
    auth.connect(store, interactive=False)
    assert json.loads(saved.read_text())["di_refresh_token"] == "r2"
