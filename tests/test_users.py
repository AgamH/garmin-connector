import socket
import threading
import time

import anyio
import pytest
import uvicorn

from mcp import Client

from garmin_connector import server
from garmin_connector.users import load_users, user_for_secret

A = "a" * 30
B = "b" * 30


def test_load_users():
    users = load_users({"MCP_SECRET_AGAM": A, "GARMIN_TOKENS_AGAM": "{}", "MCP_SECRET_DANA": B, "GARMINTOKENS": "/data/garmin"})
    assert [u.name for u in users] == ["agam", "dana"]
    assert str(users[0].tokenstore) == "/data/garmin/agam" and users[0].tokens == "{}"
    assert user_for_secret(users, B).name == "dana"
    assert user_for_secret(users, "nope") is None


def test_duplicate_secrets_are_refused():
    with pytest.raises(SystemExit):
        load_users({"MCP_SECRET_X": A, "MCP_SECRET_Y": A})


def test_short_secret_skips_only_that_person():
    users = load_users({"MCP_SECRET_AGAM": A, "MCP_SECRET_FRIEND": "placeholder"})
    assert [u.name for u in users] == ["agam"]


class Fake:
    def __init__(self, name):
        self.name = name

    def get_workouts(self, start, limit):
        return [{"workoutId": 1, "workoutName": f"{self.name}'s workout"}]


def test_each_secret_uses_its_own_garmin_account():
    users = load_users({"MCP_SECRET_AGAM": A, "MCP_SECRET_DANA": B})
    app = server.build_http_app(users, public=True)
    server.clients._clients = {"agam": Fake("agam"), "dana": Fake("dana")}

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    while not srv.started:
        time.sleep(0.05)

    async def names(secret):
        async with Client(f"http://127.0.0.1:{port}/mcp/{secret}") as c:
            r = await c.call_tool("list_workouts", {})
            return r.content[0].text

    try:
        import urllib.request

        assert urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz").read() == b"ok"
        assert "agam's workout" in anyio.run(names, A)
        assert "dana's workout" in anyio.run(names, B)
        with pytest.raises(Exception):
            anyio.run(names, "x" * 30)
    finally:
        srv.should_exit = True
        t.join(5)
