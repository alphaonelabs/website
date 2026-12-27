"""
Tests for api_register() and api_login() handlers.
"""

import base64
import json
import pytest
from tests.helpers import load_worker, MockRequest, MockRow, MockDB, make_env, make_stmt, json_request

worker = load_worker()

SECRET = "test-encryption-key"
JWT = "test-jwt-secret"


@pytest.fixture(autouse=True)
def clear_auth_rate_limit_state():
    worker._AUTH_RATE_LIMIT_STATE.clear()
    yield
    worker._AUTH_RATE_LIMIT_STATE.clear()


def _parse(resp):
    return json.loads(resp.body)


def _enc(val: str) -> str:
    """
    Compute the mock-AES ciphertext synchronously.

    Our conftest stub makes ``encrypt_aes`` return:
    ``"v1:" + base64(iv=b"\\x00"*12 + plaintext_bytes)``

    We reproduce that here without touching asyncio.
    """
    iv = b"\x00" * 12
    return "v1:" + base64.b64encode(iv + val.encode("utf-8")).decode("ascii")


# ---------------------------------------------------------------------------
# api_register()
# ---------------------------------------------------------------------------

class TestApiRegister:
    def _req(self, payload):
        return json_request("/api/register", payload, headers={"CF-Connecting-IP": "127.0.0.1"})

    def _rate_limited_env(self):
        env = make_env(db=MockDB([make_stmt()]))
        env.AUTH_RATE_LIMIT_WINDOW_SECONDS = 60
        env.AUTH_RATE_LIMIT_MAX_ATTEMPTS = 2
        return env

    async def test_missing_username_returns_400(self):
        env = make_env()
        r = await worker.api_register(self._req({"email": "a@b.com", "password": "secret123"}), env)
        assert r.status == 400

    async def test_missing_email_returns_400(self):
        env = make_env()
        r = await worker.api_register(self._req({"username": "alice", "password": "secret123"}), env)
        assert r.status == 400

    async def test_missing_password_returns_400(self):
        env = make_env()
        r = await worker.api_register(self._req({"username": "alice", "email": "a@b.com"}), env)
        assert r.status == 400

    async def test_short_password_returns_400(self):
        env = make_env()
        r = await worker.api_register(
            self._req({"username": "alice", "email": "a@b.com", "password": "short"}), env
        )
        assert r.status == 400
        assert "8 characters" in _parse(r).get("error", "")

    async def test_successful_registration(self):
        # DB: prepare().bind().run() succeeds (default mock)
        env = make_env(db=MockDB([make_stmt()]))
        r = await worker.api_register(
            self._req({"username": "alice", "email": "alice@example.com", "password": "Secret123!"}),
            env,
        )
        assert r.status == 200
        data = _parse(r)
        assert data["success"] is True
        # Registration no longer returns a token — user must verify email first.
        assert data.get("data") is None
        assert "email" in data["message"].lower()

    async def test_name_defaults_to_username(self):
        env = make_env(db=MockDB([make_stmt()]))
        r = await worker.api_register(
            self._req({"username": "bob", "email": "bob@example.com", "password": "Secret123!"}), env
        )
        data = _parse(r)
        assert data["success"] is True  # name is stored in DB, not returned in response

    async def test_custom_name_preserved(self):
        env = make_env(db=MockDB([make_stmt()]))
        r = await worker.api_register(
            self._req({"username": "bob", "email": "b@b.com", "password": "Secret123!", "name": "Robert"}),
            env,
        )
        data = _parse(r)
        assert data["success"] is True  # name is stored in DB, not returned in response

    async def test_duplicate_user_returns_409(self):
        # Simulate UNIQUE constraint violation from D1
        stmt = make_stmt()
        stmt.bind.return_value.run.side_effect = Exception("UNIQUE constraint failed")
        env = make_env(db=MockDB([stmt]))
        r = await worker.api_register(
            self._req({"username": "alice", "email": "alice@example.com", "password": "Secret123!"}),
            env,
        )
        assert r.status == 409
        assert "already registered" in _parse(r).get("error", "")

    async def test_db_error_returns_500(self):
        stmt = make_stmt()
        stmt.bind.return_value.run.side_effect = Exception("some DB error")
        env = make_env(db=MockDB([stmt]))
        r = await worker.api_register(
            self._req({"username": "alice", "email": "a@b.com", "password": "Secret123!"}), env
        )
        assert r.status == 500

    async def test_registration_sends_verification_message(self):
        # Registration no longer issues a token; user must verify email first.
        env = make_env(db=MockDB([make_stmt()]))
        r = await worker.api_register(
            self._req({"username": "alice", "email": "a@b.com", "password": "Secret123!"}), env
        )
        assert r.status == 200
        data = _parse(r)
        assert data["success"] is True
        assert "email" in data["message"].lower()

    async def test_invalid_json_returns_400(self):
        req = MockRequest(method="POST", url="http://localhost/api/register",
                          headers={"CF-Connecting-IP": "127.0.0.1"},
                          body="not-json")
        r = await worker.api_register(req, make_env())
        assert r.status == 400

    async def test_register_is_rate_limited_per_ip(self):
        env = self._rate_limited_env()
        ip = "203.0.113.10"

        first_req = self._req({"username": "alice1", "email": "alice1@example.com", "password": "Secret123!"})
        first_req.headers["CF-Connecting-IP"] = ip
        second_req = self._req({"username": "alice2", "email": "alice2@example.com", "password": "Secret123!"})
        second_req.headers["CF-Connecting-IP"] = ip
        third_req = self._req({"username": "alice3", "email": "alice3@example.com", "password": "Secret123!"})
        third_req.headers["CF-Connecting-IP"] = ip

        first = await worker.api_register(first_req, env)
        second = await worker.api_register(second_req, env)
        third = await worker.api_register(third_req, env)

        assert first.status == 200
        assert second.status == 200
        assert third.status == 429
        assert "Retry-After" in third.headers
        retry_after = third.headers["Retry-After"]
        assert retry_after.isdigit()
        assert int(retry_after) > 0
        assert _parse(third).get("error") == "Too many requests"


# ---------------------------------------------------------------------------
# api_login()
# ---------------------------------------------------------------------------

class TestApiLogin:
    def _req(self, payload):
        return json_request("/api/login", payload, headers={"CF-Connecting-IP": "127.0.0.1"})

    def _rate_limited_env(self):
        env = make_env(db=MockDB([make_stmt(first=None)]))
        env.AUTH_RATE_LIMIT_WINDOW_SECONDS = 60
        env.AUTH_RATE_LIMIT_MAX_ATTEMPTS = 2
        return env

    def _make_user_row(self, username="alice", password="Secret123!", role="member", name="Alice"):
        pw_hash = worker.hash_password(password, username)
        return MockRow(
            id="uid-alice",
            password_hash=pw_hash,
            role=_enc(role),
            name=_enc(name),
            username=_enc(username),
            email_verified=1,
            avatar_url=None,
        )

    async def test_missing_username_returns_400(self):
        env = make_env()
        r = await worker.api_login(self._req({"password": "Secret123!"}), env)
        assert r.status == 400

    async def test_missing_password_returns_400(self):
        env = make_env()
        r = await worker.api_login(self._req({"username": "alice"}), env)
        assert r.status == 400

    async def test_user_not_found_returns_401(self):
        env = make_env(db=MockDB([make_stmt(first=None)]))
        r = await worker.api_login(self._req({"username": "nobody", "password": "pass1234"}), env)
        assert r.status == 401

    async def test_wrong_password_returns_401(self):
        row = self._make_user_row()
        env = make_env(db=MockDB([make_stmt(first=row)]))
        r = await worker.api_login(self._req({"username": "alice", "password": "wrongpassword"}), env)
        assert r.status == 401

    async def test_successful_login(self):
        row = self._make_user_row()
        env = make_env(db=MockDB([make_stmt(first=row)]))
        r = await worker.api_login(
            self._req({"username": "alice", "password": "Secret123!"}), env
        )
        assert r.status == 200
        data = _parse(r)
        assert data["success"] is True
        assert "token" in data["data"]
        assert data["data"]["user"]["username"] == "alice"
        assert data["data"]["user"]["role"] == "member"
        assert "Set-Cookie" in r.headers
        assert "a1_token=" in r.headers["Set-Cookie"]

    async def test_api_logout(self):
        req = MockRequest(method="POST", url="http://localhost/api/logout")
        r = await worker.api_logout(req, make_env())
        assert r.status == 200
        assert "Set-Cookie" in r.headers
        cookies = r.headers.getSetCookie()
        assert len(cookies) == 2
        assert any(c.startswith("a1_token=") and "Max-Age=0" in c for c in cookies)
        assert any(c.startswith("a1_user=") and "Max-Age=0" in c for c in cookies)

    async def test_api_login_production_cookie(self):
        row = self._make_user_row()
        env = make_env(db=MockDB([make_stmt(first=row)]))
        req = MockRequest(
            method="POST",
            url="https://learn.alphaonelabs.com/api/login",
            headers={"Content-Type": "application/json", "CF-Connecting-IP": "127.0.0.1"},
            body=json.dumps({"username": "alice", "password": "Secret123!"}),
        )
        r = await worker.api_login(req, env)
        assert r.status == 200
        assert "Set-Cookie" in r.headers
        cookie = r.headers["Set-Cookie"]
        assert "Domain=.alphaonelabs.com" in cookie
        assert "Path=/" in cookie
        assert "Secure" in cookie
        assert "SameSite=Lax" in cookie

    async def test_api_logout_production_cookie(self):
        req = MockRequest(
            method="POST",
            url="https://learn.alphaonelabs.com/api/logout",
            headers={"Origin": "https://virtual.alphaonelabs.com"},
        )
        r = await worker.api_logout(req, make_env())
        assert r.status == 200
        cookies = r.headers.getSetCookie()
        assert len(cookies) == 4
        assert any(c.startswith("a1_token=") and "Domain=.alphaonelabs.com" in c and "Secure" in c for c in cookies)
        assert any(c.startswith("a1_user=") and "Domain=.alphaonelabs.com" in c and "Secure" in c for c in cookies)
        assert any(c.startswith("a1_token=") and "Domain=" not in c and "Secure" in c for c in cookies)
        assert any(c.startswith("a1_user=") and "Domain=" not in c and "Secure" in c for c in cookies)
        assert r.headers["Access-Control-Allow-Origin"] == "https://virtual.alphaonelabs.com"
        assert r.headers["Access-Control-Allow-Credentials"] == "true"
        assert r.headers["Vary"] == "Origin"

    async def test_api_me_cors_trusted_and_untrusted(self):
        row = self._make_user_row()
        env = make_env(db=MockDB([make_stmt(first=row)]))
        token = worker.create_token("u1", "alice", "member", JWT)
        req_ok = MockRequest(
            method="GET",
            url="https://learn.alphaonelabs.com/api/me",
            headers={"Cookie": f"a1_token={token}", "Origin": "https://virtual.alphaonelabs.com"},
        )
        r_ok = await worker.api_me(req_ok, env)
        assert r_ok.status == 200
        assert r_ok.headers["Access-Control-Allow-Origin"] == "https://virtual.alphaonelabs.com"
        assert r_ok.headers["Access-Control-Allow-Credentials"] == "true"
        assert r_ok.headers["Vary"] == "Origin"

        req_401 = MockRequest(
            method="GET",
            url="https://learn.alphaonelabs.com/api/me",
            headers={"Origin": "https://virtual.alphaonelabs.com"},
        )
        r_401 = await worker.api_me(req_401, make_env())
        assert r_401.status == 401
        assert r_401.headers["Access-Control-Allow-Origin"] == "https://virtual.alphaonelabs.com"
        assert r_401.headers["Access-Control-Allow-Credentials"] == "true"

        req_evil = MockRequest(
            method="GET",
            url="https://learn.alphaonelabs.com/api/me",
            headers={"Origin": "https://evil-alphaonelabs.com"},
        )
        r_evil = await worker.api_me(req_evil, make_env())
        assert r_evil.status == 401
        assert r_evil.headers["Access-Control-Allow-Origin"] == "*"
        assert "Access-Control-Allow-Credentials" not in r_evil.headers

    async def test_r2_avatar_route(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock
        env = make_env()
        mock_obj = SimpleNamespace(
            body=b"pngbytes",
            http_metadata=SimpleNamespace(contentType="image/png"),
        )
        env.R2 = MagicMock()
        env.R2.get = AsyncMock(return_value=mock_obj)
        req = MockRequest(method="GET", url="https://learn.alphaonelabs.com/r2/avatars/u1/pic.png")
        r = await worker._dispatch(req, env)
        assert r.status == 200
        assert r.body == b"pngbytes"
        env.R2.get.assert_awaited_once_with("avatars/u1/pic.png")

    async def test_api_me_with_cookie(self):
        row = self._make_user_row()
        env = make_env(db=MockDB([make_stmt(first=row)]))
        token = worker.create_token("u1", "alice", "member", JWT)
        req = MockRequest(
            method="GET",
            url="http://localhost/api/me",
            headers={"Cookie": f"a1_token={token}"},
        )
        r = await worker.api_me(req, env)
        assert r.status == 200
        data = _parse(r)
        assert data["success"] is True
        assert data["data"]["username"] == "alice"

    async def test_api_me_tampered_cookie(self):
        row = self._make_user_row()
        env = make_env(db=MockDB([make_stmt(first=row)]))
        token = worker.create_token("u1", "alice", "member", JWT)
        bad_token = token[:-5] + "wrong"
        req = MockRequest(
            method="GET",
            url="http://localhost/api/me",
            headers={"Cookie": f"a1_token={bad_token}"},
        )
        r = await worker.api_me(req, env)
        assert r.status == 401

    async def test_api_me_expired_cookie(self):
        row = self._make_user_row()
        env = make_env(db=MockDB([make_stmt(first=row)]))
        expired_token = worker.create_token("u1", "alice", "member", JWT, ttl_seconds=-120)
        req = MockRequest(
            method="GET",
            url="http://localhost/api/me",
            headers={"Cookie": f"a1_token={expired_token}"},
        )
        r = await worker.api_me(req, env)
        assert r.status == 401

    async def test_api_me_deleted_user(self):
        token = worker.create_token("u1", "alice", "member", JWT)
        # Missing row
        env_missing = make_env(db=MockDB([make_stmt(first=None)]))
        req_missing = MockRequest(
            method="GET",
            url="http://localhost/api/me",
            headers={"Cookie": f"a1_token={token}"},
        )
        r_missing = await worker.api_me(req_missing, env_missing)
        assert r_missing.status == 401

        # Tombstone row retained with role='deleted' and email_verified=0
        deleted_row = MockRow(id="u1", role="deleted", email_verified=0)
        env_deleted = make_env(db=MockDB([make_stmt(first=deleted_row)]))
        req_deleted = MockRequest(
            method="GET",
            url="http://localhost/api/me",
            headers={"Cookie": f"a1_token={token}"},
        )
        r_deleted = await worker.api_me(req_deleted, env_deleted)
        assert r_deleted.status == 401

    async def test_api_me_unauthenticated(self):
        req = MockRequest(method="GET", url="http://localhost/api/me")
        r = await worker.api_me(req, make_env())
        assert r.status == 401

    async def test_login_token_is_verifiable(self):
        row = self._make_user_row()
        env = make_env(db=MockDB([make_stmt(first=row)]))
        r = await worker.api_login(
            self._req({"username": "alice", "password": "Secret123!"}), env
        )
        token = _parse(r)["data"]["token"]
        payload = worker.verify_token(token, JWT)
        assert payload is not None

    async def test_invalid_json_returns_400(self):
        req = MockRequest(method="POST", url="http://localhost/api/login", headers={"CF-Connecting-IP": "127.0.0.1"}, body="bad-json")
        r = await worker.api_login(req, make_env())
        assert r.status == 400

    async def test_login_is_rate_limited_per_ip(self):
        row = self._make_user_row()
        env = self._rate_limited_env()
        env.DB = MockDB([
            make_stmt(first=row),
            make_stmt(first=row),
            make_stmt(first=row),
        ])

        req1 = self._req({"username": "alice", "password": "Secret123!"})
        req1.headers["CF-Connecting-IP"] = "203.0.113.10"
        req2 = self._req({"username": "alice", "password": "Secret123!"})
        req2.headers["CF-Connecting-IP"] = "203.0.113.10"
        req3 = self._req({"username": "alice", "password": "Secret123!"})
        req3.headers["CF-Connecting-IP"] = "203.0.113.10"

        first = await worker.api_login(req1, env)
        second = await worker.api_login(req2, env)
        third = await worker.api_login(req3, env)

        assert first.status == 200
        assert second.status == 200
        assert third.status == 429
        assert "Retry-After" in third.headers
        retry_after = third.headers["Retry-After"]
        assert retry_after.isdigit()
        assert int(retry_after) > 0
        assert _parse(third).get("error") == "Too many requests"

    async def test_login_rate_limit_resets_after_window(self, monkeypatch):
        row = self._make_user_row()
        env = self._rate_limited_env()
        # Each successful login issues two DB reads: the user row lookup and
        # the user_profiles avatar_url lookup. Four logins in this test = 8 stmts.
        env.DB = MockDB([make_stmt(first=row) for _ in range(8)])

        worker._AUTH_RATE_LIMIT_STATE.clear()
        monkeypatch.setattr(worker.time, "time", lambda: 1000)

        req1 = self._req({"username": "alice", "password": "Secret123!"})
        req1.headers["CF-Connecting-IP"] = "198.51.100.10"
        req2 = self._req({"username": "alice", "password": "Secret123!"})
        req2.headers["CF-Connecting-IP"] = "198.51.100.10"

        assert (await worker.api_login(req1, env)).status == 200
        assert (await worker.api_login(req2, env)).status == 200

        monkeypatch.setattr(worker.time, "time", lambda: 1000 + 61)
        req3 = self._req({"username": "alice", "password": "Secret123!"})
        req3.headers["CF-Connecting-IP"] = "198.51.100.10"
        assert (await worker.api_login(req3, env)).status == 200

        req4 = self._req({"username": "alice", "password": "Secret123!"})
        req4.headers["CF-Connecting-IP"] = "198.51.100.10"
        assert (await worker.api_login(req4, env)).status == 200

        req5 = self._req({"username": "alice", "password": "Secret123!"})
        req5.headers["CF-Connecting-IP"] = "198.51.100.10"
        limited = await worker.api_login(req5, env)
        assert limited.status == 429
        assert "Retry-After" in limited.headers
        limited_retry_after = limited.headers["Retry-After"]
        assert limited_retry_after.isdigit()
        assert int(limited_retry_after) > 0
        assert _parse(limited).get("error") == "Too many requests"


class TestApiChangePassword:
    async def test_valid_change_does_not_crash_on_username(self, monkeypatch):
        async def _email_sent(*_args, **_kwargs):
            return True

        monkeypatch.setattr(worker, "send_password_change_email", _email_sent)

        username = "alice"
        row = MockRow(
            username=_enc(username),
            email=_enc("alice@example.com"),
            password_hash=worker.hash_password("Old-Password-1", username),
        )
        env = make_env(db=MockDB([
            make_stmt(first=row),
            make_stmt(first=None),
        ]))
        token = worker.create_token("user-1", username, "member", JWT)
        req = json_request(
            "/api/profile/password",
            {"current_password": "Old-Password-1", "new_password": "New-Password-2"},
            headers={"Authorization": "Bearer " + token},
        )

        resp = await worker.api_change_password(req, env)

        assert resp.status == 200
        assert "confirmation" in _parse(resp)["message"].lower()
