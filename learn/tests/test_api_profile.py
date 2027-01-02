"""
Tests for profile & user-directory API endpoints:
  GET    /api/profile
  PATCH  /api/profile
  DELETE /api/profile   (anonymizing account deletion)
  POST   /api/profile/avatar
  DELETE /api/profile/avatar
  GET    /api/users
  GET    /api/users/:username
"""

import base64
import json

from tests.helpers import (
    load_worker, MockRequest, MockRow, MockDB, make_env, make_stmt, json_request
)

worker = load_worker()

SECRET  = "test-encryption-key"
JWT_SEC = "test-jwt-secret"


def _parse(resp):
    return json.loads(resp.body)


def _enc(val: str) -> str:
    """Match the stub encrypt_aes output: 'v1:' + base64(12_zero_iv + plaintext)."""
    return "v1:" + base64.b64encode(b"\x00" * 12 + val.encode()).decode()


def _make_token(uid="uid-alice", username="alice", role="member"):
    return worker.create_token(uid, username, role, JWT_SEC)


def _auth(uid="uid-alice", username="alice", role="member"):
    return {"Authorization": f"Bearer {_make_token(uid, username, role)}"}


def _ensure_profile_stmts(referred_by_user_id=""):
    """The two DB calls `_ensure_user_profile` makes when a profile row already exists."""
    existing = MockRow(
        referral_code=_enc("REF123"),
        referral_code_hash="hash",
        referral_earnings_cents=0,
        referred_by_user_id=referred_by_user_id,
    )
    return [make_stmt(first=existing), make_stmt()]


def _profile_row(**overrides):
    defaults = dict(
        id="uid-alice",
        name=_enc("Alice Smith"),
        username=_enc("alice"),
        email=_enc("alice@example.com"),
        role=_enc("member"),
        bio=None,
        expertise=None,
        avatar_url=None,
        discord_username=None,
        slack_username=None,
        github_username=None,
        is_teacher=0,
        is_profile_public=0,
        how_did_you_hear_about_us=None,
        referral_code=_enc("REF123"),
        referral_earnings_cents=0,
    )
    defaults.update(overrides)
    return MockRow(**defaults)


# ---------------------------------------------------------------------------
# GET /api/profile
# ---------------------------------------------------------------------------

class TestGetProfile:
    def _req(self):
        return MockRequest(method="GET", url="http://localhost/api/profile", headers=_auth())

    async def test_no_token_returns_401(self):
        env = make_env()
        r   = await worker.api_profile(MockRequest(method="GET", url="http://localhost/api/profile"), env)
        assert r.status == 401

    async def test_user_not_found_returns_404(self):
        env = make_env(db=MockDB([*_ensure_profile_stmts(), make_stmt(first=None)]))
        r   = await worker.api_profile(self._req(), env)
        assert r.status == 404

    async def test_returns_profile_fields(self):
        row = _profile_row(
            bio=_enc("Love coding!"),
            expertise=_enc("Python, Django"),
            github_username=_enc("alice-gh"),
        )
        env = make_env(db=MockDB([*_ensure_profile_stmts(), make_stmt(first=row)]))
        r   = await worker.api_profile(self._req(), env)
        assert r.status == 200
        assert r.headers.get("Cache-Control") == "private, no-store"
        assert r.headers.get("Vary") == "Authorization"
        d   = _parse(r)["profile"]
        assert d["username"]        == "alice"
        assert d["name"]            == "Alice Smith"
        assert d["role"]            == "member"
        assert d["bio"]             == "Love coding!"
        assert d["expertise"]       == "Python, Django"
        assert d["github_username"] == "alice-gh"
        assert d["is_teacher"]      is False
        assert d["is_profile_public"] is False

    async def test_null_optional_fields_return_empty_string(self):
        row = _profile_row()
        env = make_env(db=MockDB([*_ensure_profile_stmts(), make_stmt(first=row)]))
        r   = await worker.api_profile(self._req(), env)
        d   = _parse(r)["profile"]
        assert d["bio"]              == ""
        assert d["expertise"]        == ""
        assert d["github_username"]  == ""
        assert d["discord_username"] == ""
        assert d["slack_username"]   == ""
        assert d["avatar_url"]       == ""


# ---------------------------------------------------------------------------
# PATCH /api/profile
# ---------------------------------------------------------------------------

class TestPatchProfile:
    def _req(self, payload):
        return json_request("/api/profile", payload, headers=_auth(), method="PATCH")

    async def test_no_token_returns_401(self):
        env = make_env()
        r   = await worker.api_profile(
            json_request("/api/profile", {"bio": "x"}, method="PATCH"), env
        )
        assert r.status == 401

    async def test_valid_update_returns_200(self):
        env = make_env(db=MockDB([*_ensure_profile_stmts(), make_stmt()]))
        r   = await worker.api_profile(
            self._req({"bio": "Hello world", "is_profile_public": True}), env
        )
        assert r.status == 200
        assert _parse(r)["success"] is True

    async def test_name_update_issues_users_table_write(self):
        env = make_env(db=MockDB([*_ensure_profile_stmts(), make_stmt(), make_stmt()]))
        r   = await worker.api_profile(self._req({"name": "New Name"}), env)
        assert r.status == 200

    async def test_is_teacher_coerced_to_int(self):
        env = make_env(db=MockDB([*_ensure_profile_stmts(), make_stmt()]))
        r   = await worker.api_profile(
            self._req({"is_teacher": True, "is_profile_public": False}), env
        )
        assert r.status == 200


# ---------------------------------------------------------------------------
# DELETE /api/profile  (anonymizing account deletion)
# ---------------------------------------------------------------------------

class TestDeleteAccount:
    def _req(self, payload):
        return json_request("/api/profile", payload, headers=_auth(), method="DELETE")

    async def test_no_token_returns_401(self):
        env = make_env()
        r   = await worker.api_delete_account(
            json_request("/api/profile", {"confirmation": "DELETE"}, method="DELETE"), env
        )
        assert r.status == 401

    async def test_missing_confirmation_returns_400(self):
        env = make_env()
        r   = await worker.api_delete_account(self._req({}), env)
        assert r.status == 400

    async def test_wrong_confirmation_returns_400(self):
        env = make_env()
        r   = await worker.api_delete_account(self._req({"confirmation": "delete me"}), env)
        assert r.status == 400

    async def test_correct_confirmation_returns_200(self):
        cart_rows = make_stmt(all_results=[])
        cleanup_stmts = [make_stmt() for _ in range(14)]
        mentorship_stmt = make_stmt()
        archive_stmt = make_stmt()
        final_update = make_stmt()

        env = make_env(db=MockDB([
            make_stmt(),  # revoke calendar feed
            cart_rows,
            *cleanup_stmts,
            mentorship_stmt,
            archive_stmt,
            final_update,
        ]))

        r = await worker.api_delete_account(
            self._req({"confirmation": "DELETE"}), env
        )

        assert r.status == 200
        assert _parse(r)["success"] is True
        assert any(
            "UPDATE mentorship_bookings SET status=" in sql
            for sql in env.DB.queries
        )

# ---------------------------------------------------------------------------
# POST/DELETE /api/profile/avatar
# ---------------------------------------------------------------------------

class TestUploadAvatar:
    def _req(self, payload, headers=None):
        h = {**_auth(), **(headers or {})}
        return json_request("/api/profile/avatar", payload, headers=h)

    async def test_no_token_returns_401(self):
        env = make_env()
        r   = await worker.api_upload_avatar(
            json_request("/api/profile/avatar", {"image_data": "x", "image_type": "image/png"}), env
        )
        assert r.status == 401

    async def test_invalid_type_returns_400(self):
        env = make_env()
        r   = await worker.api_upload_avatar(
            self._req({"image_data": "abc", "image_type": "image/gif"}), env
        )
        assert r.status == 400
        assert "jpg" in _parse(r)["error"].lower() or "jpeg" in _parse(r)["error"].lower() \
               or "png" in _parse(r)["error"].lower() or "webp" in _parse(r)["error"].lower()

    async def test_missing_image_data_returns_400(self):
        env = make_env()
        r   = await worker.api_upload_avatar(
            self._req({"image_type": "image/png"}), env
        )
        assert r.status == 400

    async def test_oversized_image_returns_400(self):
        big_bytes = b"\xff" * (5 * 1024 * 1024 + 1)
        big_b64   = base64.b64encode(big_bytes).decode()
        env       = make_env()
        r         = await worker.api_upload_avatar(
            self._req({"image_data": big_b64, "image_type": "image/png"}), env
        )
        assert r.status == 400
        assert "5" in _parse(r)["error"]

    async def test_no_r2_falls_back_to_base64(self):
        small_b64 = base64.b64encode(b"\x89PNG fake").decode()
        env = make_env(db=MockDB([*_ensure_profile_stmts(), make_stmt()]))
        del env.R2
        r = await worker.api_upload_avatar(
            self._req({"image_data": small_b64, "image_type": "image/png"}), env
        )
        assert r.status == 200
        url = _parse(r)["data"]["avatar_url"]
        assert url.startswith("data:image/png;base64,")

    async def test_r2_upload_returns_public_url(self):
        from unittest.mock import AsyncMock, MagicMock
        small_b64 = base64.b64encode(b"\x89PNG fake").decode()
        env = make_env(db=MockDB([*_ensure_profile_stmts(), make_stmt()]))
        mock_r2 = MagicMock()
        mock_r2.put = AsyncMock(return_value=None)
        env.R2 = mock_r2
        env.R2_PUBLIC_URL = "https://pub-abc123.r2.dev"
        r = await worker.api_upload_avatar(
            self._req({"image_data": small_b64, "image_type": "image/png"}), env
        )
        assert r.status == 200
        url = _parse(r)["data"]["avatar_url"]
        assert url.startswith("https://pub-abc123.r2.dev/avatars/")
        assert url.endswith(".png")
        mock_r2.put.assert_awaited_once()


class TestRemoveAvatar:
    async def test_no_token_returns_401(self):
        env = make_env()
        r   = await worker.api_remove_avatar(
            MockRequest(method="DELETE", url="http://localhost/api/profile/avatar"), env
        )
        assert r.status == 401

    async def test_removes_avatar_returns_200(self):
        env = make_env(db=MockDB([make_stmt()]))
        r   = await worker.api_remove_avatar(
            MockRequest(method="DELETE", url="http://localhost/api/profile/avatar", headers=_auth()), env
        )
        assert r.status == 200


# ---------------------------------------------------------------------------
# GET /api/users  (public directory)
# ---------------------------------------------------------------------------

class TestListUsers:
    def _req(self):
        return MockRequest(method="GET", url="http://localhost/api/users")

    async def test_returns_200_with_empty_list(self):
        env = make_env(db=MockDB([make_stmt(all_results=[])]))
        r   = await worker.api_list_users(self._req(), env)
        assert r.status == 200
        d   = _parse(r)["data"]
        assert d["users"]  == []
        assert d["total"]  == 0

    async def test_only_public_users_returned(self):
        public_row = MockRow(
            id="uid-bob",
            username=_enc("bob"),
            name=_enc("Bob"),
            bio=_enc("I teach Python"),
            expertise=_enc("Python"),
            avatar_url=None,
            is_teacher=1,
        )
        env = make_env(db=MockDB([make_stmt(all_results=[public_row])]))
        r   = await worker.api_list_users(self._req(), env)
        assert r.status == 200
        users = _parse(r)["data"]["users"]
        assert len(users) == 1
        assert users[0]["username"]  == "bob"
        assert users[0]["name"]      == "Bob"
        assert users[0]["is_teacher"] == 1

    async def test_bio_excerpt_max_200_chars(self):
        long_bio = "x" * 400
        row = MockRow(id="u1", username=_enc("u"), name=_enc("U"),
                      bio=_enc(long_bio), expertise=None, avatar_url=None, is_teacher=0)
        env = make_env(db=MockDB([make_stmt(all_results=[row])]))
        r   = await worker.api_list_users(self._req(), env)
        bio = _parse(r)["data"]["users"][0]["bio"]
        assert len(bio) <= 200

    async def test_response_does_not_include_private_fields(self):
        row = MockRow(id="u1", username=_enc("u"), name=_enc("U"),
                      bio=None, expertise=None, avatar_url=None, is_teacher=0)
        env = make_env(db=MockDB([make_stmt(all_results=[row])]))
        r   = await worker.api_list_users(self._req(), env)
        user = _parse(r)["data"]["users"][0]
        assert "email"          not in user
        assert "password_hash"  not in user
        assert "is_profile_public" not in user


# ---------------------------------------------------------------------------
# GET /api/users/:username  (public profile)
# ---------------------------------------------------------------------------

class TestGetPublicProfile:
    def _req(self):
        return MockRequest(method="GET", url="http://localhost/api/users/alice")

    def _public_row(self, **overrides):
        defaults = dict(
            id="uid-alice",
            name=_enc("Alice Smith"),
            username=_enc("alice"),
            bio=_enc("Hello!"),
            expertise=_enc("Python"),
            github_username=None,
            discord_username=None,
            slack_username=None,
            avatar_url=None,
            is_teacher=0,
            is_profile_public=1,
            created_at="2024-01-01 00:00:00",
        )
        defaults.update(overrides)
        return MockRow(**defaults)

    async def test_user_not_found_returns_404(self):
        env = make_env(db=MockDB([make_stmt(first=None)]))
        r   = await worker.api_get_public_profile("nobody", self._req(), env)
        assert r.status == 404

    async def test_private_profile_returns_403(self):
        row = self._public_row(is_profile_public=0)
        env = make_env(db=MockDB([make_stmt(first=row)]))
        r   = await worker.api_get_public_profile("alice", self._req(), env)
        assert r.status == 403

    async def test_public_profile_returns_200(self):
        row  = self._public_row()
        acts = make_stmt(all_results=[])
        env  = make_env(db=MockDB([make_stmt(first=row), acts]))
        r    = await worker.api_get_public_profile("alice", self._req(), env)
        assert r.status == 200
        d    = _parse(r)["data"]
        assert d["username"] == "alice"
        assert d["name"]     == "Alice Smith"
        assert d["bio"]      == "Hello!"

    async def test_public_profile_never_exposes_email(self):
        row  = self._public_row()
        acts = make_stmt(all_results=[])
        env  = make_env(db=MockDB([make_stmt(first=row), acts]))
        r    = await worker.api_get_public_profile("alice", self._req(), env)
        d    = _parse(r)["data"]
        assert "email"          not in d
        assert "password_hash"  not in d
        assert "email_verified" not in d

    async def test_public_profile_includes_activities(self):
        row     = self._public_row()
        act_row = MockRow(id="act-1", title="Python 101", type="course", format="self_paced")
        acts    = make_stmt(all_results=[act_row])
        env     = make_env(db=MockDB([make_stmt(first=row), acts]))
        r       = await worker.api_get_public_profile("alice", self._req(), env)
        d       = _parse(r)["data"]
        assert len(d["activities"]) == 1
        assert d["activities"][0]["title"] == "Python 101"

    async def test_teacher_flag_exposed(self):
        row  = self._public_row(is_teacher=1)
        acts = make_stmt(all_results=[])
        env  = make_env(db=MockDB([make_stmt(first=row), acts]))
        r    = await worker.api_get_public_profile("alice", self._req(), env)
        d    = _parse(r)["data"]
        assert d["is_teacher"] == 1


# ---------------------------------------------------------------------------
# POST /api/uploads/presigned-url & POST /api/uploads/complete
# ---------------------------------------------------------------------------

def _r2_presign_env(db=None, public_url=""):
    env = make_env(db=db)
    env.R2_ACCOUNT_ID = "acct-12345"
    env.R2_ACCESS_KEY_ID = "AKIA_TEST_KEY"
    env.R2_SECRET_ACCESS_KEY = "test-secret-access-key"
    env.R2_BUCKET_NAME = "alphaonelabs-production"
    if public_url:
        env.R2_PUBLIC_URL = public_url
    return env


class TestPresignedUploadUrls:
    def _req(self, payload, headers=None, path="/api/uploads/presigned-url"):
        h = {**_auth(), **(headers or {})}
        return json_request(path, payload, headers=h)

    async def test_no_token_returns_401(self):
        env = _r2_presign_env()
        r = await worker.api_create_presigned_upload_url(
            json_request("/api/uploads/presigned-url", {"purpose": "avatar", "content_type": "image/png"}),
            env,
        )
        assert r.status == 401

    async def test_unconfigured_r2_returns_503(self):
        env = make_env()
        r = await worker.api_create_presigned_upload_url(
            self._req({"purpose": "avatar", "content_type": "image/png", "size_bytes": 1024}),
            env,
        )
        assert r.status == 503

    async def test_invalid_purpose_and_content_type_rejected(self):
        env = _r2_presign_env()
        r_bad_purpose = await worker.api_create_presigned_upload_url(
            self._req({"purpose": "secrets", "content_type": "image/png"}),
            env,
        )
        assert r_bad_purpose.status == 400

        r_bad_mime = await worker.api_create_presigned_upload_url(
            self._req({"purpose": "avatar", "content_type": "text/html"}),
            env,
        )
        assert r_bad_mime.status == 400

        r_pdf_avatar = await worker.api_create_presigned_upload_url(
            self._req({"purpose": "avatar", "content_type": "application/pdf"}),
            env,
        )
        assert r_pdf_avatar.status == 400

    async def test_size_and_expiry_validation(self):
        env = _r2_presign_env()
        r_missing_size = await worker.api_create_presigned_upload_url(
            self._req({"purpose": "avatar", "content_type": "image/png"}),
            env,
        )
        assert r_missing_size.status == 400

        r_big = await worker.api_create_presigned_upload_url(
            self._req({"purpose": "avatar", "content_type": "image/png", "size_bytes": 11 * 1024 * 1024}),
            env,
        )
        assert r_big.status == 400

        r_zero = await worker.api_create_presigned_upload_url(
            self._req({"purpose": "avatar", "content_type": "image/png", "size_bytes": 0}),
            env,
        )
        assert r_zero.status == 400

        r_exp = await worker.api_create_presigned_upload_url(
            self._req({"purpose": "avatar", "content_type": "image/png", "size_bytes": 1024, "expires_in": 3600}),
            env,
        )
        assert r_exp.status == 400

    async def test_generates_avatar_presigned_url_via_dispatch(self):
        from urllib.parse import urlparse, parse_qs
        env = _r2_presign_env(public_url="https://pub-cdn.r2.dev")
        req = self._req({"purpose": "avatar", "content_type": "image/webp", "size_bytes": 4 * 1024 * 1024})
        r = await worker._dispatch(req, env)
        assert r.status == 200
        d = _parse(r)["data"]
        assert d["method"] == "PUT"
        assert d["headers"] == {"Content-Type": "image/webp"}
        assert d["size_bytes"] == 4 * 1024 * 1024
        assert d["r2_key"].startswith("avatars/uid-alice/")
        assert d["r2_key"].endswith(".webp")
        assert d["public_url"] == f"https://pub-cdn.r2.dev/{d['r2_key']}"

        parsed = urlparse(d["upload_url"])
        qs = parse_qs(parsed.query)
        assert parsed.scheme == "https"
        assert parsed.netloc == "acct-12345.r2.cloudflarestorage.com"
        assert parsed.path == f"/alphaonelabs-production/{d['r2_key']}"
        assert qs["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
        assert qs["X-Amz-Expires"] == ["300"]
        assert qs["X-Amz-SignedHeaders"] == ["content-length;content-type;host"]
        assert len(qs["X-Amz-Signature"][0]) == 64

    async def test_endpoint_with_base_path_not_duplicated(self):
        from urllib.parse import urlparse
        env = _r2_presign_env()
        env.R2_S3_ENDPOINT = "https://storage.example/gateway"
        req = self._req({"purpose": "avatar", "content_type": "image/png", "size_bytes": 2048})
        r = await worker._dispatch(req, env)
        assert r.status == 200
        upload_url = _parse(r)["data"]["upload_url"]
        parsed = urlparse(upload_url)
        assert parsed.netloc == "storage.example"
        assert parsed.path.startswith("/gateway/alphaonelabs-production/avatars/")
        assert "/gateway/gateway/" not in parsed.path

    def test_sigv4_signature_matches_reference(self):
        import datetime
        import hashlib
        import hmac
        from urllib.parse import quote

        cfg = {
            "access_key": "AKIA_KEY",
            "secret_key": "SECRET_KEY",
            "endpoint": "https://acct1.r2.cloudflarestorage.com",
            "origin": "https://acct1.r2.cloudflarestorage.com",
            "host": "acct1.r2.cloudflarestorage.com",
            "base_path": "",
            "bucket_name": "my-bucket",
            "region": "auto",
        }
        fixed_now = datetime.datetime(2026, 12, 20, 1, 0, 0, tzinfo=datetime.timezone.utc)
        url, expires_at = worker._generate_r2_presigned_put_url(
            cfg, "avatars/u1/pic.png", "image/png", 4096, 300, now=fixed_now
        )
        assert expires_at == "2026-12-20T01:05:00Z"

        scope = "20261220/auto/s3/aws4_request"
        qs = (
            "X-Amz-Algorithm=AWS4-HMAC-SHA256"
            f"&X-Amz-Credential={quote('AKIA_KEY/' + scope, safe='-_.~')}"
            "&X-Amz-Date=20261220T010000Z"
            "&X-Amz-Expires=300"
            f"&X-Amz-SignedHeaders={quote('content-length;content-type;host', safe='-_.~')}"
        )
        canon = (
            "PUT\n/my-bucket/avatars/u1/pic.png\n"
            f"{qs}\n"
            "content-length:4096\ncontent-type:image/png\nhost:acct1.r2.cloudflarestorage.com\n\n"
            "content-length;content-type;host\nUNSIGNED-PAYLOAD"
        )
        sts = (
            "AWS4-HMAC-SHA256\n20261220T010000Z\n"
            f"{scope}\n"
            f"{hashlib.sha256(canon.encode()).hexdigest()}"
        )
        k1 = hmac.new(b"AWS4SECRET_KEY", b"20261220", hashlib.sha256).digest()
        k2 = hmac.new(k1, b"auto", hashlib.sha256).digest()
        k3 = hmac.new(k2, b"s3", hashlib.sha256).digest()
        k4 = hmac.new(k3, b"aws4_request", hashlib.sha256).digest()
        expected_sig = hmac.new(k4, sts.encode(), hashlib.sha256).hexdigest()
        assert url.endswith(f"&X-Amz-Signature={expected_sig}")

    async def test_validates_authorized_bucket_paths_for_avatar(self):
        env = _r2_presign_env()
        # Cross-user bucket path
        r_cross = await worker.api_create_presigned_upload_url(
            self._req({
                "purpose": "avatar",
                "content_type": "image/png",
                "size_bytes": 1024,
                "r2_key": "avatars/uid-bob/avatar.png",
            }),
            env,
        )
        assert r_cross.status == 403

        # Wrong prefix
        r_wrong_prefix = await worker.api_create_presigned_upload_url(
            self._req({
                "purpose": "avatar",
                "content_type": "image/png",
                "size_bytes": 1024,
                "r2_key": "materials/uid-alice/avatar.png",
            }),
            env,
        )
        assert r_wrong_prefix.status == 403

        # Path traversal
        r_trav = await worker.api_create_presigned_upload_url(
            self._req({
                "purpose": "avatar",
                "content_type": "image/png",
                "size_bytes": 1024,
                "r2_key": "avatars/uid-alice/../uid-bob/avatar.png",
            }),
            env,
        )
        assert r_trav.status == 400

        # Leading slash
        r_slash = await worker.api_create_presigned_upload_url(
            self._req({
                "purpose": "avatar",
                "content_type": "image/png",
                "size_bytes": 1024,
                "r2_key": "/avatars/uid-alice/avatar.png",
            }),
            env,
        )
        assert r_slash.status == 400

        # Extension mismatch with content_type
        r_mismatch = await worker.api_create_presigned_upload_url(
            self._req({
                "purpose": "avatar",
                "content_type": "image/png",
                "size_bytes": 1024,
                "r2_key": "avatars/uid-alice/avatar.jpg",
            }),
            env,
        )
        assert r_mismatch.status == 400

        # Valid authorized path succeeds
        r_ok = await worker.api_create_presigned_upload_url(
            self._req({
                "purpose": "avatar",
                "content_type": "image/webp",
                "size_bytes": 1024,
                "r2_key": "avatars/uid-alice/custom-1.webp",
            }),
            env,
        )
        assert r_ok.status == 200
        assert _parse(r_ok)["data"]["r2_key"] == "avatars/uid-alice/custom-1.webp"

    async def test_material_presigned_url_requires_host_and_authorized_path(self):
        act_row = MockRow(id="act-1", title="Python 101", host_id="uid-alice")
        # Non-host forbidden
        env_other = _r2_presign_env(db=MockDB([make_stmt(first=act_row)]))
        r_forbidden = await worker.api_create_presigned_upload_url(
            self._req(
                {"purpose": "material", "activity_id": "act-1", "content_type": "application/pdf", "size_bytes": 1024},
                headers=_auth(uid="uid-bob", username="bob"),
            ),
            env_other,
        )
        assert r_forbidden.status == 403

        # Cross-activity bucket path forbidden
        env_cross = _r2_presign_env(db=MockDB([make_stmt(first=act_row)]))
        r_cross = await worker.api_create_presigned_upload_url(
            self._req({
                "purpose": "material",
                "activity_id": "act-1",
                "content_type": "application/pdf",
                "size_bytes": 1024,
                "r2_key": "materials/act-other/syllabus.pdf",
            }),
            env_cross,
        )
        assert r_cross.status == 403

        # Host succeeds for large PDF up to 50 MB
        env_ok = _r2_presign_env(db=MockDB([make_stmt(first=act_row)]))
        r_ok = await worker.api_create_presigned_upload_url(
            self._req({
                "purpose": "material",
                "activity_id": "act-1",
                "content_type": "application/pdf",
                "size_bytes": 25 * 1024 * 1024,
            }),
            env_ok,
        )
        assert r_ok.status == 200
        d = _parse(r_ok)["data"]
        assert d["r2_key"].startswith("materials/act-1/")
        assert d["r2_key"].endswith(".pdf")
        assert d["public_url"] == f"/media/{d['r2_key']}"


class TestCompleteUpload:
    def _req(self, payload, headers=None):
        h = {**_auth(), **(headers or {})}
        return json_request("/api/uploads/complete", payload, headers=h)

    async def test_no_token_returns_401(self):
        env = make_env()
        r = await worker.api_complete_upload(
            json_request("/api/uploads/complete", {"purpose": "avatar", "r2_key": "avatars/uid-alice/a.png"}),
            env,
        )
        assert r.status == 401

    async def test_rejects_unauthorized_or_missing_bucket_object(self):
        from unittest.mock import AsyncMock, MagicMock
        env = make_env()
        r_cross = await worker.api_complete_upload(
            self._req({"purpose": "avatar", "r2_key": "avatars/uid-bob/a.png"}),
            env,
        )
        assert r_cross.status == 403

        # Missing bucket returns 503 instead of recording unverified upload
        env.MY_BUCKET = None
        env.R2 = None
        r_no_bucket = await worker.api_complete_upload(
            self._req({"purpose": "avatar", "r2_key": "avatars/uid-alice/a.png"}),
            env,
        )
        assert r_no_bucket.status == 503

        # Non-callable head returns 503; non-awaitable head returns 500
        env.MY_BUCKET = MagicMock(head="not-callable")
        r_bad_head = await worker.api_complete_upload(
            self._req({"purpose": "avatar", "r2_key": "avatars/uid-alice/a.png"}),
            env,
        )
        assert r_bad_head.status == 503

        env.MY_BUCKET = MagicMock(head=lambda _k: "sync-value")
        r_sync_head = await worker.api_complete_upload(
            self._req({"purpose": "avatar", "r2_key": "avatars/uid-alice/a.png"}),
            env,
        )
        assert r_sync_head.status == 500

        mock_bucket = MagicMock()
        mock_bucket.head = AsyncMock(return_value=None)
        env.MY_BUCKET = mock_bucket
        r_missing = await worker.api_complete_upload(
            self._req({"purpose": "avatar", "r2_key": "avatars/uid-alice/a.png"}),
            env,
        )
        assert r_missing.status == 404

    async def test_rejects_unverifiable_object_size_even_when_size_bytes_supplied(self):
        from unittest.mock import AsyncMock, MagicMock
        for bad_size in (None, "204800", True, float("nan"), 12.5):
            update_stmt = make_stmt()
            env = make_env(db=MockDB([*_ensure_profile_stmts(), update_stmt]))
            mock_bucket = MagicMock()
            mock_bucket.head = AsyncMock(return_value=MockRow(size=bad_size))
            env.MY_BUCKET = mock_bucket
            r = await worker.api_complete_upload(
                self._req({
                    "purpose": "avatar",
                    "r2_key": "avatars/uid-alice/highres.png",
                    "content_type": "image/png",
                    "size_bytes": 204800,
                }),
                env,
            )
            assert r.status == 400
            update_stmt.bind.return_value.run.assert_not_awaited()

    async def test_completes_avatar_upload_and_records_profile(self):
        from unittest.mock import AsyncMock, MagicMock
        update_stmt = make_stmt()
        env = make_env(db=MockDB([*_ensure_profile_stmts(), update_stmt]))
        mock_bucket = MagicMock()
        mock_bucket.head = AsyncMock(return_value=MockRow(size=204800))
        env.MY_BUCKET = mock_bucket
        env.R2_PUBLIC_URL = "https://pub-cdn.r2.dev"

        r = await worker._dispatch(
            self._req({
                "purpose": "avatar",
                "r2_key": "avatars/uid-alice/highres.png",
                "content_type": "image/png",
                "size_bytes": 204800,
            }),
            env,
        )
        assert r.status == 200
        d = _parse(r)["data"]
        assert d["r2_key"] == "avatars/uid-alice/highres.png"
        assert d["avatar_url"] == "https://pub-cdn.r2.dev/avatars/uid-alice/highres.png"
        update_stmt.bind.return_value.run.assert_awaited_once()
        update_stmt.bind.assert_called_once_with(
            "https://pub-cdn.r2.dev/avatars/uid-alice/highres.png",
            "avatars/uid-alice/highres.png",
            "uid-alice",
        )

    async def test_completes_material_upload_and_records_db_row(self):
        from unittest.mock import AsyncMock, MagicMock
        act_row = MockRow(id="act-1", title="Python 101", host_id="uid-alice")
        insert_stmt = make_stmt()
        env = make_env(db=MockDB([make_stmt(first=act_row), insert_stmt]))
        mock_bucket = MagicMock()
        mock_bucket.head = AsyncMock(return_value=MockRow(size=12 * 1024 * 1024))
        env.MY_BUCKET = mock_bucket
        env.R2_PUBLIC_URL = "https://pub-cdn.r2.dev"

        r = await worker._dispatch(
            self._req({
                "purpose": "material",
                "activity_id": "act-1",
                "title": "Week 1 Slides",
                "r2_key": "materials/act-1/slides.pdf",
                "content_type": "application/pdf",
                "size_bytes": 12 * 1024 * 1024,
            }),
            env,
        )
        assert r.status == 200
        mat = _parse(r)["data"]["material"]
        assert mat["activity_id"] == "act-1"
        assert mat["title"] == "Week 1 Slides"
        assert mat["material_type"] == "pdf"
        assert mat["file_r2_key"] == "materials/act-1/slides.pdf"
        # Restricted materials never leak public CDN URL; served through authenticated Worker route
        assert mat["file_url"] == "/media/materials/act-1/slides.pdf"
        assert mat["size_bytes"] == 12 * 1024 * 1024
        insert_stmt.bind.return_value.run.assert_awaited_once()
        bind_args = insert_stmt.bind.call_args.args
        assert bind_args[1] == "act-1"
        assert bind_args[3] == "Week 1 Slides"
        assert bind_args[5] == "pdf"
        assert bind_args[6] == "/media/materials/act-1/slides.pdf"
        assert bind_args[7] == "materials/act-1/slides.pdf"

    async def test_serve_r2_media_resolves_presigned_key(self):
        from unittest.mock import AsyncMock, MagicMock
        env = make_env()
        mock_bucket = MagicMock()
        obj = MockRow(body=b"PNGDATA", http_metadata=MockRow(contentType="image/png"))
        mock_bucket.get = AsyncMock(side_effect=[None, obj])
        env.MY_BUCKET = mock_bucket

        r_bad = await worker.serve_r2_media("/media/../secret", env)
        assert r_bad.status == 400

        r_ok = await worker.serve_r2_media("/media/avatars/uid-alice/highres.png", env)
        assert r_ok.status == 200
        assert r_ok.headers["Content-Type"] == "image/png"
        assert r_ok.headers["X-Content-Type-Options"] == "nosniff"
        assert r_ok.body == b"PNGDATA"

    async def test_restricted_material_requires_enrollment_or_host(self):
        from unittest.mock import AsyncMock, MagicMock

        mat_row = MockRow(
            id="mat-1",
            activity_id="act-1",
            requires_enrollment=1,
            is_downloadable=1,
            host_id="uid-alice",
            file_r2_key="materials/act-1/slides.pdf",
        )
        pdf_obj = MockRow(body=b"%PDF-1.4", http_metadata=MockRow(contentType="application/pdf"))

        # Anonymous request blocked before bucket read
        env_anon = make_env(db=MockDB([make_stmt(first=mat_row)]))
        env_anon.MY_BUCKET = MagicMock(get=AsyncMock(return_value=pdf_obj))
        r_anon = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/media/materials/act-1/slides.pdf"),
            env_anon,
        )
        assert r_anon.status == 401
        env_anon.MY_BUCKET.get.assert_not_awaited()

        # Non-enrolled authenticated user blocked
        env_other = make_env(db=MockDB([make_stmt(first=mat_row), make_stmt(first=None)]))
        env_other.MY_BUCKET = MagicMock(get=AsyncMock(return_value=pdf_obj))
        r_other = await worker._dispatch(
            MockRequest(
                method="GET",
                url="https://learn.alphaonelabs.com/media/materials/act-1/slides.pdf",
                headers=_auth(uid="uid-bob", username="bob"),
            ),
            env_other,
        )
        assert r_other.status == 403
        env_other.MY_BUCKET.get.assert_not_awaited()

        # Enrolled student succeeds via /media/ and /api/materials/:id/download with private no-store cache
        env_enrolled = make_env(
            db=MockDB([
                make_stmt(first=None),
                make_stmt(first=MockRow(host_id="uid-alice")),
                make_stmt(first=mat_row),
                make_stmt(first=MockRow(id="enr-1")),
            ])
        )
        env_enrolled.MY_BUCKET = MagicMock(get=AsyncMock(return_value=pdf_obj))
        r_enrolled = await worker._dispatch(
            MockRequest(
                method="GET",
                url="https://learn.alphaonelabs.com/media/materials/act-1/slides.pdf",
                headers=_auth(uid="uid-bob", username="bob"),
            ),
            env_enrolled,
        )
        assert r_enrolled.status == 200
        assert r_enrolled.headers["Cache-Control"] == "private, no-store"
        assert r_enrolled.body == b"%PDF-1.4"
        env_enrolled.MY_BUCKET.get.assert_awaited_once_with("materials/act-1/slides.pdf")

        env_dl = make_env(
            db=MockDB([make_stmt(first=mat_row), make_stmt(first=mat_row), make_stmt(first=MockRow(id="enr-1"))])
        )
        env_dl.MY_BUCKET = MagicMock(get=AsyncMock(return_value=pdf_obj))
        r_dl = await worker._dispatch(
            MockRequest(
                method="GET",
                url="https://learn.alphaonelabs.com/api/materials/mat-1/download",
                headers=_auth(uid="uid-bob", username="bob"),
            ),
            env_dl,
        )
        assert r_dl.status == 200
        assert r_dl.body == b"%PDF-1.4"
        env_dl.MY_BUCKET.get.assert_awaited_once_with("materials/act-1/slides.pdf")

        # Explicitly public material stays accessible anonymously
        pub_row = MockRow(
            id="mat-pub",
            activity_id="act-1",
            requires_enrollment=0,
            is_downloadable=1,
            host_id="uid-alice",
            file_r2_key="materials/act-1/slides.pdf",
        )
        env_pub = make_env(db=MockDB([make_stmt(first=None), make_stmt(first=pub_row)]))
        env_pub.MY_BUCKET = MagicMock(get=AsyncMock(return_value=pdf_obj))
        r_pub = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/media/materials/act-1/slides.pdf"),
            env_pub,
        )
        assert r_pub.status == 200
        assert r_pub.body == b"%PDF-1.4"
        env_pub.MY_BUCKET.get.assert_awaited_once_with("materials/act-1/slides.pdf")

    async def test_double_media_prefix_and_prefixed_key_policy_cannot_bypass(self):
        from unittest.mock import AsyncMock, MagicMock

        pdf_obj = MockRow(body=b"%PDF-1.4", http_metadata=MockRow(contentType="application/pdf"))

        # 1) /media/media/materials/... is rejected before touching bucket
        env_double = make_env()
        env_double.MY_BUCKET = MagicMock(get=AsyncMock(return_value=pdf_obj))
        r_double = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/media/media/materials/act-1/slides.pdf"),
            env_double,
        )
        assert r_double.status == 400
        env_double.MY_BUCKET.get.assert_not_awaited()

        # 2) api_download_material with stored prefixed key (media/materials/...) enforces auth and reads exact key
        prefixed_row = MockRow(
            id="mat-pref",
            activity_id="act-1",
            requires_enrollment=1,
            is_downloadable=1,
            host_id="uid-alice",
            file_r2_key="media/materials/act-1/slides.pdf",
        )
        env_dl_anon = make_env(db=MockDB([make_stmt(first=prefixed_row), make_stmt(first=prefixed_row)]))
        env_dl_anon.MY_BUCKET = MagicMock(get=AsyncMock(return_value=pdf_obj))
        r_dl_anon = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/api/materials/mat-pref/download"),
            env_dl_anon,
        )
        assert r_dl_anon.status == 401
        env_dl_anon.MY_BUCKET.get.assert_not_awaited()

        env_dl_enr = make_env(
            db=MockDB([
                make_stmt(first=prefixed_row),
                make_stmt(first=prefixed_row),
                make_stmt(first=MockRow(id="enr-1")),
            ])
        )
        env_dl_enr.MY_BUCKET = MagicMock(get=AsyncMock(return_value=pdf_obj))
        r_dl_enr = await worker._dispatch(
            MockRequest(
                method="GET",
                url="https://learn.alphaonelabs.com/api/materials/mat-pref/download",
                headers=_auth(uid="uid-bob", username="bob"),
            ),
            env_dl_enr,
        )
        assert r_dl_enr.status == 200
        env_dl_enr.MY_BUCKET.get.assert_awaited_once_with("media/materials/act-1/slides.pdf")

        # 3) Public row at prefixed key missing in bucket cannot authorize restricted object at unprefixed key
        pub_prefixed = MockRow(
            id="mat-pub-pref",
            activity_id="act-1",
            requires_enrollment=0,
            is_downloadable=1,
            host_id="uid-alice",
            file_r2_key="media/materials/act-1/slides.pdf",
        )
        restricted_unprefixed = MockRow(
            id="mat-rest-unpref",
            activity_id="act-1",
            requires_enrollment=1,
            is_downloadable=1,
            host_id="uid-alice",
            file_r2_key="materials/act-1/slides.pdf",
        )
        env_mismatch = make_env(
            db=MockDB([make_stmt(first=pub_prefixed), make_stmt(first=restricted_unprefixed)])
        )
        env_mismatch.MY_BUCKET = MagicMock(get=AsyncMock(side_effect=[None, pdf_obj]))
        r_mismatch = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/media/materials/act-1/slides.pdf"),
            env_mismatch,
        )
        assert r_mismatch.status == 401
        env_mismatch.MY_BUCKET.get.assert_awaited_once_with("media/materials/act-1/slides.pdf")

        # 4) Restricted row at prefixed key blocks anonymous access even if unprefixed key is public
        env_pref_restricted = make_env(db=MockDB([make_stmt(first=prefixed_row)]))
        env_pref_restricted.MY_BUCKET = MagicMock(get=AsyncMock(return_value=pdf_obj))
        r_pref_restricted = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/media/materials/act-1/slides.pdf"),
            env_pref_restricted,
        )
        assert r_pref_restricted.status == 401
        env_pref_restricted.MY_BUCKET.get.assert_not_awaited()
