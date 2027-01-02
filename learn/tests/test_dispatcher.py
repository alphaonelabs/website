"""
Tests for the main request dispatcher _dispatch() and on_fetch().

Covers routing of all API endpoints, OPTIONS preflight, admin-page guard,
unknown API paths (404), and static-file serving.
"""

import asyncio
import json

import pytest
import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlparse

from tests.helpers import (
    MockDB,
    MockRequest,
    MockRow,
    basic_auth_header,
    json_request,
    load_worker,
    make_env,
    make_stmt,
    set_static_content,
)
from tests.test_d1_parameter_limit import SQLiteD1

worker = load_worker()

SECRET = "test-encryption-key"
JWT = "test-jwt-secret"


def _parse(resp):
    return json.loads(resp.body)


def _token(uid="u-1", username="alice", role="member"):
    return worker.create_token(uid, username, role, JWT)


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# OPTIONS preflight
# ---------------------------------------------------------------------------

class TestOptionsPreflight:
    async def test_options_returns_204(self):
        req = MockRequest(method="OPTIONS", url="http://localhost/api/register")
        r = await worker._dispatch(req, make_env())
        assert r.status == 204

    async def test_options_cors_headers(self):
        req = MockRequest(method="OPTIONS", url="http://localhost/api/login")
        r = await worker._dispatch(req, make_env())
        assert r.headers.get("Access-Control-Allow-Origin") == "*"
        assert "GET" in r.headers.get("Access-Control-Allow-Methods", "")

    async def test_options_on_any_path(self):
        for path in ("/api/activities", "/api/join", "/api/dashboard"):
            req = MockRequest(method="OPTIONS", url=f"http://localhost{path}")
            r = await worker._dispatch(req, make_env())
            assert r.status == 204, f"OPTIONS on {path} expected 204"


# ---------------------------------------------------------------------------
# Admin page routing
# ---------------------------------------------------------------------------

class TestAdminPageRouting:
    def _admin_env(self, admin_url="/admin"):
        env = make_env(admin_url=admin_url)
        set_static_content(env, "<html>admin</html>")
        return env

    async def test_admin_page_no_auth_returns_401(self):
        req = MockRequest(method="GET", url="http://localhost/admin")
        r = await worker._dispatch(req, make_env())
        assert r.status == 401

    async def test_admin_page_with_auth(self):
        req = MockRequest(
            method="GET", url="http://localhost/admin",
            headers={"Authorization": basic_auth_header("admin", "adminpass")},
        )
        env = self._admin_env()
        r = await worker._dispatch(req, env)
        # Serves the admin HTML
        assert r.status == 200

    async def test_admin_page_wrong_method_not_intercepted(self):
        # POST to /admin is not the admin guard path (only GET)
        req = MockRequest(
            method="POST", url="http://localhost/admin",
            headers={"Authorization": basic_auth_header("admin", "adminpass")},
        )
        env = self._admin_env()
        # POST /admin falls through to static serving
        r = await worker._dispatch(req, env)
        # Static mock returns HTML → 200
        assert r.status == 200


# ---------------------------------------------------------------------------
# API routing
# ---------------------------------------------------------------------------

class TestApiRouting:
    async def test_post_register_routed(self):
        req = json_request("/api/register", {"username": "x", "email": "x@x.com", "password": "pass1234"})
        # Missing fields triggers 400 before any DB call
        r = await worker._dispatch(req, make_env())
        assert r.status in (200, 400, 409, 500)  # reached the handler

    async def test_post_login_routed(self):
        req = json_request("/api/login", {"username": "x", "password": "pass1234"})
        env = make_env(db=MockDB([make_stmt(first=None)]))
        r = await worker._dispatch(req, env)
        assert r.status == 401  # user not found

    async def test_get_activities_routed(self):
        env = make_env(db=MockDB([make_stmt(all_results=[])]))
        req = MockRequest(method="GET", url="http://localhost/api/activities")
        r = await worker._dispatch(req, env)
        assert r.status == 200
        assert "activities" in _parse(r)

    async def test_post_activities_routed(self):
        req = json_request("/api/activities", {"title": "Test"})
        r = await worker._dispatch(req, make_env())
        assert r.status == 401  # no auth → 401

    async def test_get_activity_by_id_routed(self):
        env = make_env(db=MockDB([make_stmt(first=None)]))
        req = MockRequest(method="GET", url="http://localhost/api/activities/some-id")
        r = await worker._dispatch(req, env)
        assert r.status == 404  # not found

    async def test_post_join_routed(self):
        req = json_request("/api/join", {"activity_id": "act-1"})
        r = await worker._dispatch(req, make_env())
        assert r.status == 401  # no auth

    async def test_get_dashboard_routed(self):
        req = MockRequest(method="GET", url="http://localhost/api/dashboard")
        r = await worker._dispatch(req, make_env())
        assert r.status == 401  # no auth

    async def test_post_sessions_routed(self):
        req = json_request("/api/sessions", {})
        r = await worker._dispatch(req, make_env())
        assert r.status == 401  # no auth

    async def test_get_tags_routed(self):
        env = make_env(db=MockDB([make_stmt(all_results=[])]))
        req = MockRequest(method="GET", url="http://localhost/api/tags")
        r = await worker._dispatch(req, env)
        assert r.status == 200
        assert "tags" in _parse(r)

    async def test_post_activity_tags_routed(self):
        req = json_request("/api/activity-tags", {})
        r = await worker._dispatch(req, make_env())
        assert r.status == 401  # no auth

    async def test_get_admin_table_counts_routed(self):
        req = MockRequest(method="GET", url="http://localhost/api/admin/table-counts")
        r = await worker._dispatch(req, make_env())
        assert r.status == 401  # no auth

    async def test_unknown_api_path_returns_404(self):
        req = MockRequest(method="GET", url="http://localhost/api/unknown-endpoint")
        r = await worker._dispatch(req, make_env())
        assert r.status == 404

    async def test_unknown_api_path_error_message(self):
        req = MockRequest(method="GET", url="http://localhost/api/does-not-exist")
        r = await worker._dispatch(req, make_env())
        assert "error" in _parse(r)

    async def test_activity_id_with_hyphens(self):
        env = make_env(db=MockDB([make_stmt(first=None)]))
        req = MockRequest(method="GET", url="http://localhost/api/activities/act-py-begin")
        r = await worker._dispatch(req, env)
        assert r.status == 404  # not found, but reached the handler

    async def test_activity_id_with_underscores(self):
        env = make_env(db=MockDB([make_stmt(first=None)]))
        req = MockRequest(method="GET", url="http://localhost/api/activities/act_001")
        r = await worker._dispatch(req, env)
        assert r.status == 404


# ---------------------------------------------------------------------------
# Static file serving
# ---------------------------------------------------------------------------

class TestStaticFileServing:
    def _env(self, content=None):
        env = make_env()
        set_static_content(env, content)
        return env

    async def test_root_serves_index_html(self):
        env = self._env("<html>index</html>")
        req = MockRequest(method="GET", url="http://localhost/")
        r = await worker._dispatch(req, env)
        assert r.status == 200

    async def test_missing_file_serves_404(self):
        env = self._env(None)
        req = MockRequest(method="GET", url="http://localhost/nonexistent-page")
        r = await worker._dispatch(req, env)
        assert r.status == 404

    async def test_affiliations_clean_route_serves_page(self):
        env = self._env("<html>affiliations rendered</html>")
        req = MockRequest(method="GET", url="http://localhost/affiliations")
        r = await worker._dispatch(req, env)
        assert r.status == 200

    async def test_missing_file_renders_404_template_without_raw_tags(self):
        from unittest.mock import MagicMock
        env = make_env()

        async def mock_get(key, *args, **kwargs):
            if key == "404.html":
                return "{% extends 'base.html' %}{% block content %}Path: {{ requested_path }}{% endblock %}"
            return None
        sc = MagicMock()
        sc.get = AsyncMock(side_effect=mock_get)
        setattr(env, "__STATIC_CONTENT", sc)

        req = MockRequest(method="GET", url="http://localhost/nonexistent-page")
        r = await worker._dispatch(req, env)
        assert r.status == 404
        assert "{%" not in r.body
        assert "{{" not in r.body

    async def test_html_content_type(self):
        env = self._env("<html>page</html>")
        req = MockRequest(method="GET", url="http://localhost/dashboard")
        r = await worker._dispatch(req, env)
        assert r.status == 200

    async def test_extension_added_for_extensionless_paths(self):
        # /dashboard has no extension; serve_static appends .html
        env = self._env("<html>dashboard</html>")
        req = MockRequest(method="GET", url="http://localhost/dashboard")
        r = await worker._dispatch(req, env)
        assert r.status == 200


# ---------------------------------------------------------------------------
# on_fetch() top-level handler
# ---------------------------------------------------------------------------

class TestOnFetch:
    async def test_on_fetch_delegates_to_dispatch(self):
        env = make_env(db=MockDB([make_stmt(all_results=[])]))
        req = MockRequest(method="GET", url="http://localhost/api/activities")
        r = await worker.on_fetch(req, env)
        assert r.status == 200

    async def test_on_fetch_options(self):
        req = MockRequest(method="OPTIONS", url="http://localhost/api/register")
        r = await worker.on_fetch(req, make_env())
        assert r.status == 204


# ---------------------------------------------------------------------------
# POST /api/init and /api/seed routing
# ---------------------------------------------------------------------------

class TestInitAndSeedRouting:
    async def test_post_init_calls_init_db(self):
        """POST /api/init with admin credentials initialises the database."""
        # All DDL statements succeed silently
        stmts = [make_stmt() for _ in range(20)]
        env = make_env(db=MockDB(stmts))
        req = MockRequest(
            method="POST",
            url="http://localhost/api/init",
            headers={"Authorization": basic_auth_header("admin", "adminpass")},
        )
        r = await worker._dispatch(req, env)
        assert r.status == 200
        assert _parse(r)["success"] is True

    async def test_post_init_without_auth_returns_401(self):
        """Without credentials /api/init is refused and runs no SQL."""
        env = make_env()
        req = MockRequest(method="POST", url="http://localhost/api/init")
        r = await worker._dispatch(req, env)
        assert r.status == 401
        assert env.DB._idx == 0

    async def test_post_init_wrong_basic_auth_does_not_run(self):
        """Wrong credentials are refused and run no SQL."""
        env = make_env()
        req = MockRequest(
            method="POST",
            url="http://localhost/api/init",
            headers={"Authorization": basic_auth_header("admin", "wrong")},
        )
        r = await worker._dispatch(req, env)
        assert r.status == 401
        assert env.DB._idx == 0

    async def test_post_init_non_ascii_wrong_credentials_return_401(self):
        """Non-ASCII credentials that don't match are refused normally (not a 500)."""
        env = make_env()
        req = MockRequest(
            method="POST",
            url="http://localhost/api/init",
            headers={"Authorization": basic_auth_header("ädmin", "pässwörd")},
        )
        r = await worker._dispatch(req, env)
        assert r.status == 401
        assert env.DB._idx == 0

    async def test_post_init_non_ascii_admin_credentials_work(self):
        """Valid non-ASCII admin credentials can initialise the database."""
        stmts = [make_stmt() for _ in range(20)]
        env = make_env(db=MockDB(stmts), admin_user="ädmin", admin_pass="pässwörd")
        req = MockRequest(
            method="POST",
            url="http://localhost/api/init",
            headers={"Authorization": basic_auth_header("ädmin", "pässwörd")},
        )
        r = await worker._dispatch(req, env)
        assert r.status == 200

    async def test_post_init_wrong_method_returns_404(self):
        env = make_env()
        req = MockRequest(method="GET", url="http://localhost/api/init")
        r = await worker._dispatch(req, env)
        assert r.status == 404

    async def test_post_seed_without_auth_returns_401(self):
        env = make_env()
        req = MockRequest(method="POST", url="http://localhost/api/seed")
        r = await worker._dispatch(req, env)
        assert r.status == 401
        assert env.DB._idx == 0

    async def test_post_seed_wrong_basic_auth_does_not_seed(self):
        env = make_env()
        req = MockRequest(
            method="POST",
            url="http://localhost/api/seed",
            headers={"Authorization": basic_auth_header("admin", "wrong")},
        )
        r = await worker._dispatch(req, env)
        assert r.status == 401
        assert env.DB._idx == 0

    async def test_post_seed_with_admin_auth_seeds(self, monkeypatch):
        seeded = {}

        async def fake_init(_env):
            seeded["init"] = True

        async def fake_seed(_env, key):
            seeded["key"] = key

        monkeypatch.setattr(worker, "init_db", fake_init)
        monkeypatch.setattr(worker, "seed_db", fake_seed)
        env = make_env()
        req = MockRequest(
            method="POST",
            url="http://localhost/api/seed",
            headers={"Authorization": basic_auth_header("admin", "adminpass")},
        )
        r = await worker._dispatch(req, env)
        assert r.status == 200
        assert _parse(r)["success"] is True
        assert seeded == {"init": True, "key": "test-encryption-key"}


# Study groups redirection
class TestStudyGroupRedirection:
    async def test_study_groups_serves_static_page(self):
        env = make_env()
        set_static_content(env, "<html>study groups</html>")
        req = MockRequest(method="GET", url="http://localhost/study-groups")
        r = await worker._dispatch(req, env)
        assert r.status == 200

    async def test_study_groups_html_serves_static_page(self):
        env = make_env()
        set_static_content(env, "<html>study groups</html>")
        req = MockRequest(method="GET", url="http://localhost/study-groups.html")
        r = await worker._dispatch(req, env)
        assert r.status == 200

    @pytest.mark.parametrize("url", ["/activity/py", "/activity?slug=py", "/activity?id=act-1"])
    @pytest.mark.parametrize("row,status", [
        (MockRow(status="published"), 200), (MockRow(status="draft"), 404),
        (MockRow(status="archived"), 404), (None, 404),
    ])
    async def test_activity_page_status_follows_visibility(self, url, row, status):
        env = make_env(db=MockDB([make_stmt(first=row)]))
        set_static_content(env, "<html>activity page</html>")
        r = await worker._dispatch(MockRequest(method="GET", url="http://localhost" + url), env)
        assert r.status == status
        assert "activity page" in r.body  # the host's script still needs the page

    async def test_study_group_slug_redirects_to_activity_slug(self):
        env = make_env()
        req = MockRequest(method="GET", url="http://localhost/study-groups/my-awesome-group")
        r = await worker._dispatch(req, env)
        assert r.status == 302
        assert r.headers.get("Location") == "http://localhost/activity/my-awesome-group"

    async def test_study_group_singular_slug_redirects_to_activity_slug(self):
        env = make_env()
        req = MockRequest(method="GET", url="http://localhost/study-group/my-awesome-group")
        r = await worker._dispatch(req, env)
        assert r.status == 302
        assert r.headers.get("Location") == "http://localhost/activity/my-awesome-group"


# ---------------------------------------------------------------------------
# Rate limiting tests (Issue 4)
# ---------------------------------------------------------------------------

class TestAuthRateLimiting:
    @pytest.fixture(autouse=True)
    def setup_limiter(self):
        worker._AUTH_RATE_LIMIT_STATE.clear()
        yield
        worker._AUTH_RATE_LIMIT_STATE.clear()

    async def test_burst_login_returns_429_after_5_failed_attempts(self):
        env = make_env(db=MockDB([make_stmt(first=None) for _ in range(12)]))
        ip = "198.51.100.55"

        for i in range(5):
            req = json_request(
                "/api/login",
                {"username": f"user{i}", "password": "WrongPassword1!"},
                headers={"CF-Connecting-IP": ip},
            )
            r = await worker._dispatch(req, env)
            assert r.status == 401, f"Attempt {i+1} should return 401, got {r.status}"

        # 6th burst request must be blocked
        blocked_req = json_request(
            "/api/login",
            {"username": "user5", "password": "WrongPassword1!"},
            headers={"CF-Connecting-IP": ip},
        )
        r_blocked = await worker._dispatch(blocked_req, env)
        assert r_blocked.status == 429
        assert "Retry-After" in r_blocked.headers
        assert int(r_blocked.headers["Retry-After"]) > 0
        assert "Too many requests" in _parse(r_blocked).get("error", "")

    async def test_burst_register_returns_429_after_5_attempts(self):
        env = make_env(db=MockDB([make_stmt() for _ in range(12)]))
        ip = "198.51.100.56"

        for i in range(5):
            req = json_request(
                "/api/register",
                {"username": f"user{i}", "email": f"user{i}@example.com", "password": "SuperSecret123!"},
                headers={"CF-Connecting-IP": ip},
            )
            r = await worker._dispatch(req, env)
            assert r.status == 200, f"Attempt {i+1} should return 200, got {r.status}"

        blocked_req = json_request(
            "/api/register",
            {"username": "user5", "email": "user5@example.com", "password": "SuperSecret123!"},
            headers={"CF-Connecting-IP": ip},
        )
        r_blocked = await worker._dispatch(blocked_req, env)
        assert r_blocked.status == 429
        assert "Retry-After" in r_blocked.headers
        assert int(r_blocked.headers["Retry-After"]) > 0

    async def test_burst_forgot_password_returns_429_after_5_attempts(self):
        env = make_env(db=MockDB([make_stmt(first=None) for _ in range(12)]))
        ip = "198.51.100.57"

        for i in range(5):
            req = json_request(
                "/api/forgot-password",
                {"email": f"test{i}@example.com"},
                headers={"CF-Connecting-IP": ip},
            )
            r = await worker._dispatch(req, env)
            assert r.status == 200, f"Attempt {i+1} should return 200, got {r.status}"

        blocked_req = json_request(
            "/api/forgot-password",
            {"email": "test5@example.com"},
            headers={"CF-Connecting-IP": ip},
        )
        r_blocked = await worker._dispatch(blocked_req, env)
        assert r_blocked.status == 429
        assert "Retry-After" in r_blocked.headers
        assert int(r_blocked.headers["Retry-After"]) > 0

    async def test_rate_limiting_via_durable_object_actor(self):
        do = worker.RateLimiterDO()
        mock_binding = MagicMock()
        mock_binding.idFromName.return_value = "rate_limiter_id"
        mock_binding.get.return_value = do

        env = make_env(db=MockDB([make_stmt(first=None) for _ in range(12)]))
        env.RATE_LIMITER_DO = mock_binding

        ip = "198.51.100.77"
        for i in range(5):
            req = json_request(
                "/api/login",
                {"username": f"user{i}", "password": "WrongPassword1!"},
                headers={"CF-Connecting-IP": ip},
            )
            r = await worker._dispatch(req, env)
            assert r.status == 401

        blocked_req = json_request(
            "/api/login",
            {"username": "user5", "password": "WrongPassword1!"},
            headers={"CF-Connecting-IP": ip},
        )
        r_blocked = await worker._dispatch(blocked_req, env)
        assert r_blocked.status == 429
        assert "Retry-After" in r_blocked.headers
        assert int(r_blocked.headers["Retry-After"]) > 0
        assert len(do.windows) > 0

    async def test_rate_limiting_via_kv_store(self):
        storage = {}
        mock_kv = MagicMock()
        async def mock_get(key):
            return storage.get(key)
        async def mock_put(key, val, expirationTtl=None):
            storage[key] = val
        mock_kv.get = AsyncMock(side_effect=mock_get)
        mock_kv.put = AsyncMock(side_effect=mock_put)

        env = make_env(db=MockDB([make_stmt(first=None) for _ in range(12)]))
        env.RATE_LIMIT_KV = mock_kv

        ip = "198.51.100.88"
        for i in range(5):
            req = json_request(
                "/api/login",
                {"username": f"user{i}", "password": "WrongPassword1!"},
                headers={"CF-Connecting-IP": ip},
            )
            r = await worker._dispatch(req, env)
            assert r.status == 401

        blocked_req = json_request(
            "/api/login",
            {"username": "user5", "password": "WrongPassword1!"},
            headers={"CF-Connecting-IP": ip},
        )
        r_blocked = await worker._dispatch(blocked_req, env)
        assert r_blocked.status == 429
        assert "Retry-After" in r_blocked.headers
        assert any(k.startswith("rl:") for k in storage)

    async def test_username_hash_rate_limiting_across_different_ips(self):
        env = make_env(db=MockDB([make_stmt(first=None) for _ in range(60)]))
        username = "target_victim"

        for i in range(25):
            req = json_request(
                "/api/login",
                {"username": username, "password": "WrongPassword1!"},
                headers={"CF-Connecting-IP": f"203.0.113.{i+1}"},
            )
            r = await worker._dispatch(req, env)
            assert r.status == 401

        # 26th attempt from a fresh new IP targeting same user is blocked by username_hash
        blocked_req = json_request(
            "/api/login",
            {"username": username, "password": "WrongPassword1!"},
            headers={"CF-Connecting-IP": "203.0.113.99"},
        )
        r_blocked = await worker._dispatch(blocked_req, env)
        assert r_blocked.status == 429
        assert "Retry-After" in r_blocked.headers
        assert _parse(r_blocked).get("error") == "Too many requests"

    async def test_rate_limiter_do_sliding_window_expiry(self):
        do = worker.RateLimiterDO()
        key = "test:client:1"

        # 5 attempts at t = 1000
        for _ in range(5):
            res = await do.check_limit(key, max_attempts=5, window_seconds=60, now=1000)
            assert res["allowed"] is True

        # 6th attempt at t = 1000 is blocked
        blocked = await do.check_limit(key, max_attempts=5, window_seconds=60, now=1000)
        assert blocked["allowed"] is False
        assert blocked["retry_after"] == 60

        # Attempt after 61 seconds (t = 1061) is allowed because window slid
        allowed_later = await do.check_limit(key, max_attempts=5, window_seconds=60, now=1061)
        assert allowed_later["allowed"] is True

    async def test_rate_limiter_do_storage_error_falls_back_to_kv(self):
        mock_storage = MagicMock()
        mock_storage.get = AsyncMock(side_effect=RuntimeError("Storage connection failed"))
        mock_ctx = MagicMock()
        mock_ctx.storage = mock_storage
        do = worker.RateLimiterDO(ctx=mock_ctx)

        mock_binding = MagicMock()
        mock_binding.idFromName.return_value = "rate_limiter_id"
        mock_binding.get.return_value = do

        storage = {}
        mock_kv = MagicMock()
        async def mock_get(key):
            return storage.get(key)
        async def mock_put(key, val, expirationTtl=None):
            storage[key] = val
        mock_kv.get = AsyncMock(side_effect=mock_get)
        mock_kv.put = AsyncMock(side_effect=mock_put)

        env = make_env(db=MockDB([make_stmt(first=None) for _ in range(12)]))
        env.RATE_LIMITER_DO = mock_binding
        env.RATE_LIMIT_KV = mock_kv

        ip = "198.51.100.99"
        for i in range(5):
            req = json_request(
                "/api/login",
                {"username": f"user{i}", "password": "WrongPassword1!"},
                headers={"CF-Connecting-IP": ip},
            )
            r = await worker._dispatch(req, env)
            assert r.status == 401

        blocked_req = json_request(
            "/api/login",
            {"username": "user5", "password": "WrongPassword1!"},
            headers={"CF-Connecting-IP": ip},
        )
        r_blocked = await worker._dispatch(blocked_req, env)
        assert r_blocked.status == 429
        assert "Retry-After" in r_blocked.headers
        assert any(k.startswith("rl:") for k in storage)

    async def test_missing_cf_connecting_ip_returns_429(self):
        env = make_env()
        req = MockRequest(method="POST", url="http://localhost/api/login", body=json.dumps({"username": "a", "password": "b"}),
                          headers={"CF-Connecting-IP": ""})
        r = await worker._dispatch(req, env)
        assert r.status == 429
        assert "Retry-After" in r.headers
        assert _parse(r).get("error") == "Too many requests"

    async def test_rate_limiter_do_restores_and_persists_storage(self):
        stored = {"rl:login:198.51.100.1": json.dumps([1000.0, 1001.0, 1002.0, 1003.0])}
        mock_storage = MagicMock()
        mock_storage.get = AsyncMock(side_effect=lambda k: stored.get(k))
        async def mock_put(k, v):
            stored[k] = v
        mock_storage.put = AsyncMock(side_effect=mock_put)
        mock_storage.delete = AsyncMock()
        mock_ctx = MagicMock()
        mock_ctx.storage = mock_storage

        do = worker.RateLimiterDO(ctx=mock_ctx)
        res5 = await do.check_limit("login:198.51.100.1", max_attempts=5, window_seconds=60, now=1004.0)
        assert res5["allowed"] is True
        assert res5["count"] == 5
        assert json.loads(stored["rl:login:198.51.100.1"]) == [1000.0, 1001.0, 1002.0, 1003.0, 1004.0]

        res6 = await do.check_limit("login:198.51.100.1", max_attempts=5, window_seconds=60, now=1005.0)
        assert res6["allowed"] is False
        assert res6["retry_after"] == 55

    async def test_rate_limiter_alarm_sweeps_keys_saved_before_a_restart(self):
        now = worker.time.time()
        stored = {f"rl:old{i:04}": json.dumps([now - 500]) for i in range(1100)}
        stored.update({"rl:recent": json.dumps([now - 100]), "max_window": 120, "other": "kept"})
        storage = MagicMock()

        async def get(k):
            return stored.get(k)

        async def delete(k):
            stored.pop(k, None)

        async def list_(prefix, limit, startAfter=""):
            names = sorted(k for k in stored if k.startswith(prefix) and k > startAfter)
            return {k: stored[k] for k in names[:limit]}
        storage.get, storage.delete, storage.list = get, delete, list_
        storage.setAlarm = AsyncMock()
        do = worker.RateLimiterDO(ctx=MagicMock(storage=storage))

        await do.on_alarm()
        assert set(stored) == {"rl:recent", "max_window", "other"}
        storage.setAlarm.assert_awaited_once()  # the recent key still needs a later sweep

        stored["rl:recent"] = json.dumps([now - 121])
        await do.on_alarm()
        assert set(stored) == {"max_window", "other"}
        storage.setAlarm.assert_awaited_once()

    async def test_kv_failure_falls_back_to_memory(self):
        class JsError(Exception):
            pass
        kv = MagicMock()
        kv.get = AsyncMock(side_effect=JsError("KV down"))
        env = make_env()
        env.RATE_LIMIT_KV = kv
        assert await worker._eval_rate_limit(env, "login:kv", 1, 60, 1000.0) is None
        assert (await worker._eval_rate_limit(env, "login:kv", 1, 60, 1001.0)).status == 429

    async def test_rate_limiter_do_on_fetch_paths(self):
        do = worker.RateLimiterDO()
        bad_type_req = worker.SimpleRequest(method="POST", url="http://rate-limiter/check", body=json.dumps([1, 2, 3]))
        bad_type_resp = await do.on_fetch(bad_type_req)
        assert bad_type_resp.status == 400

        bad_json_req = worker.SimpleRequest(method="POST", url="http://rate-limiter/check", body="{invalid")
        bad_json_resp = await do.on_fetch(bad_json_req)
        assert bad_json_resp.status == 400

        for i in range(5):
            req = worker.SimpleRequest(
                method="POST",
                url="http://rate-limiter/check",
                body=json.dumps({"key": "fetch:ip", "max_attempts": 5, "window_seconds": 60, "now": 2000.0 + i}),
            )
            resp = await do.on_fetch(req)
            assert resp.status == 200

        blocked_req = worker.SimpleRequest(
            method="POST",
            url="http://rate-limiter/check",
            body=json.dumps({"key": "fetch:ip", "max_attempts": 5, "window_seconds": 60, "now": 2005.0}),
        )
        blocked_resp = await do.on_fetch(blocked_req)
        assert blocked_resp.status == 429
        assert blocked_resp.headers.get("Retry-After") == "55"

    async def test_eval_rate_limit_fetch_stub_non_200_falls_back_to_kv(self):
        mock_stub = MagicMock(spec=["fetch"])
        mock_stub.fetch = AsyncMock(return_value=worker.Response(json.dumps({"error": "bad"}), status=400))
        mock_binding = MagicMock()
        mock_binding.idFromName.return_value = "id"
        mock_binding.get.return_value = mock_stub

        storage = {}
        mock_kv = MagicMock()
        mock_kv.get = AsyncMock(side_effect=lambda k: storage.get(k))
        async def mock_put(k, v, expirationTtl=None):
            storage[k] = v
        mock_kv.put = AsyncMock(side_effect=mock_put)

        env = make_env()
        env.RATE_LIMITER_DO = mock_binding
        env.RATE_LIMIT_KV = mock_kv

        res = await worker._eval_rate_limit(env, "login:198.51.100.2", max_attempts=1, window_seconds=60, now=1000.0)
        assert res is None
        assert "rl:login:198.51.100.2" in storage
        blocked = await worker._eval_rate_limit(env, "login:198.51.100.2", max_attempts=1, window_seconds=60, now=1001.0)
        assert blocked is not None
        assert blocked.status == 429

    async def test_kv_best_effort_fallback_under_concurrency(self):
        storage = {}
        mock_kv = MagicMock()
        async def mock_get(key):
            await asyncio.sleep(0)
            return storage.get(key)
        async def mock_put(key, val, expirationTtl=None):
            storage[key] = val
        mock_kv.get = AsyncMock(side_effect=mock_get)
        mock_kv.put = AsyncMock(side_effect=mock_put)

        env = make_env()
        env.RATE_LIMIT_KV = mock_kv

        # KV fallback is best-effort under concurrent requests (no atomic CAS);
        # verify concurrent calls complete cleanly and record state without crashing.
        results = await asyncio.gather(*[
            worker._eval_rate_limit(env, "login:concurrent", max_attempts=5, window_seconds=60, now=3000.0)
            for _ in range(10)
        ])
        assert all(r is None or r.status == 429 for r in results)
        assert "rl:login:concurrent" in storage
# SEO: /sitemap.xml and /robots.txt
# ---------------------------------------------------------------------------

_SITEMAP_NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def _parse_sitemap_paths(xml_body, expected_scheme, expected_netloc):
    root = ET.fromstring(xml_body)
    assert root.tag == "{http://www.sitemaps.org/schemas/sitemap/0.9}urlset"
    paths = {}
    for url_el in root.findall("sm:url", _SITEMAP_NS):
        loc = url_el.findtext("sm:loc", default="", namespaces=_SITEMAP_NS)
        lastmod = url_el.findtext("sm:lastmod", default="", namespaces=_SITEMAP_NS)
        changefreq = url_el.findtext("sm:changefreq", default="", namespaces=_SITEMAP_NS)
        parsed = urlparse(loc)
        assert parsed.scheme == expected_scheme
        assert parsed.netloc == expected_netloc
        assert lastmod
        assert changefreq
        paths[parsed.path] = (lastmod, changefreq)
    return paths


class TestSeoSitemapAndRobots:
    async def test_sitemap_xml_includes_active_activity_slugs_and_static_pages(self):
        rows = [
            MockRow(
                id="act-1",
                slug="python-beginners",
                status="published",
                invite_only=0,
                created_at="2026-04-05 12:30:00",
            ),
            MockRow(
                id="act-2",
                slug="ml-waitlist",
                status="waitlist",
                invite_only=0,
                created_at="2026-05-01T09:15:00Z",
            ),
            MockRow(
                id="act-3",
                slug="",
                status="published",
                invite_only=0,
                created_at="2026-05-02",
            ),
            MockRow(
                id="act-draft",
                slug="hidden-draft",
                status="draft",
                invite_only=0,
                created_at="2026-05-03",
            ),
            MockRow(
                id="act-archived",
                slug="old-archived",
                status="archived",
                invite_only=0,
                created_at="2026-05-03",
            ),
            MockRow(
                id="act-invite",
                slug="invite-only-club",
                status="published",
                invite_only=1,
                created_at="2026-05-03",
            ),
        ]
        env = make_env(db=MockDB([make_stmt(all_results=rows)]))
        req = MockRequest(method="GET", url="https://learn.alphaonelabs.com/sitemap.xml")
        r = await worker._dispatch(req, env)

        assert r.status == 200
        assert "application/xml" in r.headers.get("Content-Type", "")

        paths = _parse_sitemap_paths(r.body, "https", "learn.alphaonelabs.com")

        assert paths["/"] == (worker._SITEMAP_STATIC_LASTMOD, "daily")
        assert paths["/activity"] == (worker._SITEMAP_STATIC_LASTMOD, "daily")
        assert paths["/blog"] == (worker._SITEMAP_STATIC_LASTMOD, "daily")
        assert paths["/forum"] == (worker._SITEMAP_STATIC_LASTMOD, "daily")

        assert paths["/activity/python-beginners"] == ("2026-04-05", "weekly")
        assert paths["/activity/ml-waitlist"] == ("2026-05-01", "weekly")
        assert paths["/activity/act-3"] == ("2026-05-02", "weekly")

        assert "/activity/hidden-draft" not in paths
        assert "/activity/old-archived" not in paths
        assert "/activity/invite-only-club" not in paths
        assert "/dashboard" not in paths
        assert "/profile" not in paths

    async def test_sitemap_xml_leaves_out_activities_of_deleted_hosts(self):
        db = SQLiteD1()
        db.conn.executescript("""
            CREATE TABLE users (id TEXT, password_hash TEXT);
            CREATE TABLE activities (id TEXT, slug TEXT, status TEXT, invite_only INTEGER, created_at TEXT, host_id TEXT);
            INSERT INTO users VALUES ('live', 'hash'), ('gone', 'deleted:abc');
            INSERT INTO activities VALUES
                ('a1', 'live-course', 'published', 0, '2026-06-01', 'live'),
                ('a2', 'gone-course', 'published', 0, '2026-06-01', 'gone');
        """)
        req = MockRequest(method="GET", url="http://localhost/sitemap.xml")
        r = await worker._dispatch(req, make_env(db=db))

        assert r.status == 200
        paths = _parse_sitemap_paths(r.body, "http", "localhost")
        assert "/activity/live-course" in paths
        assert "/activity/gone-course" not in paths

    async def test_sitemap_xml_escapes_special_slug_characters(self):
        rows = [
            MockRow(
                id="act-special",
                slug="c++ & python",
                status="published",
                invite_only=0,
                created_at="",
            ),
        ]
        env = make_env(db=MockDB([make_stmt(all_results=rows)]))
        req = MockRequest(method="GET", url="http://localhost/sitemap.xml")
        r = await worker._dispatch(req, env)

        assert r.status == 200
        paths = _parse_sitemap_paths(r.body, "http", "localhost")
        assert paths["/activity/c%2B%2B%20%26%20python"] == (worker._SITEMAP_STATIC_LASTMOD, "weekly")

    async def test_sitemap_xml_degrades_gracefully_without_activities_table(self):
        stmt = make_stmt()
        stmt.all = AsyncMock(side_effect=Exception("no such table: activities"))
        env = make_env(db=MockDB([stmt]))
        req = MockRequest(method="GET", url="http://localhost/sitemap.xml")
        r = await worker._dispatch(req, env)

        assert r.status == 200
        paths = _parse_sitemap_paths(r.body, "http", "localhost")
        assert "/" in paths

    async def test_robots_txt_points_to_sitemap_and_disallows_private_routes(self):
        env = make_env(admin_url="/secret-admin")
        req = MockRequest(method="GET", url="https://learn.alphaonelabs.com/robots.txt")
        r = await worker._dispatch(req, env)

        assert r.status == 200
        assert "text/plain" in r.headers.get("Content-Type", "")
        lines = set(r.body.splitlines())
        assert "User-agent: *" in lines
        assert "Allow: /" in lines
        assert "Disallow: /api/" in lines
        assert "secret-admin" not in r.body  # robots.txt is public
        for private_route in (
            "/dashboard",
            "/profile",
            "/messages",
            "/notifications",
            "/notification-preferences",
            "/cart",
            "/checkout-success",
            "/calendar",
            "/progress",
            "/quizzes",
            "/surveys",
            "/edit-activity",
            "/mentorship",
            "/teach",
            "/mentor-admin",
        ):
            assert f"Disallow: {private_route}" in lines
        sitemap_lines = [line for line in lines if line.startswith("Sitemap: ")]
        assert len(sitemap_lines) == 1
        sitemap_url = urlparse(sitemap_lines[0].split("Sitemap: ", 1)[1])
        assert sitemap_url.scheme == "https"
        assert sitemap_url.netloc == "learn.alphaonelabs.com"
        assert sitemap_url.path == "/sitemap.xml"

    async def test_head_requests_for_sitemap_and_robots(self):
        env_sitemap = make_env(db=MockDB([make_stmt(all_results=[])]))
        r_sitemap = await worker._dispatch(
            MockRequest(method="HEAD", url="https://learn.alphaonelabs.com/sitemap.xml"),
            env_sitemap,
        )
        assert r_sitemap.status == 200
        assert "application/xml" in r_sitemap.headers.get("Content-Type", "")

        env_robots = make_env()
        r_robots = await worker._dispatch(
            MockRequest(method="HEAD", url="https://learn.alphaonelabs.com/robots.txt"),
            env_robots,
        )
        assert r_robots.status == 200
        assert "text/plain" in r_robots.headers.get("Content-Type", "")

    async def test_sitemap_xml_deduplicates_and_falls_back_on_invalid_created_at(self):
        rows = [
            MockRow(
                id="act-1",
                slug="python-beginners",
                status="published",
                invite_only=0,
                created_at="not-a-date",
            ),
            MockRow(
                id="act-2",
                slug="python-beginners",
                status="published",
                invite_only=0,
                created_at="2026-06-01",
            ),
        ]
        env = make_env(db=MockDB([make_stmt(all_results=rows)]))
        req = MockRequest(method="GET", url="http://localhost/sitemap.xml")
        r = await worker._dispatch(req, env)

        assert r.status == 200
        paths = _parse_sitemap_paths(r.body, "http", "localhost")
        assert paths["/activity/python-beginners"] == (worker._SITEMAP_STATIC_LASTMOD, "weekly")

    async def test_on_fetch_serves_sitemap_without_page_view_insert(self):
        rows = [
            MockRow(id="act-1", slug="intro-to-rust", status="published", invite_only=0, created_at="2026-06-01"),
        ]
        env = make_env(db=MockDB([make_stmt(all_results=rows)]))
        req = MockRequest(
            method="GET",
            url="https://learn.alphaonelabs.com/sitemap.xml",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        r = await worker.on_fetch(req, env)

        assert r.status == 200
        assert env.DB._idx == 1
        paths = _parse_sitemap_paths(r.body, "https", "learn.alphaonelabs.com")
        assert "/activity/intro-to-rust" in paths


async def test_jwks_route_dispatches_correctly():
    req = MockRequest(
        method="GET",
        url="http://localhost/.well-known/jwks.json",
    )

    env = make_env()
    env.CREDENTIAL_PUBLIC_JWKS = ""

    response = await worker._dispatch(req, env)

    assert response.status == 200
    assert json.loads(response.body) == {"keys": []}
