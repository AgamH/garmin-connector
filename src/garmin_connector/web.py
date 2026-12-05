"""Sign-in page: people connect their Garmin account in the browser.

GET  /connect      form: invite code, Garmin email and password
POST /connect      signs in to Garmin; asks for the two-step code if needed
POST /connect/mfa  finishes sign-in with the code

On success the page shows that person's private connector link. Their
password is used once to sign in and is never stored; only Garmin's tokens
are kept (in Upstash). Turned on by setting SIGNUP_CODE (the invite code you
give to friends) and the Upstash settings.
"""

from __future__ import annotations

import hmac
import html
import os
import secrets
import threading
import time
from typing import Callable

import anyio
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse
from starlette.routing import Route

from garmin_connector.accounts import Accounts, account_id_for

PENDING_TTL = 10 * 60
MAX_FAILURES_PER_HOUR = 10


def _garmin_cls():
    from garminconnect import Garmin

    return Garmin


class SignInFlow:
    """Talks to Garmin. Kept separate so tests can swap it out."""

    def start(self, email: str, password: str):
        """Return ("done", tokens) or ("mfa", (api, state))."""
        Garmin = _garmin_cls()
        api = Garmin(email=email, password=password, return_on_mfa=True)
        status, state = api.login()
        if status == "needs_mfa":
            return "mfa", (api, state)
        return "done", api.client.dumps()

    def finish_mfa(self, pending, code: str) -> str:
        api, state = pending
        api.resume_login(state, code)
        return api.client.dumps()

    def identify(self, tokens: str) -> tuple[str, str]:
        """(stable Garmin identity, display name) for a set of tokens."""
        api = _garmin_cls()()
        api.login(tokens)
        identity = api.display_name or api.get_full_name()
        return identity, api.get_full_name() or identity


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
:root {{ --bg:#f6f7f9; --card:#fff; --text:#1c1f24; --muted:#5d6570; --accent:#0b6bcb; --border:#d9dde3; --err:#b42318; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#111418; --card:#1a1f25; --text:#e8eaed; --muted:#9aa3ad; --accent:#5aa9ff; --border:#2c333b; --err:#ff8a80; }} }}
body {{ margin:0; background:var(--bg); color:var(--text); font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif; }}
main {{ max-width:440px; margin:48px auto; padding:0 16px; }}
.card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:24px; }}
h1 {{ font-size:22px; margin:0 0 8px; }}
p {{ color:var(--muted); margin:0 0 16px; }}
label {{ display:block; font-weight:600; margin:14px 0 6px; }}
input {{ width:100%; box-sizing:border-box; padding:10px 12px; border:1px solid var(--border); border-radius:8px; background:var(--bg); color:var(--text); font-size:16px; }}
button {{ margin-top:20px; width:100%; padding:11px; border:0; border-radius:8px; background:var(--accent); color:#fff; font-size:16px; font-weight:600; cursor:pointer; }}
.err {{ color:var(--err); font-weight:600; }}
code {{ display:block; word-break:break-all; background:var(--bg); border:1px solid var(--border); border-radius:8px; padding:12px; font-size:14px; }}
ol {{ color:var(--muted); padding-left:20px; }}
</style></head>
<body><main><div class="card">{body}</div></main></body></html>""",
        status_code=status,
    )


def _form(error: str = "") -> HTMLResponse:
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return _page(
        "Connect Garmin",
        f"""<h1>Connect your Garmin</h1>
<p>Sign in once so Claude can create strength workouts and send them to your watch.
Your password is only used to sign in and is never saved.</p>{err}
<form method="post" action="/connect">
<label for="code">Invite code</label><input id="code" name="code" required autocomplete="off">
<label for="email">Garmin email</label><input id="email" name="email" type="email" required autocomplete="username">
<label for="password">Garmin password</label><input id="password" name="password" type="password" required autocomplete="current-password">
<button type="submit">Sign in to Garmin</button></form>""",
        400 if error else 200,
    )


def _mfa_form(pending_id: str, error: str = "") -> HTMLResponse:
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return _page(
        "Garmin verification code",
        f"""<h1>Enter your verification code</h1>
<p>Garmin sent a code to your email or phone.</p>{err}
<form method="post" action="/connect/mfa">
<input type="hidden" name="pending" value="{html.escape(pending_id)}">
<label for="mfa">Code</label><input id="mfa" name="mfa" inputmode="numeric" autocomplete="one-time-code" required>
<button type="submit">Finish</button></form>""",
    )


def _success(name: str, link: str) -> HTMLResponse:
    return _page(
        "Garmin connected",
        f"""<h1>You're connected, {html.escape(name)}</h1>
<p>This is your private connector link. Treat it like a password.</p>
<code>{html.escape(link)}</code>
<ol><li>In Claude, open Settings &gt; Connectors &gt; Add custom connector.</li>
<li>Name it Garmin Connector, paste the link and leave sign-in (OAuth) empty.</li>
<li>Ask Claude for a workout, or how you slept.</li></ol>
<p>Signing in here again gives you a new link and turns off the old one.</p>""",
    )


class Limiter:
    def __init__(self):
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def blocked(self, ip: str) -> bool:
        with self._lock:
            now = time.time()
            recent = [t for t in self._fails.get(ip, []) if now - t < 3600]
            self._fails[ip] = recent
            return len(recent) >= MAX_FAILURES_PER_HOUR

    def fail(self, ip: str) -> None:
        with self._lock:
            self._fails.setdefault(ip, []).append(time.time())


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() or (request.client.host if request.client else "?")


def _base_url(request: Request) -> str:
    configured = os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL")
    if configured:
        return configured.rstrip("/")
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return f"{proto}://{request.url.netloc}"


def build_signin_app(accounts: Accounts, signup_code: str, on_signed_in: Callable[[str], None], flow: SignInFlow | None = None) -> Starlette:
    flow = flow or SignInFlow()
    pending: dict[str, tuple[float, object]] = {}
    limiter = Limiter()

    async def complete(request: Request, tokens: str) -> HTMLResponse:
        identity, name = await anyio.to_thread.run_sync(flow.identify, tokens)
        account_id = account_id_for(identity)
        secret = await anyio.to_thread.run_sync(accounts.sign_in, account_id, name, tokens)
        on_signed_in(account_id)
        return _success(name, f"{_base_url(request)}/mcp/{secret}")

    async def connect(request: Request):
        if request.method == "GET":
            return _form()
        ip = _client_ip(request)
        if limiter.blocked(ip):
            return _page("Too many attempts", "<h1>Too many attempts</h1><p>Try again in an hour.</p>", 429)
        form = await request.form()
        if not hmac.compare_digest(str(form.get("code", "")).strip().encode(), signup_code.encode()):
            limiter.fail(ip)
            return _form("That invite code isn't right.")
        try:
            kind, result = await anyio.to_thread.run_sync(flow.start, str(form.get("email", "")).strip(), str(form.get("password", "")))
        except Exception as err:  # noqa: BLE001
            limiter.fail(ip)
            return _form(_explain(err))
        if kind == "mfa":
            for k in [k for k, (t, _) in pending.items() if time.time() - t > PENDING_TTL]:
                pending.pop(k, None)
            pending_id = secrets.token_urlsafe(24)
            pending[pending_id] = (time.time(), result)
            return _mfa_form(pending_id)
        return await complete(request, result)

    async def connect_mfa(request: Request):
        ip = _client_ip(request)
        if limiter.blocked(ip):
            return _page("Too many attempts", "<h1>Too many attempts</h1><p>Try again in an hour.</p>", 429)
        form = await request.form()
        pending_id = str(form.get("pending", ""))
        entry = pending.get(pending_id)
        if not entry or time.time() - entry[0] > PENDING_TTL:
            pending.pop(pending_id, None)
            return _form("That took too long. Please sign in again.")
        try:
            tokens = await anyio.to_thread.run_sync(flow.finish_mfa, entry[1], str(form.get("mfa", "")).strip())
        except Exception:  # noqa: BLE001
            limiter.fail(ip)
            return _mfa_form(pending_id, "Garmin didn't accept that code. Try again.")
        pending.pop(pending_id, None)
        return await complete(request, tokens)

    async def healthz(_: Request):
        return PlainTextResponse("ok")

    return Starlette(
        routes=[
            Route("/healthz", healthz),
            Route("/connect", connect, methods=["GET", "POST"]),
            Route("/connect/mfa", connect_mfa, methods=["POST"]),
        ]
    )


def _explain(err: Exception) -> str:
    text = f"{type(err).__name__}: {err}"
    if "Authentication" in type(err).__name__ or "401" in text:
        return "Garmin didn't accept that email or password."
    if "429" in text or "TooManyRequests" in text:
        return "Garmin is limiting sign-ins right now. Wait a few minutes and try again."
    return "Garmin sign-in failed. Try again in a few minutes."
