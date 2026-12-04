import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import anyio
import pytest
import uvicorn

from mcp import Client

from garmin_connector import server
from garmin_connector.accounts import account_id_for

CODE = "let-me-in"


class FakeStore:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value):
        self.data[key] = value

    def delete(self, key):
        self.data.pop(key, None)


class FakeFlow:
    def __init__(self, mfa=False):
        self.mfa = mfa

    def start(self, email, password):
        if password != "right":
            raise RuntimeError("GarminConnectAuthenticationError: 401")
        return ("mfa", "state") if self.mfa else ("done", '{"di_token":"t"}')

    def finish_mfa(self, pending, code):
        if code != "123456":
            raise RuntimeError("bad code")
        return '{"di_token":"t"}'

    def identify(self, tokens):
        return "dana-display", "Dana"


class FakeGarmin:
    def get_workouts(self, start, limit):
        return [{"workoutId": 1, "workoutName": "Dana's workout"}]


@pytest.fixture
def running(monkeypatch):
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    servers = []

    def start(flow):
        store = FakeStore()
        app = server.build_http_app([], public=True, store=store, signup_code=CODE, flow=flow)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        threading.Thread(target=srv.run, daemon=True).start()
        while not srv.started:
            time.sleep(0.05)
        servers.append(srv)
        return f"http://127.0.0.1:{port}", store

    yield start
    for srv in servers:
        srv.should_exit = True


def post(url, **fields):
    data = urllib.parse.urlencode(fields).encode()
    try:
        with urllib.request.urlopen(url, data=data) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def link_in(page):
    return re.search(r"<code>([^<]+)</code>", page).group(1)


def list_names(link):
    async def go():
        async with Client(link) as c:
            return (await c.call_tool("list_workouts", {})).content[0].text

    return anyio.run(go)


def test_sign_in_page_creates_a_working_private_link(running):
    base, store = running(FakeFlow())
    assert urllib.request.urlopen(base + "/connect").status == 200

    status, page = post(base + "/connect", code="wrong", email="d@x.com", password="right")
    assert status == 400 and "invite code" in page

    status, page = post(base + "/connect", code=CODE, email="d@x.com", password="nope")
    assert "email or password" in page

    status, page = post(base + "/connect", code=CODE, email="d@x.com", password="right")
    assert status == 200 and "Dana" in page
    link = link_in(page)
    assert link.startswith(base + "/mcp/")
    assert "right" not in str(store.data)  # the password is never stored

    account = account_id_for("dana-display")
    assert store.data[f"garmin-connector:tokens:{account}"] == '{"di_token":"t"}'
    server.clients._clients[account] = FakeGarmin()
    assert "Dana's workout" in list_names(link)

    # Signing in again issues a new link and turns off the old one.
    _, page = post(base + "/connect", code=CODE, email="d@x.com", password="right")
    new_link = link_in(page)
    assert new_link != link
    server.clients._clients[account] = FakeGarmin()
    assert "Dana's workout" in list_names(new_link)
    with pytest.raises(Exception):
        list_names(link)


def test_two_step_code(running):
    base, _ = running(FakeFlow(mfa=True))
    _, page = post(base + "/connect", code=CODE, email="d@x.com", password="right")
    pending = re.search(r'name="pending" value="([^"]+)"', page).group(1)

    _, page = post(base + "/connect/mfa", pending=pending, mfa="000000")
    assert "accept that code" in page

    _, page = post(base + "/connect/mfa", pending=pending, mfa="123456")
    assert "/mcp/" in link_in(page)


def test_unknown_paths_are_not_found(running):
    base, _ = running(FakeFlow())
    for path in ["/", "/mcp", "/mcp/" + "x" * 40, "/admin"]:
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(base + path)
        assert err.value.code == 404
