"""Security and account-resolution tests for Google OAuth sign-in."""

import base64
import hashlib
import json
import sqlite3
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from tests.helpers import MockDB, MockRequest, MockRow, make_env, make_stmt, load_worker


worker = load_worker()


@pytest.fixture(autouse=True)
def clear_auth_rate_limit_state():
    worker._AUTH_RATE_LIMIT_STATE.clear()
    yield
    worker._AUTH_RATE_LIMIT_STATE.clear()


def _env(db=None):
    env = make_env(db=db)
    env.GOOGLE_CLIENT_ID = "google-client-id"
    env.GOOGLE_CLIENT_SECRET = "google-client-secret"
    env.GOOGLE_REDIRECT_URI = "http://localhost:8787/api/auth/google/callback"
    return env


def _enc(value):
    return "v1:" + base64.b64encode(b"\x00" * 12 + value.encode()).decode()


def _cookie(expires=None, referral=""):
    context = {"transaction": "a" * 64, "referral": referral, "expires": expires or time.time() + 600}
    encoded = worker._base64url_encode(_enc(json.dumps(context)).encode())
    return f"{worker._GOOGLE_OAUTH_COOKIE}=state.verifier.nonce.{encoded}"


def test_google_oauth_migration_adds_provider_columns_and_unique_index():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE users (id TEXT PRIMARY KEY)")
    migration = Path(__file__).parents[1] / "migrations" / "0016_google_oauth.sql"
    db.executescript(migration.read_text())
    columns = {row[1] for row in db.execute("PRAGMA table_info(users)")}
    assert {"google_sub_hash", "google_sub"}.issubset(columns)
    db.execute("INSERT INTO users (id, google_sub_hash) VALUES ('u1', 'subject-hash')")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO users (id, google_sub_hash) VALUES ('u2', 'subject-hash')")


class _FakeResponse:
    ok = True

    def __init__(self, body):
        self.body = body

    async def text(self):
        return self.body


class TestGoogleOAuthStart:
    async def test_redirect_uses_state_nonce_and_pkce(self):
        response = await worker.api_google_oauth_start(
            MockRequest(url="http://localhost:8787/api/auth/google?transaction=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                        headers={"CF-Connecting-IP": "127.0.0.1"}), _env()
        )
        query = parse_qs(urlparse(response.headers["Location"]).query)
        cookie_value = response.headers["Set-Cookie"].split("=", 1)[1].split(";", 1)[0]
        state, verifier, nonce, context = cookie_value.split(".")
        assert response.status == 302
        assert query["state"] == [state]
        assert query["nonce"] == [nonce]
        assert query["code_challenge_method"] == ["S256"]
        assert query["code_challenge"] == [worker._base64url_encode(hashlib.sha256(verifier.encode()).digest())]
        assert "HttpOnly" in response.headers["Set-Cookie"]
        assert "Secure" in response.headers["Set-Cookie"]
        assert "SameSite=Lax" in response.headers["Set-Cookie"]
        assert "client_secret" not in response.headers["Location"]

    async def test_missing_configuration_is_unavailable(self):
        response = await worker.api_google_oauth_start(MockRequest(), make_env())
        assert response.status == 503


class TestGoogleOAuthCallback:
    async def test_rejects_mismatched_state_before_token_exchange(self, monkeypatch):
        async def unexpected_fetch(*_args, **_kwargs):
            raise AssertionError("Google must not be contacted for invalid state")

        monkeypatch.setattr(worker.js, "fetch", unexpected_fetch, raising=False)
        req = MockRequest(
            url="http://localhost:8787/api/auth/google/callback?code=auth-code&state=attacker",
            headers={"Cookie": _cookie(),
                     "CF-Connecting-IP": "127.0.0.1"},
        )
        response = await worker.api_google_oauth_callback(req, _env())
        assert response.status == 400
        assert "Max-Age=0" in response.headers["Set-Cookie"]

    async def test_rejects_malformed_identity_token(self):
        assert await worker._verify_google_id_token("not.a.jwt", "client", "nonce") is None

    async def test_checks_signature_audience_issuer_nonce_and_verified_email(self, monkeypatch):
        async def fake_fetch(_url, _options=None):
            return _FakeResponse(json.dumps({"keys": [{"kid": "key-1", "kty": "RSA", "use": "sig"}]}))

        async def fake_import(*_args):
            return "verified-key"

        async def valid_signature(*_args):
            return True

        monkeypatch.setattr(worker.js, "fetch", fake_fetch, raising=False)
        monkeypatch.setattr(worker.js.crypto.subtle, "importKey", fake_import)
        monkeypatch.setattr(worker.js.crypto.subtle, "verify", valid_signature, raising=False)

        claims = {"iss": "https://accounts.google.com", "aud": "client", "nonce": "nonce",
                  "sub": "google-subject", "email": "person@example.com", "email_verified": True,
                  "exp": int(time.time()) + 120, "iat": int(time.time())}
        header = worker._base64url_encode(json.dumps({"alg": "RS256", "kid": "key-1"}).encode())
        signature = worker._base64url_encode(b"signature")

        def token_for(token_claims):
            payload = worker._base64url_encode(json.dumps(token_claims).encode())
            return f"{header}.{payload}.{signature}"

        assert await worker._verify_google_id_token(token_for(claims), "client", "nonce") == claims

        for field, value in (("aud", "another-client"), ("nonce", "wrong-nonce"),
                             ("email_verified", False), ("exp", int(time.time()) - 1)):
            invalid_claims = {**claims, field: value}
            assert await worker._verify_google_id_token(token_for(invalid_claims), "client", "nonce") is None

        missing_iat = {key: value for key, value in claims.items() if key != "iat"}
        assert await worker._verify_google_id_token(token_for(missing_iat), "client", "nonce") is None

        async def invalid_signature(*_args):
            return False

        monkeypatch.setattr(worker.js.crypto.subtle, "verify", invalid_signature, raising=False)
        assert await worker._verify_google_id_token(token_for(claims), "client", "nonce") is None

    async def test_dispatch_routes_oauth_endpoints(self):
        start = await worker._dispatch(MockRequest(url="http://localhost:8787/api/auth/google?transaction=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                                                   headers={"CF-Connecting-IP": "127.0.0.1"}), _env())
        assert start.status == 302
        invalid = await worker._dispatch(
            MockRequest(url="http://localhost:8787/api/auth/google/callback?state=bad&code=bad",
                        headers={"CF-Connecting-IP": "127.0.0.1"}), _env()
        )
        assert invalid.status == 400

    async def test_google_subject_login_issues_existing_platform_token(self, monkeypatch):
        identity = {"sub": "google-subject", "email": "person@example.com",
                    "email_verified": True, "name": "Person"}

        async def verified_identity(*_args):
            return identity

        async def google_fetch(url, _options=None):
            assert url == "https://oauth2.googleapis.com/token"
            return _FakeResponse(json.dumps({"id_token": "signed-id-token"}))

        monkeypatch.setattr(worker, "_verify_google_id_token", verified_identity)
        monkeypatch.setattr(worker.js, "fetch", google_fetch, raising=False)
        row = MockRow(
            id="user-1", username=_enc("person_abc"), name=_enc("Person"), role=_enc("member"),
            email_verified=1,
            email_hash=worker.blind_index("person@example.com", "test-encryption-key"),
            google_sub_hash=worker.blind_index("google:google-subject", "test-encryption-key"),
        )
        db = MockDB([make_stmt(first=row), make_stmt(first=None)])
        req = MockRequest(
            url="http://localhost:8787/api/auth/google/callback?state=state&code=authorization-code",
            headers={"Cookie": _cookie(),
                     "CF-Connecting-IP": "127.0.0.1"},
        )
        response = await worker.api_google_oauth_callback(req, _env(db))
        assert response.status == 302
        assert response.headers["Location"].startswith("/login#google_auth=")
        payload = response.headers["Location"].split("=", 1)[1]
        auth_data = json.loads(worker._base64url_decode(payload).decode())
        assert "avatar_url" not in auth_data["user"]
        assert auth_data["transaction"] == "a" * 64
        assert worker.verify_token(auth_data["token"], "test-jwt-secret")["id"] == "user-1"

    @pytest.mark.parametrize("hosted_domain", ["example.com", None])
    async def test_verified_email_can_be_linked_to_existing_account(self, monkeypatch, hosted_domain):
        identity = {"sub": "new-google-subject", "email": "person@example.com", "hd": hosted_domain,
                    "email_verified": True, "name": "Person"}

        async def verified_identity(*_args):
            return identity

        async def google_fetch(_url, _options=None):
            return _FakeResponse(json.dumps({"id_token": "signed-id-token"}))

        monkeypatch.setattr(worker, "_verify_google_id_token", verified_identity)
        monkeypatch.setattr(worker.js, "fetch", google_fetch, raising=False)
        row = MockRow(
            id="user-1", username=_enc("person"), name=_enc("Person"), role=_enc("member"),
            email_verified=1, email_hash=worker.blind_index("person@example.com", "test-encryption-key"),
            google_sub_hash=None,
        )

        class RecordingDB(MockDB):
            def __init__(self):
                sub_hash = worker.blind_index("google:new-google-subject", "test-encryption-key")
                linked_row = MockRow(google_sub_hash=sub_hash)
                super().__init__([
                    make_stmt(first=None), make_stmt(first=row), make_stmt(),
                    make_stmt(first=linked_row), make_stmt(first=None),
                ])
                self.queries = []

            def prepare(self, sql):
                self.queries.append(sql)
                return super().prepare(sql)

        db = RecordingDB()
        req = MockRequest(
            url="http://localhost:8787/api/auth/google/callback?state=state&code=authorization-code",
            headers={"Cookie": _cookie(),
                     "CF-Connecting-IP": "127.0.0.1"},
        )
        response = await worker.api_google_oauth_callback(req, _env(db))
        if hosted_domain is None:
            assert response.status == 409
            assert not any("UPDATE users" in sql for sql in db.queries)
            return
        assert response.status == 302
        update_sql = next(sql for sql in db.queries if "UPDATE users SET google_sub_hash" in sql)
        assert "AND google_sub_hash IS NULL AND email_verified=1 AND email_hash=?" in update_sql

    async def test_refuses_link_to_an_account_with_another_google_subject(self, monkeypatch):
        identity = {"sub": "attacker-subject", "email": "person@example.com",
                    "email_verified": True, "name": "Person"}

        async def verified_identity(*_args):
            return identity

        async def google_fetch(_url, _options=None):
            return _FakeResponse(json.dumps({"id_token": "signed-id-token"}))

        monkeypatch.setattr(worker, "_verify_google_id_token", verified_identity)
        monkeypatch.setattr(worker.js, "fetch", google_fetch, raising=False)
        row = MockRow(
            id="user-1", email_hash=worker.blind_index("person@example.com", "test-encryption-key"),
            email_verified=1,
            google_sub_hash=worker.blind_index("google:trusted-subject", "test-encryption-key"),
        )
        db = MockDB([make_stmt(first=None), make_stmt(first=row)])
        req = MockRequest(
            url="http://localhost:8787/api/auth/google/callback?state=state&code=authorization-code",
            headers={"Cookie": _cookie(),
                     "CF-Connecting-IP": "127.0.0.1"},
        )
        response = await worker.api_google_oauth_callback(req, _env(db))
        assert response.status == 409

    @pytest.mark.parametrize(("referral", "profile_fails"), [
        ("", False), ("INVITE", False), ("INVALID", False), ("INVITE", True),
    ])
    async def test_creates_new_verified_account(self, monkeypatch, referral, profile_fails):
        identity = {"sub": "new-google-subject", "email": "newperson@example.com",
                    "email_verified": True, "name": "New Person"}

        async def verified_identity(*_args):
            return identity

        async def google_fetch(_url, _options=None):
            return _FakeResponse(json.dumps({"id_token": "signed-id-token"}))

        monkeypatch.setattr(worker, "_verify_google_id_token", verified_identity)
        monkeypatch.setattr(worker.js, "fetch", google_fetch, raising=False)

        class RecordingDB(MockDB):
            def __init__(self):
                super().__init__()
                self.queries = []

            def prepare(self, sql):
                self.queries.append(sql)
                stmt = super().prepare(sql)
                if sql.startswith("INSERT INTO users"):
                    self.insert_stmt = stmt
                if sql.startswith("DELETE FROM users"):
                    self.delete_stmt = stmt
                return stmt

        from unittest.mock import AsyncMock
        profile = AsyncMock(side_effect=RuntimeError("profile write failed") if profile_fails else None)
        monkeypatch.setattr(worker, "_ensure_user_profile", profile)
        monkeypatch.setattr(worker, "_referrer_user_id_for_code", AsyncMock(return_value="referrer" if referral == "INVITE" else ""))
        db = RecordingDB()
        req = MockRequest(
            url="http://localhost:8787/api/auth/google/callback?state=state&code=authorization-code",
            headers={"Cookie": _cookie(referral=referral),
                     "CF-Connecting-IP": "127.0.0.1"},
        )
        response = await worker.api_google_oauth_callback(req, _env(db))
        if referral == "INVALID":
            assert response.status == 400
            assert not any(sql.startswith("INSERT INTO users") for sql in db.queries)
            return
        if profile_fails:
            assert response.status == 500
            assert "Location" not in response.headers
            assert profile.call_args.args[3] == "referrer"
            db.delete_stmt.bind.assert_called_once_with(db.insert_stmt.bind.call_args.args[0])
            db.delete_stmt.bind.return_value.run.assert_awaited_once()
            return
        assert response.status == 302
        assert profile.call_args.args[3] == ("referrer" if referral else "")
        insert = next(sql for sql in db.queries if sql.startswith("INSERT INTO users"))
        assert "VALUES (?,?,?,?,?,?,?,?,1,?,?)" in insert
        values = db.insert_stmt.bind.call_args.args
        assert values[2] == worker.blind_index("newperson@example.com", "test-encryption-key")
        assert values[8] == worker.blind_index("google:new-google-subject", "test-encryption-key")
        assert await worker.decrypt_aes(values[7], "test-encryption-key") == "member"
        assert values[9] != "new-google-subject"
        assert await worker.decrypt_aes(values[9], "test-encryption-key") == "new-google-subject"


@pytest.mark.parametrize("origin", ["http://127.0.0.1:8787", "https://attacker.example"])
async def test_rejects_wrong_origin(origin):
    response = await worker.api_google_oauth_start(
        MockRequest(url=origin + "/api/auth/google?transaction=" + "a" * 64), _env())
    assert response.status == 400
    assert "Set-Cookie" not in response.headers


async def test_equivalent_origin_keeps_configured_redirect_uri():
    env = _env()
    env.GOOGLE_REDIRECT_URI = "https://LEARN.example:443/api/auth/google/callback"
    headers = {"CF-Connecting-IP": "127.0.0.1"}
    start = await worker.api_google_oauth_start(MockRequest(
        url="https://learn.example/api/auth/google?transaction=" + "a" * 64, headers=headers), env)
    assert start.status == 302
    assert parse_qs(urlparse(start.headers["Location"]).query)["redirect_uri"] == [env.GOOGLE_REDIRECT_URI]

    callback = await worker.api_google_oauth_callback(MockRequest(
        url="https://learn.example/api/auth/google/callback?state=state&code=code",
        headers={**headers, "Cookie": _cookie(expires=time.time() - 1)}), env)
    assert callback.status == 400
    assert "Max-Age=0" in callback.headers["Set-Cookie"]


async def test_expired_flow_does_not_contact_google(monkeypatch):
    async def unexpected_fetch(*args):
        raise AssertionError("Expired transaction must not exchange a code")
    monkeypatch.setattr(worker.js, "fetch", unexpected_fetch, raising=False)
    response = await worker.api_google_oauth_callback(MockRequest(
        url="http://localhost:8787/api/auth/google/callback?state=state&code=code",
        headers={"Cookie": _cookie(expires=time.time() - 1), "CF-Connecting-IP": "127.0.0.1"}), _env())
    assert response.status == 400


def test_browser_handoff_is_bound_expiring_and_single_use():
    import subprocess
    page = (Path(__file__).parents[1] / "public/login.html").read_text()
    handler = page[page.index("const googleAuthFragment"):page.index("// Show success toast message")]
    script = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
function run(pending, existing, transaction='expected') {
    let stored = 0;
    const values = new Map(pending ? [['google_transaction', JSON.stringify(pending)]] : []);
    const payload = Buffer.from(JSON.stringify({transaction, token:'attacker-token', user:{id:'u'}})).toString('base64');
    const context = {URLSearchParams, atob, Date, console,
        window:{location:{hash:'#google_auth='+payload, pathname:'/login', search:''}},
        history:{replaceState(){}}, localStorage:{getItem:()=>existing},
        sessionStorage:{getItem:k=>values.get(k), removeItem:k=>values.delete(k)},
        storeAuth:()=>stored++, showErr:()=>{}};
    vm.runInNewContext(HANDLER, context);
    vm.runInNewContext(HANDLER, {...context});
    return stored;
}
assert.equal(run(null, null), 0);
assert.equal(run({transaction:'expected', expires:Date.now()+10000}, 'existing'), 0);
assert.equal(run({transaction:'wrong', expires:Date.now()+10000}, null), 0);
assert.equal(run({transaction:'expected', expires:Date.now()-1}, null), 0);
assert.equal(run({transaction:'expected', expires:Date.now()+10000}, null), 1);
"""
    subprocess.run(["node", "-e", "const HANDLER=" + json.dumps(handler) + ";" + script], check=True)


async def test_account_deletion_clears_google_identity():
    from unittest.mock import Mock
    env = make_env()
    original = env.DB.prepare
    env.DB.prepare = Mock(side_effect=original)
    token = worker.create_token("user-1", "person", "member", "test-jwt-secret")
    from tests.helpers import json_request
    response = await worker.api_delete_account(json_request("/api/profile", {"confirmation": "DELETE"},
        headers={"Authorization": "Bearer " + token}), env)
    assert response.status == 200
    sql = next(call.args[0] for call in env.DB.prepare.call_args_list if call.args[0].startswith("UPDATE users"))
    assert "google_sub_hash=NULL,google_sub=NULL" in sql


def test_google_button_starts_transaction_when_referral_input_is_absent():
    import subprocess

    page = (Path(__file__).parents[1] / "public/login.html").read_text()
    assert page.count('<button type="button" data-google-auth ') == 2
    assert 'href="/api/auth/google"' not in page
    handler = page[page.index("document.querySelectorAll('button[data-google-auth]')"):
                   page.index("// OAuth returns the short-lived")]
    script = """
const assert = require('node:assert/strict');
const vm = require('node:vm');
for (const referral of [null, {value: ' INVITE '}]) {
    let pending, target;
    vm.runInNewContext(HANDLER, {
        document: {
            querySelectorAll: () => [{addEventListener: (_event, click) => click()}],
            getElementById: () => referral,
        },
        localStorage: {getItem: () => null},
        sessionStorage: {setItem: (_key, value) => { pending = JSON.parse(value); }},
        crypto: require('node:crypto').webcrypto, URLSearchParams,
        window: {location: {assign: url => { target = new URL(url, 'https://learn.example'); }}},
    });
    assert.match(pending.transaction, /^[a-f0-9]{64}$/);
    assert.equal(target.searchParams.get('transaction'), pending.transaction);
    assert.equal(target.searchParams.get('referral_code'), referral ? 'INVITE' : null);
}
"""
    subprocess.run(["node", "-e", "const HANDLER=" + json.dumps(handler) + ";" + script], check=True)


async def test_auth_config_reports_whether_google_is_available():
    req = MockRequest(url="http://localhost:8787/api/auth/config")
    assert json.loads((await worker._dispatch(req, _env())).body) == {"google": True}
    assert json.loads((await worker._dispatch(req, make_env())).body) == {"google": False}


@pytest.mark.parametrize("host,offered", [
    ("site.example", True), ("learn.site.example", True), ("www.site.example", True),
    ("evilsite.example", False), ("site.example.evil.test", False)])
async def test_each_site_address_signs_in_on_itself(host, offered):
    env = _env()
    env.GOOGLE_REDIRECT_URI = "https://site.example/api/auth/google/callback"
    config = await worker._dispatch(MockRequest(url=f"https://{host}/api/auth/config"), env)
    assert json.loads(config.body) == {"google": offered}
    start = await worker.api_google_oauth_start(MockRequest(
        url=f"https://{host}/api/auth/google?transaction=" + "a" * 64,
        headers={"CF-Connecting-IP": "127.0.0.1"}), env)
    if offered:
        assert parse_qs(urlparse(start.headers["Location"]).query)["redirect_uri"] == [
            f"https://{host}/api/auth/google/callback"]
    else:
        assert start.status == 400
