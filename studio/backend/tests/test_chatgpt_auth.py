"""Sign in with ChatGPT (plan usage): authorize URLs, the code exchange with ID-token and scope checks,
the credential file, serialized token refresh and refresh errors."""
import asyncio
import json
import logging
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
import jwt  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402

from app import chatgpt_auth as ca  # noqa: E402

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PLAN_SCOPE = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"


class _Jwk:
    key = KEY.public_key()


class _JwkClient:
    def get_signing_key_from_jwt(self, token):
        return _Jwk()


def id_token(client_id: str, nonce: str, **claims) -> str:
    now = int(time.time())
    return jwt.encode({"iss": ca.ISSUER, "aud": client_id, "sub": "user-1", "email": "me@example.com",
                       "nonce": nonce, "iat": now, "exp": now + 600, **claims}, KEY, algorithm="RS256")


class AuthTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.patches = [patch.object(ca, "FILE", d / "chatgpt_auth.json"),
                        patch.object(ca, "DATA_LOCK", d / "a.lock"),
                        patch.object(ca, "REFRESH_LOCK", d / "r.lock"),
                        patch.object(ca, "_endpoints", dict(ca.ENDPOINTS)),
                        patch.object(ca, "_jwk_client", lambda uri: _JwkClient()),
                        patch.dict(ca._pending, clear=True), patch.dict(ca._models, clear=True)]
        for p in self.patches:
            p.start()
        self.sent: list[httpx.Request] = []
        self.handler = None
        real = httpx.AsyncClient

        def client(**kw):
            async def handle(request):
                self.sent.append(request)
                return await self.handler(request)
            return real(transport=httpx.MockTransport(handle), **kw)
        self.client = patch.object(ca.httpx, "AsyncClient", client)
        self.client.start()

    def tearDown(self):
        self.client.stop()
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def form(self, request: httpx.Request) -> dict[str, str]:
        return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}

    def login(self, scope=PLAN_SCOPE, nonce=None, client_id="oaiapp_1"):
        url = asyncio.run(ca.start_login())
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}

        async def token(request):
            return httpx.Response(200, json={"access_token": "AT1", "refresh_token": "RT1", "token_type": "Bearer",
                                             "expires_in": 3600, "scope": scope,
                                             "id_token": id_token(client_id, nonce or q["nonce"])})
        self.handler = token
        return q, asyncio.run(ca.finish_login({"code": "c0de", "state": q["state"], "client_id": client_id}))

    def test_first_sign_in_registers_the_client(self):
        url = asyncio.run(ca.start_login())
        self.assertTrue(url.startswith(ca.ENDPOINTS["authorization_endpoint"] + "?"))
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        self.assertEqual(q["client_id"], "dynamic_agent_client")
        self.assertEqual(q["agent_name_hint"], ca.APP_NAME)
        self.assertTrue(q["ext_agent_host_id"].startswith("urn:uuid:"))
        self.assertEqual(q["scope"], PLAN_SCOPE)
        self.assertEqual(q["resource"], "https://api.openai.com/v1")
        self.assertEqual(q["code_challenge_method"], "S256")
        self.assertRegex(q["redirect_uri"], r"^http://127\.0\.0\.1:\d+/auth/callback$")
        self.assertNotIn("id_token_hint", q)
        again = parse_qs(urlparse(asyncio.run(ca.start_login())).query)
        self.assertEqual(again["ext_agent_host_id"][0], q["ext_agent_host_id"])   # stable per host
        self.assertNotEqual(again["state"][0], q["state"])

    def test_code_exchange_saves_a_validated_sign_in(self):
        with self.assertLogs("studio.chatgpt", logging.INFO) as logs:
            q, s = self.login()
        form = self.form(self.sent[-1])
        self.assertEqual(form["grant_type"], "authorization_code")
        self.assertEqual(form["client_id"], "oaiapp_1")
        self.assertEqual(form["redirect_uri"], q["redirect_uri"])
        self.assertEqual(form["resource"], ca.API)
        self.assertTrue(form["code_verifier"])
        self.assertTrue(s["signedIn"] and s["planUsage"])
        self.assertEqual(s["email"], "me@example.com")
        self.assertNotIn("AT1", json.dumps(s))
        self.assertEqual(stat.S_IMODE(ca.FILE.stat().st_mode), 0o600)
        saved = json.loads(ca.FILE.read_text())
        self.assertEqual((saved["client_id"], saved["refresh_token"]), ("oaiapp_1", "RT1"))
        self.assertTrue(ca.plan_ready())
        for line in logs.output:
            self.assertNotIn("AT1", line)
            self.assertNotIn("RT1", line)
        # later sign-ins reuse the issued client and send the hints, not the registration name
        q2 = {k: v[0] for k, v in parse_qs(urlparse(asyncio.run(ca.start_login())).query).items()}
        self.assertEqual(q2["client_id"], "oaiapp_1")
        self.assertEqual(q2["login_hint"], "me@example.com")
        self.assertIn("id_token_hint", q2)
        self.assertNotIn("agent_name_hint", q2)

    def test_sign_in_without_plan_scope_keeps_plan_off(self):
        _, s = self.login(scope="openid profile email offline_access")
        self.assertTrue(s["signedIn"])
        self.assertFalse(s["planUsage"])
        self.assertFalse(ca.plan_ready())

    def test_bad_callbacks_are_refused(self):
        with self.assertRaises(ca.AuthError):
            self.login(nonce="someone-elses")
        with self.assertRaises(ca.AuthError):
            asyncio.run(ca.finish_login({"code": "x", "state": "never-issued"}))
        with self.assertRaises(ca.AuthError):
            asyncio.run(ca.finish_login({"error": "access_denied", "state": "s"}))
        self.assertFalse(ca.status()["signedIn"])

    def test_pasted_address(self):
        url = asyncio.run(ca.start_login())
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}

        async def token(request):
            return httpx.Response(200, json={"access_token": "AT1", "refresh_token": "RT1", "expires_in": 3600,
                                             "scope": PLAN_SCOPE, "id_token": id_token("oaiapp_9", q["nonce"])})
        self.handler = token
        s = asyncio.run(ca.finish_from_url(f"{q['redirect_uri']}?code=abc&state={q['state']}&client_id=oaiapp_9"))
        self.assertTrue(s["planUsage"])

    def signed_in(self, expires_in: float):
        ca._save({"host_id": "urn:uuid:x", "client_id": "oaiapp_1", "access_token": "OLD", "refresh_token": "RT1",
                  "id_token": "x", "expires_at": time.time() + expires_in, "scope": PLAN_SCOPE, "email": "me@example.com"})

    def test_refresh_is_serialized_and_rotates(self):
        self.signed_in(60)   # inside the refresh margin

        async def refresh(request):
            await asyncio.sleep(0.05)
            form = self.form(request)
            self.assertEqual((form["grant_type"], form["refresh_token"], form["client_id"], form["resource"]),
                             ("refresh_token", "RT1", "oaiapp_1", ca.API))
            return httpx.Response(200, json={"access_token": "NEW", "refresh_token": "RT2", "expires_in": 3600})
        self.handler = refresh

        async def both():
            return await asyncio.gather(ca.access_token(), ca.access_token(), ca.access_token())
        self.assertEqual(asyncio.run(both()), ["NEW", "NEW", "NEW"])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(json.loads(ca.FILE.read_text())["refresh_token"], "RT2")
        self.assertEqual(asyncio.run(ca.access_token()), "NEW")   # fresh: no new refresh
        self.assertEqual(len(self.sent), 1)

    def test_forced_refresh_after_a_rejected_token(self):
        self.signed_in(3000)

        async def refresh(request):
            return httpx.Response(200, json={"access_token": "NEW", "refresh_token": "RT2", "expires_in": 3600})
        self.handler = refresh
        self.assertEqual(asyncio.run(ca.access_token()), "OLD")
        self.assertEqual(asyncio.run(ca.access_token(force_refresh=True)), "NEW")

    def test_dead_refresh_token_needs_sign_in(self):
        self.signed_in(0)

        async def refresh(request):
            return httpx.Response(400, json={"error": "invalid_grant", "error_description": "reused"})
        self.handler = refresh
        with self.assertRaises(ca.AuthError) as e:
            asyncio.run(ca.access_token())
        self.assertTrue(e.exception.signin)
        s = ca.status()
        self.assertFalse(s["signedIn"])
        self.assertIn("invalid_grant", s["needsSignIn"])
        saved = json.loads(ca.FILE.read_text())
        self.assertEqual(saved["client_id"], "oaiapp_1")   # kept for the next sign-in
        self.assertNotIn("refresh_token", saved)

    def test_temporary_refresh_failure_keeps_the_sign_in(self):
        self.signed_in(0)

        async def refresh(request):
            return httpx.Response(503, text="busy")
        self.handler = refresh
        with self.assertRaises(ca.AuthError) as e:
            asyncio.run(ca.access_token())
        self.assertFalse(e.exception.signin)
        self.assertTrue(ca.status()["signedIn"])

    def test_pause_resume_and_logout(self):
        self.signed_in(3000)
        ca.pause("ChatGPT plan usage limit reached", "subscription_sharing_usage_limit_exceeded")
        self.assertFalse(ca.plan_ready())
        self.assertEqual(ca.status()["paused"]["code"], "subscription_sharing_usage_limit_exceeded")
        self.assertTrue(ca.resume() and ca.plan_ready())

        async def revoke(request):
            self.assertEqual(self.form(request)["token_type_hint"], "refresh_token")
            return httpx.Response(200)
        self.handler = revoke
        s = asyncio.run(ca.logout())
        self.assertFalse(s["signedIn"])
        self.assertIsNone(s["note"])
        self.assertEqual(json.loads(ca.FILE.read_text())["client_id"], "oaiapp_1")

    def test_models_keep_listed_entries(self):
        self.signed_in(3000)

        async def models(request):
            self.assertEqual(request.headers["authorization"], "Bearer OLD")
            return httpx.Response(200, json={"models": [{"slug": "gpt-6.1-sol", "display_name": "GPT-6.1 Sol", "visibility": "list"},
                                                        {"slug": "internal", "visibility": "hide"}]})
        self.handler = models
        self.assertEqual(asyncio.run(ca.models()), [{"slug": "gpt-6.1-sol", "display_name": "GPT-6.1 Sol"}])
        self.assertEqual(ca.cached_slugs(), {"gpt-6.1-sol"})


if __name__ == "__main__":
    unittest.main()
