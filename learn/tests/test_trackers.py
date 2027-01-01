"""
Tests for progress trackers (migration 0021).
Covers:
- POST /api/trackers (auth, validation, ownership, defaults)
- GET /api/trackers (caller's own trackers only)
- GET /api/trackers/:id (owner only, 404 for anything else)
- migration, schema.sql and _DDL stay in sync
- account deletion erases trackers and does not hide a failed erase
"""

import json
import re
from pathlib import Path

import pytest
from tests.helpers import (
    MockDB,
    MockRequest,
    MockRow,
    json_request,
    load_worker,
    make_env,
    make_init_db_stmts,
    make_stmt,
)

worker = load_worker()

JWT_SECRET = "test-jwt-secret"
LEARN_DIR = Path(__file__).parent.parent


def _parse(resp):
    return json.loads(resp.body)


def _token(uid="user-1", username="alice", role="student"):
    return worker.create_token(uid, username, role, JWT_SECRET)


def _auth(token):
    return {"Authorization": f"Bearer {token}"} if token else {}


def _get(path, token=None):
    return MockRequest(method="GET", url=f"http://localhost{path}", headers=_auth(token))


def _row(**overrides):
    values = dict(
        id="t-1",
        title="Read books",
        description="",
        current_value=3,
        target_value=10,
        color="green-600",
        is_public=0,
        embed_code="embed-1",
        created_at="2026-11-01 10:00:00",
        updated_at=None,
    )
    values.update(overrides)
    return MockRow(**values)


def _create_req(body, token="default"):
    tok = _token() if token == "default" else token
    return json_request("/api/trackers", body, headers=_auth(tok))


class TestCreateTracker:
    async def test_requires_auth(self):
        r = await worker.api_create_tracker(_create_req({"title": "x", "target_value": 5}, token=None), make_env())
        assert r.status == 401

    async def test_creates_private_tracker_with_defaults(self):
        stmt = make_stmt()
        r = await worker.api_create_tracker(
            _create_req({"title": "Read books", "target_value": 10}), make_env(db=MockDB([stmt]))
        )
        assert r.status == 200
        data = _parse(r)["data"]
        assert data["title"] == "Read books"
        assert data["current_value"] == 0
        assert data["target_value"] == 10
        assert data["percentage"] == 0
        assert data["color"] == "blue-600"
        assert data["is_public"] is False
        assert data["embed_code"] and data["embed_code"] != data["id"]

    async def test_owner_comes_from_token_not_body(self):
        stmt = make_stmt()
        body = {"title": "Mine", "target_value": 5, "user_id": "someone-else"}
        r = await worker.api_create_tracker(_create_req(body), make_env(db=MockDB([stmt])))
        assert r.status == 200
        bound = stmt.bind.call_args.args
        assert bound[1] == "user-1"
        assert "someone-else" not in bound

    async def test_public_flag_color_and_percentage_cap(self):
        body = {"title": "Done", "target_value": 10, "current_value": 15, "color": "red-600", "is_public": True}
        r = await worker.api_create_tracker(_create_req(body), make_env(db=MockDB([make_stmt()])))
        assert r.status == 200
        data = _parse(r)["data"]
        assert data["percentage"] == 100
        assert data["is_public"] is True
        assert data["color"] == "red-600"

    async def test_long_title_is_truncated(self):
        r = await worker.api_create_tracker(
            _create_req({"title": "a" * 150, "target_value": 5}), make_env(db=MockDB([make_stmt()]))
        )
        assert r.status == 200
        assert len(_parse(r)["data"]["title"]) == 100

    @pytest.mark.parametrize(
        "body",
        [
            {"title": "   ", "target_value": 5},
            {"target_value": 5},
            {"title": "x"},
            {"title": "x", "target_value": 0},
            {"title": "x", "target_value": -3},
            {"title": "x", "target_value": "abc"},
            {"title": "x", "target_value": True},
            {"title": "x", "target_value": 5.5},
            {"title": "x", "target_value": 10**12},
            {"title": "x", "target_value": 10, "current_value": -1},
            {"title": "x", "target_value": 10, "color": "hotpink"},
            {"title": "x", "target_value": 10, "is_public": "yes"},
        ],
    )
    async def test_invalid_input_returns_400_and_writes_nothing(self, body):
        stmt = make_stmt()
        r = await worker.api_create_tracker(_create_req(body), make_env(db=MockDB([stmt])))
        assert r.status == 400
        assert stmt.bind.call_count == 0

    async def test_creates_table_and_retries_when_missing(self):
        first = make_stmt()
        first.bind.return_value.run.side_effect = Exception("no such table: progress_trackers")
        retried = make_stmt()
        stmts = [first] + await make_init_db_stmts(worker) + [retried]
        r = await worker.api_create_tracker(_create_req({"title": "x", "target_value": 5}), make_env(db=MockDB(stmts)))
        assert r.status == 200
        # the retried INSERT was bound with this tracker's values and really ran
        args = retried.bind.call_args.args
        assert args[1] == "user-1"
        assert args[2] == "x"
        assert args[5] == 5
        assert args[7] == 0
        assert _parse(r)["data"]["id"] == args[0]
        retried.bind.return_value.run.assert_awaited_once()


class TestListTrackers:
    async def test_requires_auth(self):
        r = await worker.api_list_trackers(_get("/api/trackers"), make_env())
        assert r.status == 401

    async def test_returns_only_the_callers_trackers(self):
        stmt = make_stmt(
            all_results=[
                _row(),
                _row(id="t-2", current_value=10, target_value=10, is_public=1, embed_code="embed-2"),
            ]
        )
        r = await worker.api_list_trackers(_get("/api/trackers", _token()), make_env(db=MockDB([stmt])))
        assert r.status == 200
        trackers = _parse(r)["trackers"]
        assert [t["id"] for t in trackers] == ["t-1", "t-2"]
        assert trackers[0]["percentage"] == 30
        assert trackers[1]["percentage"] == 100
        assert trackers[1]["is_public"] is True
        assert stmt.bind.call_args.args == ("user-1",)

    async def test_empty_list(self):
        stmt = make_stmt(all_results=[])
        r = await worker.api_list_trackers(_get("/api/trackers", _token()), make_env(db=MockDB([stmt])))
        assert r.status == 200
        assert _parse(r)["trackers"] == []


class TestGetTracker:
    async def test_requires_auth(self):
        r = await worker.api_get_tracker(_get("/api/trackers/t-1"), make_env(), "t-1")
        assert r.status == 401

    async def test_returns_own_tracker(self):
        stmt = make_stmt(first=_row())
        r = await worker.api_get_tracker(_get("/api/trackers/t-1", _token()), make_env(db=MockDB([stmt])), "t-1")
        assert r.status == 200
        assert _parse(r)["data"]["id"] == "t-1"
        # the lookup is scoped to the caller, so other people's trackers never match
        assert stmt.bind.call_args.args == ("t-1", "user-1")

    async def test_missing_or_foreign_tracker_is_404(self):
        stmt = make_stmt(first=None)
        r = await worker.api_get_tracker(_get("/api/trackers/t-9", _token()), make_env(db=MockDB([stmt])), "t-9")
        assert r.status == 404
        assert "Tracker not found" in _parse(r).get("error", "")


def _balanced(text, start):
    """Return the text from the first "(" at or after start up to its matching ")"."""
    depth = 0
    for i in range(text.index("(", start), len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return text[text.index("(", start) : i + 1]
    raise AssertionError("unbalanced parentheses")


def _squash(sql):
    sql = re.sub(r"\s+", " ", sql).strip().lower()
    return re.sub(r"\s*([(),])\s*", r"\1", sql)


def _tracker_table(text):
    return _squash(_balanced(text, text.index("CREATE TABLE IF NOT EXISTS progress_trackers")))


def _tracker_index(text):
    match = re.search(r"CREATE INDEX IF NOT EXISTS idx_progress_trackers_user ON progress_trackers\s*\(user_id\)", text)
    assert match, "owner index is missing"
    return _squash(match.group(0))


class TestSchemaInSync:
    def _copies(self):
        migration = (LEARN_DIR / "migrations" / "0021_progress_trackers.sql").read_text(encoding="utf-8")
        schema = (LEARN_DIR / "schema.sql").read_text(encoding="utf-8")
        ddl = "\n".join(worker._DDL)
        return migration, schema, ddl

    def test_table_has_the_required_columns_and_constraints(self):
        for text in self._copies():
            table = _tracker_table(text)
            for part in (
                "id text primary key",
                "user_id text not null",
                "title text not null",
                "description text",
                "current_value integer not null default 0 check(current_value >= 0)",
                "target_value integer not null check(target_value >= 1)",
                "color text not null default 'blue-600'",
                "is_public integer not null default 0",
                "embed_code text not null unique",
                "created_at text not null default(datetime('now'))",
                "updated_at text",
                "foreign key(user_id)references users(id)on delete cascade",
            ):
                assert part in table, part

    def test_migration_schema_and_ddl_define_the_same_table_and_index(self):
        migration, schema, ddl = self._copies()
        assert _tracker_table(migration) == _tracker_table(schema) == _tracker_table(ddl)
        assert _tracker_index(migration) == _tracker_index(schema) == _tracker_index(ddl)


class SqlRecordingDB(MockDB):
    """MockDB that also remembers the SQL it was asked to prepare."""

    def __init__(self, stmts=None):
        super().__init__(stmts)
        self.sql = []

    def prepare(self, sql):
        self.sql.append(" ".join(sql.split()))
        return super().prepare(sql)


class TestOwnerFilterInSql:
    async def test_list_query_filters_by_owner(self):
        db = SqlRecordingDB([make_stmt(all_results=[])])
        await worker.api_list_trackers(_get("/api/trackers", _token()), make_env(db=db))
        assert "WHERE user_id = ?" in db.sql[0]

    async def test_detail_query_requires_id_and_owner(self):
        db = SqlRecordingDB([make_stmt(first=None)])
        await worker.api_get_tracker(_get("/api/trackers/t-1", _token()), make_env(db=db), "t-1")
        assert "WHERE id = ? AND user_id = ?" in db.sql[0]

    async def test_create_query_stores_the_token_owner(self):
        db = SqlRecordingDB([make_stmt()])
        await worker.api_create_tracker(_create_req({"title": "x", "target_value": 5}), make_env(db=db))
        assert "INSERT INTO progress_trackers" in db.sql[0]
        assert "user_id" in db.sql[0]


class AccountDB:
    """Records the SQL it prepares and every batch it is asked to run.

    batch_errors holds the errors the first batches should raise, one per call.
    """

    def __init__(self, batch_errors=()):
        self.sql_of = {}
        self.prepared = []  # every SQL string prepared, in order
        self._keep = []  # keeps statements alive so their ids are never reused
        self.binds = {}
        self.batches = []
        self.batch_errors = list(batch_errors)

    def prepare(self, sql):
        stmt = make_stmt()
        text = " ".join(sql.split())
        bound = stmt.bind.return_value
        self.prepared.append(text)
        self._keep.append(stmt)
        self.sql_of[id(stmt)] = self.sql_of[id(bound)] = text

        def bind(*args):
            self.binds.setdefault(text, args)
            return bound

        stmt.bind.side_effect = bind
        return stmt

    async def batch(self, stmts):
        self.batches.append([self.sql_of[id(s)] for s in stmts])
        if self.batch_errors:
            raise self.batch_errors.pop(0)


def _delete_req():
    return json_request("/api/profile", {"confirmation": "DELETE"}, headers=_auth(_token()), method="DELETE")


ERASE = "DELETE FROM progress_trackers WHERE user_id=?"


class TestAccountDeletion:
    async def test_trackers_are_erased_and_the_account_anonymised_in_one_batch(self):
        db = AccountDB()
        r = await worker.api_delete_account(_delete_req(), make_env(db=db))
        assert r.status == 200
        assert len(db.batches) == 1
        assert db.batches[0][0] == ERASE
        assert db.batches[0][1].startswith("UPDATE users SET")
        assert db.binds[ERASE] == ("user-1",)

    async def test_a_failed_batch_returns_500_and_is_not_retried(self):
        db = AccountDB(batch_errors=[Exception("database is locked")])
        r = await worker.api_delete_account(_delete_req(), make_env(db=db))
        assert r.status == 500
        assert _parse(r)["error"] == "Could not delete account"
        assert "locked" not in r.body
        assert len(db.batches) == 1

    async def test_a_missing_tracker_table_is_created_and_the_batch_retried_once(self):
        db = AccountDB(batch_errors=[Exception("no such table: progress_trackers")])
        r = await worker.api_delete_account(_delete_req(), make_env(db=db))
        assert r.status == 200
        assert len(db.batches) == 2
        assert db.batches[1] == db.batches[0]
        assert any(q.startswith("CREATE TABLE IF NOT EXISTS progress_trackers") for q in db.prepared)

    async def test_a_second_failure_after_the_retry_returns_500(self):
        missing = Exception("no such table: progress_trackers")
        db = AccountDB(batch_errors=[missing, Exception("no such table: progress_trackers")])
        r = await worker.api_delete_account(_delete_req(), make_env(db=db))
        assert r.status == 500
        assert len(db.batches) == 2

    async def test_nothing_is_erased_if_the_anonymisation_cannot_be_prepared(self, monkeypatch):
        async def broken(*args, **kwargs):
            raise RuntimeError("encryption failed")

        monkeypatch.setattr(worker, "encrypt_aes", broken)
        db = AccountDB()
        r = await worker.api_delete_account(_delete_req(), make_env(db=db))
        assert r.status == 500
        assert db.batches == []
        assert ERASE not in db.prepared


def _tracker_req(body, token="default"):
    tok = _token() if token == "default" else token
    return json_request("/api/trackers/t-1", body, headers=_auth(tok))


class TestUpdateTracker:
    async def test_requires_auth(self):
        r = await worker.api_update_tracker(_tracker_req({"title": "x"}, token=None), make_env(), "t-1")
        assert r.status == 401

    async def test_updates_only_the_given_fields(self):
        update = make_stmt()
        db = SqlRecordingDB([make_stmt(first=_row()), update, make_stmt(first=_row(current_value=7))])
        r = await worker.api_update_tracker(_tracker_req({"current_value": 7}), make_env(db=db), "t-1")
        assert r.status == 200
        data = _parse(r)["data"]
        assert data["current_value"] == 7
        assert data["percentage"] == 70
        assert update.bind.call_args.args == (7, "t-1", "user-1")
        update.bind.return_value.run.assert_awaited_once()
        assert "SET current_value = ?, updated_at = datetime('now')" in db.sql[1]
        assert "WHERE id = ? AND user_id = ?" in db.sql[1]

    async def test_owner_comes_from_token_not_body(self):
        update = make_stmt()
        db = SqlRecordingDB([make_stmt(first=_row()), update, make_stmt(first=_row(title="New"))])
        body = {"title": "New", "user_id": "someone-else"}
        r = await worker.api_update_tracker(_tracker_req(body), make_env(db=db), "t-1")
        assert r.status == 200
        bound = update.bind.call_args.args
        assert bound == ("New", "t-1", "user-1")
        assert "someone-else" not in bound

    async def test_unknown_keys_never_reach_the_sql(self):
        db = SqlRecordingDB([make_stmt(first=_row()), make_stmt(), make_stmt(first=_row())])
        body = {"title": "x", "evil = 1; --": 5}
        r = await worker.api_update_tracker(_tracker_req(body), make_env(db=db), "t-1")
        assert r.status == 200
        assert "evil" not in db.sql[1]

    async def test_missing_or_foreign_tracker_is_404_and_writes_nothing(self):
        update = make_stmt()
        db = SqlRecordingDB([make_stmt(first=None), update])
        r = await worker.api_update_tracker(_tracker_req({"title": "x"}), make_env(db=db), "t-9")
        assert r.status == 404
        assert update.bind.call_count == 0

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"title": "   "},
            {"target_value": 0},
            {"target_value": "abc"},
            {"target_value": 10**12},
            {"current_value": -1},
            {"current_value": True},
            {"color": "hotpink"},
            {"is_public": "yes"},
        ],
    )
    async def test_invalid_input_returns_400_and_touches_nothing(self, body):
        stmt = make_stmt()
        r = await worker.api_update_tracker(_tracker_req(body), make_env(db=MockDB([stmt])), "t-1")
        assert r.status == 400
        assert stmt.bind.call_count == 0


class TestDeleteTracker:
    async def test_requires_auth(self):
        r = await worker.api_delete_tracker(_get("/api/trackers/t-1"), make_env(), "t-1")
        assert r.status == 401

    async def test_deletes_own_tracker(self):
        delete = make_stmt()
        db = SqlRecordingDB([make_stmt(first=_row()), delete])
        r = await worker.api_delete_tracker(_get("/api/trackers/t-1", _token()), make_env(db=db), "t-1")
        assert r.status == 200
        assert delete.bind.call_args.args == ("t-1", "user-1")
        delete.bind.return_value.run.assert_awaited_once()
        assert "DELETE FROM progress_trackers WHERE id = ? AND user_id = ?" in db.sql[1]

    async def test_missing_or_foreign_tracker_is_404_and_deletes_nothing(self):
        delete = make_stmt()
        db = SqlRecordingDB([make_stmt(first=None), delete])
        r = await worker.api_delete_tracker(_get("/api/trackers/t-9", _token()), make_env(db=db), "t-9")
        assert r.status == 404
        assert delete.bind.call_count == 0
