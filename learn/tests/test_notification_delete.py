"""
Tests for deleting notifications:
- DELETE /api/notifications/:id   (api_delete_notification)
- DELETE /api/notifications       (api_delete_all_notifications)

They check that login is required, that a user can only delete their own notifications
(every query is scoped to the user id), that the delete really runs, and the routes.
"""

import json

from tests.helpers import MockDB, MockRequest, MockRow, load_worker, make_env, make_stmt

worker = load_worker()

JWT = "test-jwt-secret"


def _parse(resp):
    return json.loads(resp.body)


def _headers(uid="user-1"):
    return {"Authorization": "Bearer " + worker.create_token(uid, "alice", "student", JWT)}


def _delete(path, headers=None):
    return MockRequest(method="DELETE", url="http://localhost" + path, headers=headers or {})


class RecordingDB(MockDB):
    def __init__(self, stmts=None):
        super().__init__(stmts)
        self.prepared = []

    def prepare(self, sql):
        stmt = super().prepare(sql)
        self.prepared.append((" ".join(sql.split()), stmt))
        return stmt

    def ran(self, prefix):
        return any(sql.startswith(prefix) for sql, _ in self.prepared)

    def args_of(self, prefix):
        for sql, stmt in self.prepared:
            if sql.startswith(prefix):
                return stmt.bind.call_args.args
        raise AssertionError("no statement starting with " + prefix)

    def executed(self, prefix):
        """True if the statement was prepared and its run() was awaited once."""
        for sql, stmt in self.prepared:
            if sql.startswith(prefix):
                stmt.bind.return_value.run.assert_awaited_once()
                return True
        raise AssertionError("no statement starting with " + prefix)


class TestDeleteOneNotification:
    async def test_login_is_required(self):
        db = RecordingDB()
        for headers in ({}, {"Authorization": "Bearer not-a-token"}):
            r = await worker.api_delete_notification(_delete("/api/notifications/n1", headers), make_env(db=db), "n1")
            assert r.status == 401
        assert db.prepared == []

    async def test_a_notification_that_is_not_yours_or_does_not_exist_is_a_404(self):
        db = RecordingDB([make_stmt(first=None)])
        r = await worker.api_delete_notification(_delete("/api/notifications/n1", _headers()), make_env(db=db), "n1")
        assert r.status == 404
        assert _parse(r)["error"] == "Notification not found"
        assert not db.ran("DELETE")

    async def test_the_lookup_is_scoped_to_the_logged_in_user(self):
        db = RecordingDB([make_stmt(first=None)])
        await worker.api_delete_notification(_delete("/api/notifications/n1", _headers("user-7")), make_env(db=db), "n1")
        assert db.args_of("SELECT id FROM notifications") == ("n1", "user-7")
        sql = next(s for s, _ in db.prepared if s.startswith("SELECT id FROM notifications"))
        assert "WHERE id = ? AND user_id = ?" in sql

    async def test_your_own_notification_is_deleted(self):
        db = RecordingDB([make_stmt(first=MockRow(id="n1")), make_stmt()])
        r = await worker.api_delete_notification(_delete("/api/notifications/n1", _headers("user-7")), make_env(db=db), "n1")
        assert r.status == 200
        assert _parse(r)["message"] == "Notification deleted"
        assert db.args_of("DELETE FROM notifications") == ("n1", "user-7")
        assert db.executed("DELETE FROM notifications")

    async def test_the_delete_itself_is_also_scoped_to_the_user(self):
        db = RecordingDB([make_stmt(first=MockRow(id="n1")), make_stmt()])
        await worker.api_delete_notification(_delete("/api/notifications/n1", _headers()), make_env(db=db), "n1")
        sql = next(s for s, _ in db.prepared if s.startswith("DELETE"))
        assert "WHERE id = ? AND user_id = ?" in sql


class TestDeleteAllNotifications:
    async def test_login_is_required(self):
        db = RecordingDB()
        r = await worker.api_delete_all_notifications(_delete("/api/notifications"), make_env(db=db))
        assert r.status == 401
        assert db.prepared == []

    async def test_only_the_logged_in_users_notifications_are_deleted(self):
        db = RecordingDB([make_stmt()])
        r = await worker.api_delete_all_notifications(_delete("/api/notifications", _headers("user-7")), make_env(db=db))
        assert r.status == 200
        assert _parse(r)["message"] == "All notifications deleted"
        assert db.args_of("DELETE FROM notifications WHERE user_id = ?") == ("user-7",)
        assert db.executed("DELETE FROM notifications WHERE user_id = ?")

    async def test_a_different_user_deletes_a_different_set(self):
        for uid in ("user-1", "user-2"):
            db = RecordingDB([make_stmt()])
            await worker.api_delete_all_notifications(_delete("/api/notifications", _headers(uid)), make_env(db=db))
            assert db.args_of("DELETE FROM notifications") == (uid,)


class TestRoutes:
    async def test_delete_on_the_collection_deletes_everything(self):
        db = RecordingDB([make_stmt()])
        r = await worker._dispatch(_delete("/api/notifications", _headers()), make_env(db=db))
        assert r.status == 200
        assert _parse(r)["message"] == "All notifications deleted"

    async def test_delete_on_an_id_deletes_one(self):
        db = RecordingDB([make_stmt(first=MockRow(id="n-1_a")), make_stmt()])
        r = await worker._dispatch(_delete("/api/notifications/n-1_a", _headers()), make_env(db=db))
        assert r.status == 200
        assert _parse(r)["message"] == "Notification deleted"
        assert db.args_of("DELETE FROM notifications")[0] == "n-1_a"

    async def test_unauthenticated_deletes_are_rejected_through_the_router(self):
        for path in ("/api/notifications", "/api/notifications/n1"):
            r = await worker._dispatch(_delete(path), make_env(db=RecordingDB()))
            assert r.status == 401, path

    async def test_other_methods_do_not_delete(self):
        db = RecordingDB([make_stmt(all_results=[]), make_stmt(first=MockRow(cnt=0))])
        req = MockRequest(method="GET", url="http://localhost/api/notifications", headers=_headers())
        r = await worker._dispatch(req, make_env(db=db))
        assert r.status == 200
        assert not db.ran("DELETE")
