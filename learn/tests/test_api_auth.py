"""
Tests for api_register() and api_login() handlers.
"""

import base64
import hashlib
import json
from unittest.mock import AsyncMock
import pytest

from tests.helpers import (
    MockDB,
    MockRequest,
    MockRow,
    json_request,
    load_worker,
    make_env,
    make_stmt,
)

worker = load_worker()

SECRET = "test-encryption-key"
JWT = "test-jwt-secret"


@pytest.fixture(autouse=True)
def clear_auth_rate_limit_state(monkeypatch):
    worker._AUTH_RATE_LIMIT_STATE.clear()
    monkeypatch.setattr(worker, "send_verification_email", AsyncMock(return_value=True))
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


def _legacy_hash(password: str, username: str) -> str:
    """Old Base64-only password hash (salt derived from username + pepper)."""
    salt = hashlib.sha256(worker._PEPPER + username.encode("utf-8")).digest()
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, worker._PBKDF2_IT)
    return base64.b64encode(dk).decode("ascii")


class _RecordingDB(MockDB):
    """MockDB that also records the SQL of every prepare() call."""

    def __init__(self, stmts=None):
        super().__init__(stmts)
        self.calls = []

    def prepare(self, sql):
        stmt = super().prepare(sql)
        self.calls.append((sql, stmt))
        return stmt

    def updates(self):
        return [(sql, stmt) for sql, stmt in self.calls if sql.startswith("UPDATE users SET password_hash")]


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

    async def _make_user_row(self, username="alice", password="Secret123!", role="member", name="Alice"):
        pw_hash = await worker.make_password_hash(password, username)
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
        row = await self._make_user_row()
        env = make_env(db=MockDB([make_stmt(first=row)]))
        r = await worker.api_login(self._req({"username": "alice", "password": "wrongpassword"}), env)
        assert r.status == 401

    async def test_successful_login(self):
        row = await self._make_user_row()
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

    async def test_login_token_is_verifiable(self):
        row = await self._make_user_row()
        env = make_env(db=MockDB([make_stmt(first=row)]))
        r = await worker.api_login(
            self._req({"username": "alice", "password": "Secret123!"}), env
        )
        token = _parse(r)["data"]["token"]
        payload = worker.verify_token(token, JWT)
        assert payload is not None

    async def test_legacy_hash_is_upgraded_on_login(self, capsys):
        legacy = _legacy_hash("password123", "alice")
        row = await self._make_user_row()
        row.password_hash = legacy
        db = _RecordingDB([make_stmt(first=row)])
        env = make_env(db=db)
        r = await worker.api_login(self._req({"username": "alice", "password": "password123"}), env)
        assert r.status == 200
        updates = db.updates()
        assert len(updates) == 1
        sql, stmt = updates[0]
        assert sql == "UPDATE users SET password_hash=? WHERE id=? AND password_hash=?"
        new_hash, user_id, old_hash = stmt.bind.call_args.args
        assert user_id == "uid-alice"
        assert old_hash == legacy
        assert new_hash.startswith("pbkdf2_sha256$")
        assert await worker.check_password("password123", new_hash, "alice") is True
        out = capsys.readouterr().out
        assert "password123" not in out and legacy not in out and new_hash not in out

    async def test_new_hash_is_not_rewritten_on_login(self):
        db = _RecordingDB([make_stmt(first=await self._make_user_row())])
        r = await worker.api_login(self._req({"username": "alice", "password": "Secret123!"}), make_env(db=db))
        assert r.status == 200
        assert db.updates() == []

    async def test_django_hash_login_works_and_is_not_rewritten(self):
        salt = "djangosalt"
        dk = hashlib.pbkdf2_hmac("sha256", b"password123", salt.encode("utf-8"), 1000)
        row = await self._make_user_row()
        row.password_hash = f"pbkdf2_sha256$1000${salt}${base64.b64encode(dk).decode('ascii')}"
        db = _RecordingDB([make_stmt(first=row)])
        r = await worker.api_login(self._req({"username": "alice", "password": "password123"}), make_env(db=db))
        assert r.status == 200
        assert db.updates() == []

    async def test_legacy_hash_wrong_password_is_not_upgraded(self):
        row = await self._make_user_row()
        row.password_hash = _legacy_hash("password123", "alice")
        db = _RecordingDB([make_stmt(first=row)])
        r = await worker.api_login(self._req({"username": "alice", "password": "wrongpassword"}), make_env(db=db))
        assert r.status == 401
        assert db.updates() == []

    async def test_legacy_hash_unverified_email_is_not_upgraded(self):
        row = await self._make_user_row()
        row.password_hash = _legacy_hash("password123", "alice")
        row.email_verified = 0
        db = _RecordingDB([make_stmt(first=row)])
        r = await worker.api_login(self._req({"username": "alice", "password": "password123"}), make_env(db=db))
        assert r.status == 403
        assert db.updates() == []

    async def test_failed_upgrade_does_not_break_login(self, capsys):
        legacy = _legacy_hash("password123", "alice")
        row = await self._make_user_row()
        row.password_hash = legacy
        failing_update = make_stmt()
        failing_update.bind.return_value.run = AsyncMock(side_effect=Exception("db down"))
        db = _RecordingDB([make_stmt(first=row), failing_update])
        r = await worker.api_login(self._req({"username": "alice", "password": "password123"}), make_env(db=db))
        assert r.status == 200
        assert "token" in _parse(r)["data"]
        assert len(db.updates()) == 1
        _, stmt = db.updates()[0]
        new_hash, user_id, old_hash = stmt.bind.call_args.args
        assert new_hash.startswith("pbkdf2_sha256$")
        assert user_id == "uid-alice"
        assert old_hash == legacy
        out = capsys.readouterr().out
        assert "api_login.upgrade_password_hash" in out
        assert "password123" not in out and legacy not in out

    async def test_invalid_json_returns_400(self):
        req = MockRequest(method="POST", url="http://localhost/api/login", headers={"CF-Connecting-IP": "127.0.0.1"}, body="bad-json")
        r = await worker.api_login(req, make_env())
        assert r.status == 400

    async def test_login_is_rate_limited_per_ip(self):
        row = await self._make_user_row()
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
        row = await self._make_user_row()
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
            password_hash=await worker.make_password_hash("Old-Password-1", username),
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
