"""
Tests for blog comments (migration 0025).
Covers:
- POST /api/blog/posts/:id/comments (login, validation, approval, one-level replies)
- GET /api/blog/posts/:id/comments (public sees approved comments only)
- POST /api/blog/comments/:id/approve and DELETE /api/blog/comments/:id (who may do what)
- deleting a post or an account removes the related comments
- migration, schema.sql and _DDL stay in sync
"""

import json
import re
from pathlib import Path
from unittest.mock import AsyncMock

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

JWT_SECRET = "test-jwt-secret"
ENC_KEY = "test-encryption-key"
LEARN_DIR = Path(__file__).parent.parent


def _parse(resp):
    return json.loads(resp.body)


def _token(uid="user-1", role="student"):
    return worker.create_token(uid, "alice", role, JWT_SECRET)


def _auth(token):
    return {"Authorization": f"Bearer {token}"} if token else {}


def _get(path, token=None):
    return MockRequest(method="GET", url=f"http://localhost{path}", headers=_auth(token))


def _send(method, path, body, token=None):
    return json_request(path, body, headers=_auth(token), method=method)


def _env(db):
    env = make_env(db=db)
    env.ENCRYPTION_KEY = ENC_KEY
    return env


class RecordingDB(MockDB):
    """MockDB that remembers every statement it hands out."""

    def __init__(self, stmts=None):
        super().__init__(stmts)
        self.prepared = []
        self.batches = []

    def prepare(self, sql):
        clean = " ".join(sql.split())
        stmt = super().prepare(sql)
        self.prepared.append((clean, stmt))
        return stmt

    async def batch(self, stmts):
        self.batches.append(list(stmts))

    def has(self, prefix):
        return any(sql.startswith(prefix) for sql, _ in self.prepared)

    def sql_of(self, prefix):
        for sql, _ in self.prepared:
            if sql.startswith(prefix):
                return sql
        raise AssertionError("no statement starting with " + prefix)

    def bound_args(self, prefix):
        for sql, stmt in self.prepared:
            if sql.startswith(prefix):
                return stmt.bind.call_args.args
        raise AssertionError("no statement starting with " + prefix)


async def _comment_row(**overrides):
    values = dict(
        id="c-1", post_id="p-1", parent_id=None, content="Nice post", is_approved=0,
        author_id="user-1", created_at="2026-11-02 10:00:00",
        author_name_enc=await worker.encrypt_aes("Alice", ENC_KEY),
    )
    values.update(overrides)
    return MockRow(**values)


POST = MockRow(id="p-1", author_id="post-author", status="published")


async def _create(body, token="default", post=POST, parent=None, with_parent=False, row=None):
    tok = _token() if token == "default" else token
    row = row or await _comment_row()
    stmts = [make_stmt(first=post)]
    if with_parent:
        stmts.append(make_stmt(first=parent))
    stmts += [make_stmt(), make_stmt(first=row)]
    db = RecordingDB(stmts)
    resp = await worker.api_create_blog_comment(_send("POST", "/api/blog/posts/p-1/comments", body, tok), _env(db), "p-1")
    return resp, db


class TestCreateComment:
    async def test_requires_login(self):
        resp, db = await _create({"content": "hi"}, token=None)
        assert resp.status == 401
        assert not db.prepared

    async def test_rejects_bad_content(self):
        for body in ({}, {"content": ""}, {"content": "   "}, {"content": 5}, {"content": []}, {"content": "x" * 2001}):
            resp, db = await _create(body)
            assert resp.status == 400, body
            assert not db.prepared

    async def test_rejects_a_bad_parent_id(self):
        for parent_id in (5, "", "  ", [], {}):
            resp, db = await _create({"content": "hi", "parent_id": parent_id})
            assert resp.status == 400, parent_id
            assert not db.prepared

    async def test_only_published_posts_can_be_commented_on(self):
        resp, db = await _create({"content": "hi"}, post=None)
        assert resp.status == 404
        assert "status = 'published'" in db.sql_of("SELECT id, author_id FROM blog_posts")
        assert not db.has("INSERT")

    async def test_a_strangers_comment_waits_for_approval(self):
        resp, db = await _create({"content": "hi"})
        assert resp.status == 200
        data = _parse(resp)
        assert data["data"]["is_approved"] is False
        assert "approval" in data["message"]
        assert db.bound_args("INSERT INTO blog_comments")[4] == 0

    async def test_the_post_author_is_approved_straight_away(self):
        row = await _comment_row(is_approved=1, author_id="post-author")
        resp, db = await _create({"content": "hi"}, token=_token("post-author"), row=row)
        assert resp.status == 200
        assert db.bound_args("INSERT INTO blog_comments")[4] == 1
        assert _parse(resp)["data"]["is_approved"] is True

    async def test_an_admin_is_approved_straight_away(self):
        row = await _comment_row(is_approved=1, author_id="admin-1")
        resp, db = await _create({"content": "hi"}, token=_token("admin-1", "admin"), row=row)
        assert resp.status == 200
        assert db.bound_args("INSERT INTO blog_comments")[4] == 1

    async def test_author_and_approval_cannot_be_set_from_the_body(self):
        body = {"content": "hi", "author_id": "someone-else", "is_approved": 1}
        resp, db = await _create(body)
        assert resp.status == 200
        args = db.bound_args("INSERT INTO blog_comments")
        assert args[2] == "user-1"
        assert args[4] == 0

    async def test_a_top_level_comment_never_binds_none_to_d1(self):
        # D1 rejects a Python None (it arrives as undefined), so nothing bound may be None.
        resp, db = await _create({"content": "hi"})
        assert resp.status == 200
        args = db.bound_args("INSERT INTO blog_comments")
        assert None not in args
        assert "parent_id" not in db.sql_of("INSERT INTO blog_comments")

    async def test_the_response_never_contains_user_ids(self):
        resp, _ = await _create({"content": "hi"})
        data = _parse(resp)["data"]
        assert "author_id" not in data
        assert data["author"] == "Alice"
        assert data["is_author"] is True

    async def test_a_reply_is_stored_under_an_approved_top_level_comment(self):
        parent = MockRow(id="c-0")
        row = await _comment_row(parent_id="c-0")
        resp, db = await _create({"content": "hi", "parent_id": "c-0"}, parent=parent, with_parent=True, row=row)
        assert resp.status == 200
        lookup = db.sql_of("SELECT id FROM blog_comments")
        assert "parent_id IS NULL" in lookup
        assert "is_approved = 1" in lookup
        assert "post_id = ?" in lookup
        assert db.bound_args("INSERT INTO blog_comments")[3] == "c-0"

    async def test_a_reply_to_a_reply_or_unknown_comment_is_refused(self):
        resp, db = await _create({"content": "hi", "parent_id": "c-9"}, parent=None, with_parent=True)
        assert resp.status == 400
        assert not db.has("INSERT")

    async def test_other_database_errors_are_not_hidden(self):
        class Boom(RecordingDB):
            def prepare(self, sql):
                raise RuntimeError("disk on fire")

        req = _send("POST", "/api/blog/posts/p-1/comments", {"content": "hi"}, _token())
        try:
            await worker.api_create_blog_comment(req, _env(Boom()), "p-1")
        except RuntimeError:
            return
        raise AssertionError("the error was swallowed")


async def _list(path="/api/blog/posts/p-1/comments", token=None, post=POST, rows=None):
    db = RecordingDB([make_stmt(first=post), make_stmt(all_results=rows if rows is not None else [])])
    resp = await worker.api_list_blog_comments(_get(path, token), _env(db), "p-1")
    return resp, db


class TestListComments:
    async def test_the_public_only_sees_approved_comments(self):
        resp, db = await _list()
        assert resp.status == 200
        sql = db.sql_of("SELECT c.id")
        assert "c.is_approved = 1" in sql
        # a reply is only public once its parent is public too
        assert "pc.is_approved = 1" in sql
        assert db.bound_args("SELECT c.id") == ("p-1", "", 50, 0)

    async def test_a_logged_in_reader_also_sees_their_own_pending_comments(self):
        resp, db = await _list(token=_token("user-1"))
        assert resp.status == 200
        assert db.bound_args("SELECT c.id")[:2] == ("p-1", "user-1")

    async def test_the_post_author_sees_every_comment(self):
        resp, db = await _list(token=_token("post-author"))
        assert resp.status == 200
        assert "is_approved = 1" not in db.sql_of("SELECT c.id")

    async def test_an_admin_sees_every_comment(self):
        resp, db = await _list(token=_token("admin-1", "admin"))
        assert resp.status == 200
        assert "is_approved = 1" not in db.sql_of("SELECT c.id")

    async def test_missing_post_is_404(self):
        resp, db = await _list(post=None)
        assert resp.status == 404
        assert not db.has("SELECT c.id")

    async def test_a_draft_posts_comments_are_hidden_like_a_missing_post(self):
        draft = MockRow(author_id="post-author", status="draft")
        hidden, db = await _list(post=draft, token=_token("stranger"))
        missing, _ = await _list(post=None, token=_token("stranger"))
        assert hidden.status == missing.status == 404
        assert hidden.body == missing.body
        assert not db.has("SELECT c.id")
        owner, _ = await _list(post=draft, token=_token("post-author"))
        assert owner.status == 200

    async def test_limit_and_offset_are_bounded(self):
        _, db = await _list(path="/api/blog/posts/p-1/comments?limit=1000&offset=-5")
        assert db.bound_args("SELECT c.id")[-2:] == (100, 0)
        _, db = await _list(path="/api/blog/posts/p-1/comments?limit=abc&offset=zzz")
        assert db.bound_args("SELECT c.id")[-2:] == (50, 0)
        _, db = await _list(path="/api/blog/posts/p-1/comments?limit=0&offset=99999999")
        assert db.bound_args("SELECT c.id")[-2:] == (1, 10000)

    async def test_comments_come_back_without_user_ids(self):
        row = await _comment_row(is_approved=1)
        resp, _ = await _list(rows=[row], token=_token("user-1"))
        comment = _parse(resp)["comments"][0]
        assert "author_id" not in comment
        assert comment["author"] == "Alice"
        assert comment["is_author"] is True
        assert comment["parent_id"] is None


class TestApproveComment:
    async def _approve(self, token, row):
        db = RecordingDB([make_stmt(first=row), make_stmt()])
        resp = await worker.api_approve_blog_comment(
            _send("POST", "/api/blog/comments/c-1/approve", None, token), _env(db), "c-1"
        )
        return resp, db

    async def test_requires_login(self):
        resp, db = await self._approve(None, MockRow(post_author_id="post-author"))
        assert resp.status == 401
        assert not db.prepared

    async def test_the_post_author_can_approve(self):
        resp, db = await self._approve(_token("post-author"), MockRow(post_author_id="post-author"))
        assert resp.status == 200
        assert db.bound_args("UPDATE blog_comments SET is_approved = 1") == ("c-1",)

    async def test_an_admin_can_approve(self):
        resp, _ = await self._approve(_token("admin-1", "admin"), MockRow(post_author_id="post-author"))
        assert resp.status == 200

    async def test_the_comment_author_cannot_approve_their_own_comment(self):
        resp, db = await self._approve(_token("user-1"), MockRow(post_author_id="post-author"))
        assert resp.status == 404
        assert not db.has("UPDATE")

    async def test_other_users_and_missing_comments_get_the_same_404(self):
        other, db = await self._approve(_token("stranger"), MockRow(post_author_id="post-author"))
        missing, _ = await self._approve(_token("post-author"), None)
        assert other.status == missing.status == 404
        assert other.body == missing.body
        assert not db.has("UPDATE")


class TestDeleteComment:
    async def _delete(self, token, row):
        db = RecordingDB([make_stmt(first=row), make_stmt()])
        resp = await worker.api_delete_blog_comment(
            _send("DELETE", "/api/blog/comments/c-1", None, token), _env(db), "c-1"
        )
        return resp, db

    ROW = MockRow(comment_author_id="user-1", post_author_id="post-author")

    async def test_requires_login(self):
        resp, db = await self._delete(None, self.ROW)
        assert resp.status == 401
        assert not db.prepared

    async def test_the_comment_author_can_delete_and_replies_go_with_it(self):
        resp, db = await self._delete(_token("user-1"), self.ROW)
        assert resp.status == 200
        assert "parent_id = ?" in db.sql_of("DELETE FROM blog_comments")
        assert db.bound_args("DELETE FROM blog_comments") == ("c-1", "c-1")

    async def test_the_post_author_can_delete(self):
        resp, _ = await self._delete(_token("post-author"), self.ROW)
        assert resp.status == 200

    async def test_an_admin_can_delete(self):
        resp, _ = await self._delete(_token("admin-1", "admin"), self.ROW)
        assert resp.status == 200

    async def test_other_users_and_missing_comments_get_the_same_404(self):
        other, db = await self._delete(_token("stranger"), self.ROW)
        missing, _ = await self._delete(_token("user-1"), None)
        assert other.status == missing.status == 404
        assert other.body == missing.body
        assert not db.has("DELETE")


class TestRouting:
    async def test_routes_reach_the_handlers(self):
        assert (await worker._dispatch(_send("POST", "/api/blog/posts/p-1/comments", {"content": "x"}), _env(RecordingDB()))).status == 401
        assert (await worker._dispatch(_send("POST", "/api/blog/comments/c-1/approve", None), _env(RecordingDB()))).status == 401
        assert (await worker._dispatch(_send("DELETE", "/api/blog/comments/c-1", None), _env(RecordingDB()))).status == 401
        assert (await worker._dispatch(_get("/api/blog/posts/p-1/comments"), _env(RecordingDB()))).status == 404

    async def test_post_routes_still_work(self):
        assert (await worker._dispatch(_send("PATCH", "/api/blog/posts/p-1", {"title": "x"}), _env(RecordingDB()))).status == 401
        assert (await worker._dispatch(_get("/api/blog/posts/some-slug"), _env(RecordingDB()))).status == 404


class BindRecordingDB(MockDB):
    """MockDB that remembers every (sql, bound values) pair the handler runs."""

    def __init__(self, fail_on=None):
        super().__init__()
        self.calls = []
        self.fail_on = fail_on

    def prepare(self, sql):
        stmt = super().prepare(sql)
        normalized = " ".join(sql.split())
        original_bind = stmt.bind

        def bind(*args):
            self.calls.append((normalized, args))
            bound = original_bind(*args)
            if self.fail_on and self.fail_on in normalized:
                bound.run = AsyncMock(side_effect=Exception("disk on fire"))
            return bound

        stmt.bind = bind
        return stmt


async def _delete_account(db):
    req = json_request("/api/profile", {"confirmation": "DELETE"}, headers=_auth(_token()), method="DELETE")
    return await worker.api_delete_account(req, make_env(db=db))


class TestCleanup:
    async def test_deleting_a_post_deletes_its_comments_first(self):
        db = RecordingDB([make_stmt(first=MockRow(author_id="user-1")), make_stmt(), make_stmt()])
        resp = await worker.api_delete_blog_post(_send("DELETE", "/api/blog/posts/p-1", None, _token()), _env(db), "p-1")
        assert resp.status == 200
        assert db.bound_args("DELETE FROM blog_comments WHERE post_id") == ("p-1",)
        order = [sql for sql, _ in db.prepared if sql.startswith("DELETE")]
        assert order.index("DELETE FROM blog_comments WHERE post_id = ?") < order.index("DELETE FROM blog_posts WHERE id = ?")

    async def test_the_post_and_its_comments_are_deleted_in_one_batch(self):
        db = RecordingDB([make_stmt(first=MockRow(author_id="user-1")), make_stmt(), make_stmt()])
        resp = await worker.api_delete_blog_post(_send("DELETE", "/api/blog/posts/p-1", None, _token()), _env(db), "p-1")
        assert resp.status == 200
        assert len(db.batches) == 1 and len(db.batches[0]) == 2

    async def test_a_failed_batch_is_not_reported_as_success(self):
        class FailingBatchDB(RecordingDB):
            async def batch(self, stmts):
                raise RuntimeError("disk on fire")

        db = FailingBatchDB([make_stmt(first=MockRow(author_id="user-1")), make_stmt(), make_stmt()])
        req = _send("DELETE", "/api/blog/posts/p-1", None, _token())
        try:
            await worker.api_delete_blog_post(req, _env(db), "p-1")
        except RuntimeError:
            return
        raise AssertionError("the failed delete was reported as success")

    async def test_account_deletion_removes_the_users_comments_replies_and_comments_on_their_posts(self):
        db = BindRecordingDB()
        resp = await _delete_account(db)
        assert resp.status == 200
        sqls = [sql for sql, _ in db.calls]
        own = [c for c in db.calls if c[0].startswith("DELETE FROM blog_comments WHERE author_id=?")]
        assert own and own[0][1] == ("user-1", "user-1")
        assert "parent_id IN (SELECT id FROM blog_comments WHERE author_id=?)" in own[0][0]
        on_posts = [c for c in db.calls if c[0].startswith("DELETE FROM blog_comments WHERE post_id IN")]
        assert on_posts and on_posts[0][1] == ("user-1",)
        # comments go before the posts they hang under
        assert sqls.index(own[0][0]) < sqls.index("DELETE FROM blog_posts WHERE author_id=?")

    async def test_a_failed_comment_cleanup_does_not_report_success_or_anonymise_the_user(self):
        db = BindRecordingDB(fail_on="DELETE FROM blog_comments")
        resp = await _delete_account(db)
        assert resp.status == 500
        assert not any(sql.startswith("UPDATE users SET") for sql, _ in db.calls)


class TestSchemaInSync:
    def test_table_defined_in_migration_schema_and_ddl(self):
        migration = (LEARN_DIR / "migrations" / "0025_blog_comments.sql").read_text(encoding="utf-8")
        schema = (LEARN_DIR / "schema.sql").read_text(encoding="utf-8")
        ddl = "\n".join(worker._DDL)
        for text in (migration, schema, ddl):
            flat = " ".join(text.split())
            assert re.search(r"CREATE TABLE IF NOT EXISTS blog_comments\b", text)
            assert "is_approved INTEGER NOT NULL DEFAULT 0" in flat
            assert "parent_id) REFERENCES blog_comments(id) ON DELETE CASCADE" in flat or "FOREIGN KEY (parent_id) REFERENCES blog_comments(id) ON DELETE CASCADE" in flat
            assert "idx_blog_comments_post" in text
            assert "idx_blog_comments_parent" in text
