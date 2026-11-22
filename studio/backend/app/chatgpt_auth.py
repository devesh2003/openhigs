"""Sign in with ChatGPT with plan usage: the studio's OAuth tokens for running Director requests on the
user's ChatGPT Plus/Pro plan, through OpenAI's flow for open-source, locally hosted apps
(https://developers.openai.com/siwc/token-sharing-open-source).

    python -m app.chatgpt_auth login     # prints the sign-in URL, then takes the redirected address back
    python -m app.chatgpt_auth status | logout

The first sign-in registers this studio as a client (`dynamic_agent_client`); later sign-ins reuse the
issued `oaiapp_...` client ID. The callback is a loopback URL on the studio's own port, so the browser
has to reach 127.0.0.1:<STUDIO_PORT> on this machine (an SSH or Cursor port forward); otherwise the
address the browser was sent to is pasted back. Access tokens last an hour and refresh tokens are
replaced on every refresh, so refreshes are serialized across processes. Tokens stay in
DATA_DIR/chatgpt_auth.json (0600) and never reach logs or the browser.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import fcntl
import hashlib
import json
import logging
import os
import secrets
import sys
import time
import uuid
import weakref
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
import jwt
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from . import config

log = logging.getLogger("studio.chatgpt")

ISSUER = "https://auth.openai.com"
API = "https://api.openai.com/v1"   # also the OAuth resource the plan-usage grant is for
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
REGISTER_CLIENT = "dynamic_agent_client"
APP_NAME = "OpenHigs Studio"
CALLBACK_PATH = "/auth/callback"
USAGE_URL = "https://chatgpt.com/settings/usage"
REFRESH_MARGIN_S = 300
MODELS_TTL_S = 600
LOGIN_TTL_S = 900
LOCK_WAIT_S = 60.0
FILE = config.DATA_DIR / "chatgpt_auth.json"
DATA_LOCK = config.DATA_DIR / "chatgpt_auth.lock"
REFRESH_LOCK = config.DATA_DIR / "chatgpt_auth.refresh.lock"
TOKEN_KEYS = ("access_token", "refresh_token", "id_token", "expires_at", "earliest_refresh_at", "scope")
# Refresh errors after which the token set is unusable: sign in again with the saved client ID.
DEAD_REFRESH = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                "refresh_token_invalidated", "refresh_token_reused"}
# The documented endpoints, used while discovery is unreachable.
ENDPOINTS = {"authorization_endpoint": f"{ISSUER}/api/accounts/authorize",
             "token_endpoint": f"{ISSUER}/api/accounts/oauth/token",
             "revocation_endpoint": f"{ISSUER}/api/accounts/oauth/revoke",
             "jwks_uri": f"{ISSUER}/.well-known/jwks.json"}


class AuthError(RuntimeError):
    """No usable token. `signin`: only signing in again helps (otherwise the failure is temporary)."""

    def __init__(self, message: str, signin: bool = False) -> None:
        super().__init__(message)
        self.signin = signin


class TokenError(AuthError):
    def __init__(self, message: str, code: str, status: int) -> None:
        super().__init__(message)
        self.code, self.status = code, status


# ---------------------------------------------------------------- credential file

def _load() -> dict[str, Any]:
    try:
        d = json.loads(FILE.read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _save(d: dict[str, Any]) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(d, f, indent=1)
    os.chmod(tmp, 0o600)
    tmp.replace(FILE)


@contextlib.contextmanager
def _data_lock():
    """Held only around a read-modify-write of the file, never across an await."""
    DATA_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with open(DATA_LOCK, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _update(fn: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    with _data_lock():
        d = _load()
        fn(d)
        _save(d)
    return d


@contextlib.asynccontextmanager
async def _refresh_file_lock():
    """One refresh at a time across processes (the studio and the CLI): a rotating refresh token used
    twice invalidates the session."""
    REFRESH_LOCK.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + LOCK_WAIT_S
    with open(REFRESH_LOCK, "a") as f:
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise AuthError("another process has been refreshing the ChatGPT token for a minute")
                await asyncio.sleep(0.1)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def host_id() -> str:
    """This machine's stable, opaque `ext_agent_host_id`."""
    d = _load()
    if d.get("host_id"):
        return d["host_id"]

    def make(x: dict[str, Any]) -> None:
        x.setdefault("host_id", f"urn:uuid:{uuid.uuid4()}")
    return _update(make)["host_id"]


def _clear_tokens(reason: str | None, forget_client: bool = False) -> None:
    def clear(d: dict[str, Any]) -> None:
        for k in TOKEN_KEYS + (("client_id",) if forget_client else ()):
            d.pop(k, None)
        d.pop("paused", None)
        if reason:
            d["needs_sign_in"] = reason
        else:
            d.pop("needs_sign_in", None)
    _update(clear)
    _models.clear()


# ---------------------------------------------------------------- status

def redirect_uri() -> str:
    return f"http://127.0.0.1:{config.STUDIO_PORT}{CALLBACK_PATH}"


def status() -> dict[str, Any]:
    d = _load()
    signed = bool(d.get("access_token") and d.get("refresh_token"))
    return {"signedIn": signed, "email": d.get("email") if signed else None,
            "planUsage": signed and PLAN_SCOPE in str(d.get("scope") or "").split(),
            "paused": d.get("paused") if signed else None, "needsSignIn": d.get("needs_sign_in"),
            "registered": bool(d.get("client_id")), "usageUrl": USAGE_URL, "redirectUri": redirect_uri()}


def plan_ready() -> bool:
    """Signed in with plan usage granted and not paused: Director requests may use the plan."""
    s = status()
    return bool(s["planUsage"] and not s["paused"])


def pause(reason: str, code: str = "") -> None:
    """Stop sending requests on the plan (usage limit, eligibility, rejected sign-in) until resumed."""
    def mark(d: dict[str, Any]) -> None:
        d["paused"] = {"reason": reason, "code": code, "at": time.time()}
    _update(mark)
    log.warning("ChatGPT plan paused: %s (%s)", reason, code or "no code")


def resume() -> dict[str, Any]:
    _update(lambda d: d.pop("paused", None))
    _models.clear()
    return status()


# ---------------------------------------------------------------- OAuth

_endpoints: dict[str, str] | None = None
_jwks: dict[str, jwt.PyJWKClient] = {}
_pending: dict[str, dict[str, Any]] = {}   # state -> verifier, nonce, redirect URI, client ID


async def endpoints() -> dict[str, str]:
    global _endpoints
    if _endpoints is None:
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.get(f"{ISSUER}/.well-known/openid-configuration")
            r.raise_for_status()
            found = r.json()
            _endpoints = {k: str(found.get(k) or v) for k, v in ENDPOINTS.items()}
        except (httpx.HTTPError, ValueError) as e:
            log.warning("OpenID discovery failed (%s); using the documented endpoints", e)
            return dict(ENDPOINTS)
    return _endpoints


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


async def start_login() -> str:
    """The authorize URL for a fresh attempt: first registration, or the saved client ID with the
    retained hints. The URL may carry the ID token as a hint: hand it to the browser only."""
    d = _load()
    verifier, challenge = _pkce()
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    q = {"response_type": "code", "redirect_uri": redirect_uri(), "scope": SCOPES, "resource": API,
         "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256",
         "ext_agent_host_id": host_id()}
    if d.get("client_id"):
        q["client_id"] = d["client_id"]
        if d.get("id_token"):
            q["id_token_hint"] = d["id_token"]
        if d.get("email"):
            q["login_hint"] = d["email"]
    else:
        q.update(client_id=REGISTER_CLIENT, agent_name_hint=APP_NAME)
    now = time.time()
    for k in [k for k, v in _pending.items() if now - v["at"] > LOGIN_TTL_S]:
        del _pending[k]
    _pending[state] = {"verifier": verifier, "nonce": nonce, "redirect_uri": q["redirect_uri"],
                       "client_id": q["client_id"], "at": now}
    return f"{(await endpoints())['authorization_endpoint']}?{urlencode(q)}"


def _error_of(body: Any) -> tuple[str, str]:
    """(code, description) of an OAuth or API error body."""
    if not isinstance(body, dict):
        return "", ""
    err = body.get("error")
    if isinstance(err, dict):
        return str(err.get("code") or err.get("type") or ""), str(err.get("message") or "")
    return str(err or ""), str(body.get("error_description") or body.get("detail") or "")


async def _token_request(data: dict[str, str]) -> dict[str, Any]:
    url = (await endpoints())["token_endpoint"]
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(url, data=data, headers={"Accept": "application/json"})
    except httpx.HTTPError as e:
        raise AuthError(f"could not reach the OpenAI sign-in server ({e.__class__.__name__})") from e
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code == 200 and isinstance(body, dict) and body.get("access_token"):
        return body
    code, desc = _error_of(body)
    raise TokenError(f"OpenAI sign-in server: HTTP {r.status_code} {code} {desc}".strip(), code, r.status_code)


def _jwk_client(uri: str) -> jwt.PyJWKClient:
    if uri not in _jwks:
        _jwks[uri] = jwt.PyJWKClient(uri, cache_keys=True)
    return _jwks[uri]


async def _verify_id_token(token: str | None, client_id: str, nonce: str) -> dict[str, Any]:
    if not token:
        raise AuthError("the sign-in response has no ID token")
    uri = (await endpoints())["jwks_uri"]

    def verify() -> dict[str, Any]:
        key = _jwk_client(uri).get_signing_key_from_jwt(token).key
        return jwt.decode(token, key, algorithms=["RS256"], audience=client_id, issuer=ISSUER,
                          options={"require": ["exp", "iat", "iss", "aud", "sub"]})
    try:
        claims = await asyncio.to_thread(verify)
    except jwt.PyJWTError as e:
        raise AuthError(f"the ID token did not validate ({e})") from e
    if claims.get("nonce") != nonce:
        raise AuthError("the ID token's nonce does not match this sign-in")
    return claims


async def finish_login(params: dict[str, str]) -> dict[str, Any]:
    """The callback's query: exchange the code, validate the ID token and the granted scopes, save."""
    if params.get("error"):
        raise AuthError(f"Sign-in was not completed: {params.get('error_description') or params['error']}")
    p = _pending.pop(params.get("state") or "", None)
    if p is None or time.time() - p["at"] > LOGIN_TTL_S:
        raise AuthError("This sign-in is unknown here or expired. Start it again from the studio, or paste this "
                        "page's address where you started it (`python -m app.chatgpt_auth login`).")
    if not params.get("code"):
        raise AuthError("The callback carries no authorization code.")
    client_id = params.get("client_id") or p["client_id"]
    if client_id == REGISTER_CLIENT:
        raise AuthError("The callback did not return the issued client ID; start the sign-in again.")
    tok = await _token_request({"grant_type": "authorization_code", "client_id": client_id, "code": params["code"],
                                "code_verifier": p["verifier"], "redirect_uri": p["redirect_uri"], "resource": API})
    claims = await _verify_id_token(tok.get("id_token"), client_id, p["nonce"])
    scope = str(tok.get("scope") or "")

    def save(d: dict[str, Any]) -> None:
        d.update(client_id=client_id, access_token=tok["access_token"], refresh_token=tok.get("refresh_token"),
                 id_token=tok["id_token"], expires_at=time.time() + float(tok.get("expires_in") or 3600),
                 earliest_refresh_at=tok.get("earliest_refresh_at"), scope=scope, email=claims.get("email"),
                 sub=claims.get("sub"), signed_in_at=time.time())
        d.pop("paused", None)
        d.pop("needs_sign_in", None)
    _update(save)
    _models.clear()
    log.info("signed in with ChatGPT as %s; plan usage %s", claims.get("email") or claims.get("sub"),
             "granted" if PLAN_SCOPE in scope.split() else "not granted")
    return status()


async def finish_from_url(url: str) -> dict[str, Any]:
    """The pasted address the browser was redirected to (no port forward to this machine)."""
    query = parse_qs(urlparse(url.strip()).query)
    return await finish_login({k: v[0] for k, v in query.items() if v})


def _fresh(d: dict[str, Any]) -> bool:
    return bool(d.get("access_token")) and float(d.get("expires_at") or 0) - time.time() > REFRESH_MARGIN_S


_refresh_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()


def _refresh_lock() -> asyncio.Lock:
    return _refresh_locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())


async def access_token(force_refresh: bool = False) -> str:
    """A valid access token, refreshed near expiry or (force_refresh) after the API rejected it."""
    d = _load()
    if not (d.get("access_token") and d.get("refresh_token")):
        raise AuthError(d.get("needs_sign_in") or "Not signed in with ChatGPT.", signin=True)
    if not force_refresh and _fresh(d):
        return d["access_token"]
    stale = d["access_token"]
    async with _refresh_lock(), _refresh_file_lock():
        d = _load()
        if d.get("access_token") and d["access_token"] != stale and _fresh(d):
            return d["access_token"]   # another task or process refreshed meanwhile
        if not force_refresh and _fresh(d):
            return d["access_token"]
        if not force_refresh and float(d.get("earliest_refresh_at") or 0) > time.time() \
                and float(d.get("expires_at") or 0) > time.time():
            return d["access_token"]
        return await _refresh(d)


async def _refresh(d: dict[str, Any]) -> str:
    if not (d.get("refresh_token") and d.get("client_id")):
        _clear_tokens("The ChatGPT sign-in has no refresh token; sign in again.")
        raise AuthError("Not signed in with ChatGPT.", signin=True)
    try:
        tok = await _token_request({"grant_type": "refresh_token", "client_id": d["client_id"],
                                    "refresh_token": d["refresh_token"], "resource": API})
    except TokenError as e:
        if e.code in DEAD_REFRESH or e.code == "invalid_client":
            reason = f"The ChatGPT sign-in ended ({e.code}); sign in again."
            _clear_tokens(reason, forget_client=e.code == "invalid_client")
            log.warning("ChatGPT token refresh: %s", e)
            raise AuthError(reason, signin=True) from e
        raise

    def save(x: dict[str, Any]) -> None:
        x.update(access_token=tok["access_token"], refresh_token=tok.get("refresh_token") or x.get("refresh_token"),
                 expires_at=time.time() + float(tok.get("expires_in") or 3600),
                 earliest_refresh_at=tok.get("earliest_refresh_at"), scope=tok.get("scope") or x.get("scope"))
        if tok.get("id_token"):
            x["id_token"] = tok["id_token"]
    _update(save)
    log.info("ChatGPT access token refreshed")
    return tok["access_token"]


async def logout() -> dict[str, Any]:
    """Revoke the renewable session, then forget the tokens (keeping the client ID and host ID)."""
    d = _load()
    note = None
    if d.get("refresh_token") and d.get("client_id"):
        url = (await endpoints())["revocation_endpoint"]
        revoked = False
        for delay in (0.0, 1.0, 3.0):
            await asyncio.sleep(delay)
            try:
                async with httpx.AsyncClient(timeout=15) as c:
                    r = await c.post(url, data={"token": d["refresh_token"], "token_type_hint": "refresh_token",
                                                "client_id": d["client_id"]})
            except httpx.HTTPError:
                continue
            if r.status_code == 200:
                revoked = True
                break
            if r.status_code < 500:
                break
        if not revoked:
            note = ("Signed out here, but OpenAI did not confirm the revocation. You can disconnect the app in "
                    "ChatGPT settings.")
    _clear_tokens(None)
    return {**status(), "note": note}


# ---------------------------------------------------------------- models

_models: dict[str, tuple[float, list[dict[str, str]]]] = {}


async def models() -> list[dict[str, str]] | None:
    """The signed-in account's model catalog (slug, display_name), cached; None when unknown."""
    if not status()["planUsage"]:
        return None
    hit = _models.get("list")
    if hit and time.monotonic() - hit[0] < MODELS_TTL_S:
        return hit[1]
    try:
        token = await access_token()
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{API}/models", headers={"Authorization": f"Bearer {token}"})
        r.raise_for_status()
        data = r.json()
        items = (data.get("models") or data.get("data") or []) if isinstance(data, dict) else []
        out = [{"slug": str(m.get("slug") or m.get("id")), "display_name": str(m.get("display_name") or m.get("slug") or m.get("id"))}
               for m in items if isinstance(m, dict) and (m.get("slug") or m.get("id"))
               and m.get("visibility", "list") == "list"]
    except (AuthError, httpx.HTTPError, ValueError) as e:
        log.warning("ChatGPT model list: %s", e)
        return hit[1] if hit else None
    _models["list"] = (time.monotonic(), out)
    return out


def cached_slugs() -> set[str] | None:
    hit = _models.get("list")
    return {m["slug"] for m in hit[1]} if hit else None


# ---------------------------------------------------------------- routes

router = APIRouter()


class PastedCallback(BaseModel):
    url: str


def _page(title: str, text: str, status_code: int = 200) -> HTMLResponse:
    from html import escape
    return HTMLResponse(f"""<!doctype html><meta charset="utf-8"><title>{escape(title)}</title>
<body style="font:15px system-ui;background:#111;color:#ddd;display:grid;place-items:center;height:90vh">
<div style="max-width:32rem"><h2 style="color:#fff">{escape(title)}</h2><p>{escape(text)}</p></div>""",
                        status_code=status_code)


@router.get(CALLBACK_PATH, include_in_schema=False)
async def callback(request: Request):
    try:
        s = await finish_login(dict(request.query_params))
    except AuthError as e:
        return _page("Sign in with ChatGPT did not finish", str(e), 400)
    plan = "Director runs can now use your ChatGPT plan." if s["planUsage"] else (
        "ChatGPT plan usage was not granted, so the Director keeps using its other models.")
    return _page("Signed in with ChatGPT", f"{plan} You can close this tab.")


@router.get("/api/chatgpt/status")
async def get_status():
    return status()


@router.post("/api/chatgpt/login")
async def post_login():
    return {"url": await start_login(), "redirectUri": redirect_uri()}


@router.post("/api/chatgpt/callback")
async def post_callback(body: PastedCallback):
    try:
        return await finish_from_url(body.url)
    except AuthError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/chatgpt/logout")
async def post_logout():
    return await logout()


@router.post("/api/chatgpt/resume")
async def post_resume():
    return resume()


# ---------------------------------------------------------------- CLI

def _cli(argv: list[str]) -> int:
    cmd = argv[0] if argv else "status"
    if cmd == "login":
        url = asyncio.run(start_login())
        print(f"Open this address in a browser and sign in:\n\n{url}\n")
        print(f"The browser is then sent to {redirect_uri()}. If that page does not load (no port forward to "
              "this machine), copy its full address from the address bar and paste it here.")
        try:
            pasted = input("Address: ")
        except EOFError:
            return 1
        try:
            print(json.dumps(asyncio.run(finish_from_url(pasted)), indent=1))
        except AuthError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        return 0
    if cmd == "logout":
        print(json.dumps(asyncio.run(logout()), indent=1))
        return 0
    if cmd == "status":
        print(json.dumps(status(), indent=1))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
