"""
Tests for api_admin_table_counts() and admin-path access in _dispatch().
"""
from unittest.mock import AsyncMock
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


class TestApiAdminPaymentExceptions:
    def _resolve_req(self, exc_id="exc-1", payload=None, user="admin", password="adminpass"):
        return MockRequest(
            method="POST",
            url=f"http://localhost/api/admin/payment-exceptions/{exc_id}/resolve",
            headers={"Authorization": basic_auth_header(user, password)},
            body=json.dumps(payload if payload is not None else {"resolution": "refunded"}),
        )

    async def test_list_requires_auth(self):
        req = MockRequest(
            method="GET",
            url="http://localhost/api/admin/payment-exceptions",
        )
        r = await worker.api_admin_list_payment_exceptions(req, make_env())
        assert r.status == 401

    async def test_list_returns_pending_exceptions(self):
        rows = [
            MockRow(
                id="exc-1",
                stripe_session_id="cs_test_1",
                amount_total=4500,
                currency="INR",
                reason="paid_for_inactive_account",
                created_at="2026-12-18 10:00:00",
            )
        ]
        env = make_env(db=MockDB([make_stmt(all_results=rows)]))

        r = await worker.api_admin_list_payment_exceptions(
            _admin_req(url="http://localhost/api/admin/payment-exceptions"),
            env,
        )

        assert r.status == 200
        data = _parse(r)
        assert len(data["exceptions"]) == 1
        assert data["exceptions"][0]["id"] == "exc-1"
        assert data["exceptions"][0]["stripe_session_id"] == "cs_test_1"
        assert data["exceptions"][0]["amount_total"] == 4500
        assert data["exceptions"][0]["currency"] == "INR"
        assert data["exceptions"][0]["reason"] == "paid_for_inactive_account"

    async def test_resolve_requires_auth(self):
        req = MockRequest(
            method="POST",
            url="http://localhost/api/admin/payment-exceptions/exc-1/resolve",
            body=json.dumps({"resolution": "refunded"}),
        )

        r = await worker.api_admin_resolve_payment_exception(
            req, make_env(), "exc-1"
        )

        assert r.status == 401

    async def test_invalid_resolution_returns_400(self):
        env = make_env(db=MockDB([]))

        r = await worker.api_admin_resolve_payment_exception(
            self._resolve_req(payload={"resolution": "invalid"}),
            env,
            "exc-1",
        )

        assert r.status == 400
        assert "resolution" in _parse(r)["error"].lower()
        assert env.DB._idx == 0

    async def test_successfully_resolves_exception(self):
        stmt = make_stmt()
        stmt.bind.return_value.run = AsyncMock(
            return_value=MockRow(meta={"changes": 1})
        )
        env = make_env(db=MockDB([stmt]))

        r = await worker.api_admin_resolve_payment_exception(
            self._resolve_req(payload={"resolution": "refunded"}),
            env,
            "exc-1",
        )

        assert r.status == 200
        data = _parse(r)
        assert data["data"]["id"] == "exc-1"
        assert data["data"]["resolution"] == "refunded"
        stmt.bind.assert_called_once_with("refunded", "exc-1")
        stmt.bind.return_value.run.assert_awaited_once()

    async def test_already_resolved_or_missing_exception_returns_404(self):
        stmt = make_stmt()
        stmt.bind.return_value.run = AsyncMock(
            return_value=MockRow(meta={"changes": 0})
        )
        env = make_env(db=MockDB([stmt]))

        r = await worker.api_admin_resolve_payment_exception(
            self._resolve_req(),
            env,
            "exc-1",
        )

        assert r.status == 404
