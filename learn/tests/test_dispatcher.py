"""
Tests for the main request dispatcher _dispatch() and on_fetch().

Covers routing of all API endpoints, OPTIONS preflight, admin-page guard,
unknown API paths (404), and static-file serving.
"""

import json
import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock
from urllib.parse import urlparse

import pytest

from tests.helpers import (
    MockRequest, MockRow, MockDB, make_env, make_stmt,
    json_request, basic_auth_header, set_static_content, load_worker,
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
