"""
Tests for api_admin_table_counts() and admin-path access in _dispatch().
"""

import json
from tests.helpers import (
    load_worker, MockRequest, MockRow, MockDB, make_env, make_stmt, basic_auth_header,
    make_init_db_stmts,
)

worker = load_worker()


def _parse(resp):
    return json.loads(resp.body)


def _admin_req(user="admin", password="adminpass", url="http://localhost/api/admin/table-counts"):
    return MockRequest(
        method="GET",
        url=url,
        headers={"Authorization": basic_auth_header(user, password)},
    )


class TestApiAdminTableCounts:
    async def test_no_auth_returns_401(self):
        req = MockRequest(method="GET", url="http://localhost/api/admin/table-counts")
        r = await worker.api_admin_table_counts(req, make_env())
        assert r.status == 401

    async def test_wrong_credentials_returns_401(self):
        r = await worker.api_admin_table_counts(
            _admin_req(password="wrong"), make_env()
        )
        assert r.status == 401

    async def test_valid_credentials_returns_200(self):
        tables_row = MockRow(name="users")
        count_row = MockRow(cnt=5)
        env = make_env(db=MockDB([
            make_stmt(all_results=[tables_row]),  # sqlite_master query
            make_stmt(first=count_row),           # COUNT(*) for users
        ]))
        r = await worker.api_admin_table_counts(_admin_req(), env)
        assert r.status == 200

    async def test_returns_tables_list(self):
        tables = [MockRow(name="users"), MockRow(name="activities")]
        count_row = MockRow(cnt=3)
        env = make_env(db=MockDB([
            make_stmt(all_results=tables),
            make_stmt(first=count_row),
            make_stmt(first=count_row),
        ]))
        r = await worker.api_admin_table_counts(_admin_req(), env)
        data = _parse(r)
        assert "tables" in data
        assert len(data["tables"]) == 2

    async def test_each_table_has_name_and_count(self):
        tables = [MockRow(name="users")]
        count_row = MockRow(cnt=10)
        env = make_env(db=MockDB([
            make_stmt(all_results=tables),
            make_stmt(first=count_row),
        ]))
        r = await worker.api_admin_table_counts(_admin_req(), env)
        entry = _parse(r)["tables"][0]
        assert entry["table"] == "users"
        assert entry["count"] == 10

    async def test_empty_database_returns_empty_list(self):
        env = make_env(db=MockDB([make_stmt(all_results=[])]))
        r = await worker.api_admin_table_counts(_admin_req(), env)
        data = _parse(r)
        assert data["tables"] == []

    async def test_missing_table_initializes_schema_and_retries(self):
        tables_row = MockRow(name="users")
        count_row = MockRow(cnt=5)
        failing_count_stmt = make_stmt()
        failing_count_stmt.first.side_effect = Exception("D1_ERROR: no such table: users: SQLITE_ERROR")
        init_db_stmts = await make_init_db_stmts(worker)

        env = make_env(db=MockDB(
            [
                make_stmt(all_results=[tables_row]),  # initial sqlite_master query
                failing_count_stmt,                   # initial users count fails
            ]
            + init_db_stmts                           # init_db schema + migration statements
            + [
                make_stmt(all_results=[tables_row]),  # retried sqlite_master query
                make_stmt(first=count_row),           # retried users count succeeds
            ]
        ))

        r = await worker.api_admin_table_counts(_admin_req(), env)
        assert r.status == 200
        data = _parse(r)
        assert data["tables"] == [{"table": "users", "count": 5}]

    async def test_non_missing_table_error_is_raised(self):
        tables_row = MockRow(name="users")
        failing_count_stmt = make_stmt()
        failing_count_stmt.first.side_effect = Exception("DB unavailable")
        env = make_env(db=MockDB([
            make_stmt(all_results=[tables_row]),
            failing_count_stmt,
        ]))

        try:
            await worker.api_admin_table_counts(_admin_req(), env)
            assert False, "Expected exception to be raised"
        except Exception as e:
            assert "DB unavailable" in str(e)


def _enc(val: str) -> str:
    import base64
    return "v1:" + base64.b64encode(b"\x00" * 12 + val.encode()).decode()


def _bearer_headers(role="member", uid="uid-1", username="alice"):
    tok = worker.create_token(uid, username, role, "test-jwt-secret")
    return {"Authorization": f"Bearer {tok}"}


class TestAdminAuthProtection:
    async def test_all_admin_endpoints_reject_missing_wrong_and_non_admin_auth(self):
        paths = [
            "/api/admin/table-counts",
            "/api/admin/views",
            "/api/admin/metrics",
            "/api/admin/tables/users",
            "/api/admin/users/lookup?q=alice",
            "/admin",
            "/admin/api/metrics",
            "/admin/api/tables/users",
            "/admin/api/users/lookup?q=alice",
        ]
        for path in paths:
            env = make_env()
            # No auth -> 401
            r_no_auth = await worker._dispatch(
                MockRequest(method="GET", url=f"http://localhost{path}"), env
            )
            assert r_no_auth.status == 401, f"{path} without auth returned {r_no_auth.status}"

            # Wrong Basic Auth -> 401
            r_bad_basic = await worker._dispatch(
                MockRequest(
                    method="GET",
                    url=f"http://localhost{path}",
                    headers={"Authorization": basic_auth_header("admin", "wrongpass")},
                ),
                env,
            )
            assert r_bad_basic.status == 401, f"{path} with bad Basic returned {r_bad_basic.status}"

            # Non-admin Bearer JWT -> 403
            for role in ("member", "host"):
                r_non_admin = await worker._dispatch(
                    MockRequest(
                        method="GET",
                        url=f"http://localhost{path}",
                        headers=_bearer_headers(role=role),
                    ),
                    env,
                )
                assert r_non_admin.status == 403, f"{path} as {role} returned {r_non_admin.status}"

            # Admin Bearer JWT without Basic Auth -> 401
            r_bearer_admin = await worker._dispatch(
                MockRequest(
                    method="GET",
                    url=f"http://localhost{path}",
                    headers=_bearer_headers(role="admin"),
                ),
                env,
            )
            assert r_bearer_admin.status == 401, f"{path} with Bearer admin returned {r_bearer_admin.status}"


class TestApiAdminMetrics:
    async def test_returns_d1_storage_velocity_do_ws_and_errors(self):
        from unittest.mock import AsyncMock, MagicMock

        worker._RECENT_ERRORS.clear()
        worker._ERROR_METRICS["total"] = 0
        worker._ERROR_METRICS["sentry_sent"] = 0
        worker._ERROR_METRICS["sentry_failed"] = 0
        worker._ACTIVE_DO_ROOMS["classroom"].clear()
        worker._ACTIVE_DO_ROOMS["presence"].clear()

        # Record a sample exception in the isolate buffer
        await worker.capture_exception(
            RuntimeError("sample boom"),
            MockRequest(method="GET", url="http://localhost/api/activities?token=secret"),
            make_env(),
            "test.boom",
        )

        # Track one classroom DO room and one presence DO room
        worker._track_do_room("classroom", "room-1")
        worker._track_do_room("presence", "room-2")

        pragma_row = MockRow(page_count=128, page_size=4096)
        vel_row = MockRow(total_users=42, last_24h=3, last_7d=11, last_30d=25)
        daily_rows = [MockRow(day="2026-12-19", count=2), MockRow(day="2026-12-20", count=1)]

        env = make_env(db=MockDB([
            make_stmt(first=pragma_row),
            make_stmt(first=vel_row),
            make_stmt(all_results=daily_rows),
        ]))

        classroom_stub = MagicMock()
        classroom_stub.fetch = AsyncMock(return_value=worker.Response(
            json.dumps({"active_websockets": 4, "sessions": 4}), status=200
        ))
        env.CLASSROOM_DO = MagicMock()
        env.CLASSROOM_DO.idFromName = MagicMock(return_value="do-id-1")
        env.CLASSROOM_DO.get = MagicMock(return_value=classroom_stub)

        presence_stub = MagicMock()
        presence_stub.fetch = AsyncMock(return_value=worker.Response(
            json.dumps({"active_websockets": 7, "sessions": 7, "presence_users": 5}), status=200
        ))
        env.PRESENCE_DO = MagicMock()
        env.PRESENCE_DO.idFromName = MagicMock(return_value="do-id-2")
        env.PRESENCE_DO.get = MagicMock(return_value=presence_stub)

        r = await worker._dispatch(_admin_req(url="http://localhost/api/admin/metrics"), env)
        assert r.status == 200
        data = _parse(r)

        assert data["d1"]["page_count"] == 128
        assert data["d1"]["page_size"] == 4096
        assert data["d1"]["storage_bytes"] == 128 * 4096
        assert data["d1"]["storage_human"] == "512.00 KB"

        assert data["durable_objects"]["classroom_websockets"] == 4
        assert data["durable_objects"]["presence_websockets"] == 7
        assert data["durable_objects"]["total_websockets"] == 11

        assert data["registration_velocity"]["total_users"] == 42
        assert data["registration_velocity"]["last_24h"] == 3
        assert data["registration_velocity"]["last_7d"] == 11
        assert data["registration_velocity"]["last_30d"] == 25
        assert len(data["registration_velocity"]["daily"]) == 2

        assert data["errors"]["total_in_isolate"] == 1
        assert data["errors"]["last_1h"] == 1
        assert data["errors"]["last_24h"] == 1
        assert data["errors"]["recent"][0]["where"] == "test.boom"
        assert data["errors"]["recent"][0]["error_type"] == "RuntimeError"
        assert data["isolate"]["requests_handled"] >= 1

    async def test_do_internal_metrics_endpoint(self):
        from unittest.mock import MagicMock
        ctx = MagicMock()
        ctx.getWebSockets.return_value = ["ws1", "ws2", "ws3"]
        cdo = worker.ClassroomDO(ctx, make_env())
        resp_c = await cdo.on_fetch(MockRequest(method="GET", url="https://do.internal/__metrics"))
        assert resp_c.status == 200
        assert json.loads(resp_c.body)["active_websockets"] == 3

        pdo = worker.PresenceDO(ctx, make_env())
        resp_p = await pdo.on_fetch(MockRequest(method="GET", url="https://do.internal/__metrics"))
        assert resp_p.status == 200
        assert json.loads(resp_p.body)["active_websockets"] == 3


class TestApiAdminTableRows:
    async def test_invalid_or_missing_table_returns_400_or_404(self):
        env_bad = make_env()
        r_bad = await worker._dispatch(
            _admin_req(url="http://localhost/api/admin/tables/users%3BDROP"), env_bad
        )
        assert r_bad.status == 400

        r_priv = await worker._dispatch(
            _admin_req(url="http://localhost/api/admin/tables/_cf_KV"), env_bad
        )
        assert r_priv.status == 400

        env_missing = make_env(db=MockDB([make_stmt(all_results=[MockRow(name="users")])]))
        r_missing = await worker._dispatch(
            _admin_req(url="http://localhost/api/admin/tables/nonexistent"), env_missing
        )
        assert r_missing.status == 404

    async def test_paginates_and_redacts_password_hash_while_decrypting_users(self):
        tables_stmt = make_stmt(all_results=[MockRow(name="users"), MockRow(name="activities")])
        count_stmt = make_stmt(first=MockRow(cnt=15))
        user_row = MockRow(
            id="uid-alice",
            name=_enc("Alice Smith"),
            username=_enc("alice"),
            email=_enc("alice@example.com"),
            role=_enc("member"),
            password_hash="pbkdf2_sha256$secret$hash",
            email_verified=1,
        )
        rows_stmt = make_stmt(all_results=[user_row])
        env = make_env(db=MockDB([tables_stmt, count_stmt, rows_stmt]))

        r = await worker._dispatch(
            _admin_req(url="http://localhost/api/admin/tables/users?limit=5&page=2"), env
        )
        assert r.status == 200
        data = _parse(r)
        assert data["table"] == "users"
        assert data["pagination"] == {
            "total": 15,
            "limit": 5,
            "offset": 5,
            "page": 2,
            "total_pages": 3,
            "has_more": True,
        }
        assert len(data["rows"]) == 1
        row = data["rows"][0]
        assert row["username"] == "alice"
        assert row["email"] == "alice@example.com"
        assert row["password_hash"] == "[redacted]"
        rows_stmt.bind.assert_called_with(5, 5)


class TestApiAdminUserLookup:
    async def test_missing_query_returns_400(self):
        r = await worker._dispatch(
            _admin_req(url="http://localhost/api/admin/users/lookup"), make_env()
        )
        assert r.status == 400

    async def test_blind_index_lookup_finds_and_decrypts_user(self):
        user_row = MockRow(
            id="uid-alice",
            name=_enc("Alice Smith"),
            username=_enc("alice"),
            email=_enc("alice@example.com"),
            role=_enc("host"),
            email_verified=1,
            is_teacher=1,
            is_profile_public=1,
            avatar_url="/media/avatars/uid-alice/a.png",
            referral_earnings_cents=500,
            created_at="2026-12-01 00:00:00",
            updated_at="2026-12-10 00:00:00",
        )
        stmt = make_stmt(all_results=[user_row])
        env = make_env(db=MockDB([stmt]))

        r = await worker._dispatch(
            _admin_req(url="http://localhost/admin/api/users/lookup?q=Alice%40Example.com"), env
        )
        assert r.status == 200
        data = _parse(r)
        assert data["lookup_mode"] == "blind_index"
        assert data["matched_count"] == 1
        u = data["users"][0]
        assert u["id"] == "uid-alice"
        assert u["username"] == "alice"
        assert u["email"] == "alice@example.com"
        assert u["role"] == "host"
        assert "password_hash" not in u

        expected_hash = worker.blind_index("Alice@Example.com", "test-encryption-key")
        stmt.bind.assert_called_with(expected_hash, expected_hash, "Alice@Example.com")
