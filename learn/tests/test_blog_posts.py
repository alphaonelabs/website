"""
Tests for blog posts (migration 0019).
Covers:
- POST /api/blog/posts (login, validation, slug, status, tags)
- GET /api/blog/posts (public list shows published posts only, ?mine=1 needs login)
- GET /api/blog/posts/:slug (drafts are only visible to their author)
- PATCH/DELETE /api/blog/posts/:id (author only, admins can delete)
- account deletion removes the user's posts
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
    make_init_db_stmts,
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


async def _row(**overrides):
    values = dict(
        id="p-1", slug="hello-world", title="Hello world", excerpt="Hi", status="published",
        tags="python,web", created_at="2026-11-01 10:00:00", updated_at=None,
        published_at="2026-11-01 10:00:00", author_id="user-1",
        author_name_enc=await worker.encrypt_aes("Alice", ENC_KEY), content="The body",
    )
    values.update(overrides)
    return MockRow(**values)


class RecordingDB(MockDB):
    """MockDB that remembers every statement it hands out."""

    def __init__(self, stmts=None):
        super().__init__(stmts)
        self.prepared = []

    def prepare(self, sql):
        clean = " ".join(sql.split())
        stmt = super().prepare(sql)
        self.prepared.append((clean, stmt))
        return stmt

    async def batch(self, stmts):
        return None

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


def _valid(**overrides):
    body = {"title": "Hello World!", "content": "The body", "tags": ["Python", "web"]}
    body.update(overrides)
    return body


async def _create(body, token="default", db=None):
    tok = _token() if token == "default" else token
    db = db or RecordingDB([make_stmt()])
    resp = await worker.api_create_blog_post(_send("POST", "/api/blog/posts", body, tok), _env(db))
    return resp, db


class TestCreatePost:
    async def test_requires_login(self):
        resp, _ = await _create(_valid(), token=None)
        assert resp.status == 401

    async def test_creates_a_draft_by_default(self):
        resp, db = await _create(_valid())
        assert resp.status == 200
        data = _parse(resp)["data"]
        assert data["status"] == "draft"
        assert data["slug"] == "hello-world"
        assert data["tags"] == ["python", "web"]
        args = db.bound_args("INSERT INTO blog_posts")
        assert args[1:3] == ("hello-world", "user-1")  # slug, author from the token
        assert args[6] == "draft"
        assert args[7] == "python,web"

    async def test_author_comes_from_the_token_not_the_body(self):
        _, db = await _create(_valid(author_id="someone-else", author="someone-else"))
        assert "someone-else" not in db.bound_args("INSERT INTO blog_posts")

    async def test_published_posts_get_a_published_date_in_sql(self):
        resp, db = await _create(_valid(status="published"))
        assert _parse(resp)["data"]["status"] == "published"
        assert "CASE WHEN ? = 'published' THEN datetime('now') END" in db.sql_of("INSERT INTO blog_posts")

    async def test_rejects_bad_fields(self):
        cases = [
            {"title": "   "},
            {"title": 5},
            {"title": "x" * 201},
            {"content": ""},
            {"content": "x" * 50001},
            {"excerpt": "x" * 501},
            {"status": "deleted"},
            {"status": []},
            {"status": {}},
            {"tags": "a," + "b" * 31},
            {"tags": [str(i) for i in range(11)]},
            {"tags": [1, 2]},
            {"tags": {"a": 1}},
        ]
        for override in cases:
            resp, _ = await _create(_valid(**override))
            assert resp.status == 400, override

    async def test_tags_can_be_a_comma_separated_string_and_are_cleaned(self):
        resp, db = await _create(_valid(tags=" Python , web,python,, "))
        assert _parse(resp)["data"]["tags"] == ["python", "web"]

    async def test_duplicate_title_gets_a_unique_address(self):
        first = make_stmt()
        first.bind.return_value.run.side_effect = Exception("UNIQUE constraint failed: blog_posts.slug")
        db = RecordingDB([make_stmt(), first, make_stmt()])
        resp, _ = await _create(_valid(), db=db)
        assert resp.status == 200
        slug = _parse(resp)["data"]["slug"]
        assert re.fullmatch(r"hello-world-[0-9a-f]{6}", slug)

    async def test_two_unique_failures_return_409(self):
        stmts = []
        for _ in range(2):
            s = make_stmt()
            s.bind.return_value.run.side_effect = Exception("UNIQUE constraint failed: blog_posts.slug")
            stmts.append(s)
        resp, _ = await _create(_valid(), db=RecordingDB([make_stmt()] + stmts))
        assert resp.status == 409

    async def test_other_database_errors_are_not_hidden(self):
        s = make_stmt()
        s.bind.return_value.run.side_effect = Exception("disk on fire")
        try:
            await _create(_valid(), db=RecordingDB([make_stmt(), s]))
        except Exception as exc:
            assert "disk on fire" in str(exc)
        else:
            raise AssertionError("the database error should propagate")


class TestListPosts:
    async def test_public_list_only_asks_for_published_posts(self):
        db = RecordingDB([make_stmt(all_results=[await _row(), await _row(id="p-2", slug="two")])])
        resp = await worker.api_list_blog_posts(_get("/api/blog/posts"), _env(db))
        assert resp.status == 200
        posts = _parse(resp)["posts"]
        assert [p["slug"] for p in posts] == ["hello-world", "two"]
        assert posts[0]["author"] == "Alice"
        assert posts[0]["tags"] == ["python", "web"]
        assert "WHERE p.status = 'published'" in db.prepared[0][0]

    async def test_list_never_returns_content_or_author_ids(self):
        db = RecordingDB([make_stmt(all_results=[await _row()])])
        resp = await worker.api_list_blog_posts(_get("/api/blog/posts"), _env(db))
        assert "The body" not in resp.body
        assert "author_id" not in resp.body and "user-1" not in resp.body

    async def test_limit_and_offset_are_bounded(self):
        for query, expected in (
            ("limit=9999&offset=999999", (50, 10000)),
            ("limit=0&offset=-5", (1, 0)),
            ("limit=abc&offset=xyz", (20, 0)),
            ("", (20, 0)),
        ):
            db = RecordingDB([make_stmt(all_results=[])])
            await worker.api_list_blog_posts(_get("/api/blog/posts?" + query), _env(db))
            assert db.bound_args("SELECT")[-2:] == expected, query

    async def test_mine_requires_login(self):
        resp = await worker.api_list_blog_posts(_get("/api/blog/posts?mine=1"), _env(RecordingDB()))
        assert resp.status == 401

    async def test_mine_lists_the_callers_posts_including_drafts(self):
        db = RecordingDB([make_stmt(all_results=[await _row(status="draft")])])
        resp = await worker.api_list_blog_posts(_get("/api/blog/posts?mine=1", _token("user-7")), _env(db))
        assert resp.status == 200
        sql = db.prepared[0][0]
        assert "WHERE p.author_id = ?" in sql and "status = 'published'" not in sql
        assert db.bound_args("SELECT")[0] == "user-7"

    async def test_the_callers_own_posts_are_marked(self):
        db = RecordingDB([make_stmt(all_results=[await _row()])])
        resp = await worker.api_list_blog_posts(_get("/api/blog/posts", _token("user-1")), _env(db))
        assert _parse(resp)["posts"][0]["is_author"] is True


class TestReadPost:
    async def test_published_post_is_public(self):
        db = RecordingDB([make_stmt(first=await _row())])
        resp = await worker.api_get_blog_post(_get("/api/blog/posts/hello-world"), _env(db), "hello-world")
        assert resp.status == 200
        data = _parse(resp)["data"]
        assert data["content"] == "The body"
        assert data["author"] == "Alice"
        assert db.bound_args("SELECT") == ("hello-world",)

    async def test_missing_post_is_404(self):
        resp = await worker.api_get_blog_post(_get("/api/blog/posts/nope"), _env(RecordingDB()), "nope")
        assert resp.status == 404

    async def test_draft_is_hidden_from_everyone_but_its_author(self):
        draft = await _row(status="draft")
        for token, expected in ((None, 404), (_token("someone-else"), 404), (_token("user-1"), 200)):
            db = RecordingDB([make_stmt(first=draft)])
            resp = await worker.api_get_blog_post(_get("/api/blog/posts/hello-world", token), _env(db), "hello-world")
            assert resp.status == expected

    async def test_hidden_and_missing_posts_look_the_same(self):
        db = RecordingDB([make_stmt(first=await _row(status="archived"))])
        hidden = await worker.api_get_blog_post(_get("/api/blog/posts/x"), _env(db), "x")
        missing = await worker.api_get_blog_post(_get("/api/blog/posts/x"), _env(RecordingDB()), "x")
        assert hidden.status == missing.status == 404
        assert hidden.body == missing.body


class TestUpdatePost:
    async def _patch(self, body, token="default", db=None):
        tok = _token() if token == "default" else token
        db = db or RecordingDB([make_stmt(first=MockRow(id="p-1")), make_stmt()])
        resp = await worker.api_update_blog_post(_send("PATCH", "/api/blog/posts/p-1", body, tok), _env(db), "p-1")
        return resp, db

    async def test_requires_login(self):
        resp, _ = await self._patch({"title": "New"}, token=None)
        assert resp.status == 401

    async def test_nothing_to_update_is_400(self):
        resp, _ = await self._patch({"unknown": 1})
        assert resp.status == 400

    async def test_updates_only_the_fields_that_were_sent(self):
        resp, db = await self._patch({"title": "New title", "tags": "a,b"})
        assert resp.status == 200
        sql = db.sql_of("UPDATE blog_posts")
        assert "title = ?" in sql and "tags = ?" in sql
        assert "content = ?" not in sql and "status = ?" not in sql
        assert db.bound_args("UPDATE blog_posts") == ("New title", "a,b", "p-1", "user-1")

    async def test_ownership_is_checked_in_both_statements(self):
        _, db = await self._patch({"title": "New"})
        assert db.bound_args("SELECT id FROM blog_posts") == ("p-1", "user-1")
        assert db.sql_of("UPDATE blog_posts").endswith("WHERE id = ? AND author_id = ?")

    async def test_someone_elses_or_missing_post_is_404_and_writes_nothing(self):
        db = RecordingDB([make_stmt(first=None)])
        resp, _ = await self._patch({"title": "New"}, db=db)
        assert resp.status == 404
        assert not any(sql.startswith("UPDATE") for sql, _ in db.prepared)

    async def test_publishing_keeps_the_first_published_date(self):
        _, db = await self._patch({"status": "published"})
        assert "published_at = COALESCE(published_at, datetime('now'))" in db.sql_of("UPDATE blog_posts")

    async def test_moving_back_to_draft_does_not_touch_the_published_date(self):
        _, db = await self._patch({"status": "draft"})
        assert "published_at" not in db.sql_of("UPDATE blog_posts")

    async def test_rejects_bad_fields(self):
        for body in ({"title": ""}, {"content": ""}, {"status": "gone"}, {"status": []}, {"status": {}}, {"tags": [1]}, {"excerpt": "x" * 501}):
            resp, _ = await self._patch(body)
            assert resp.status == 400, body

    async def test_author_cannot_be_changed(self):
        _, db = await self._patch({"title": "New", "author_id": "someone-else"})
        assert "author_id = ?" not in db.sql_of("UPDATE blog_posts").split("WHERE")[0]
        assert "someone-else" not in db.bound_args("UPDATE blog_posts")


class TestDeletePost:
    async def _delete(self, token, row):
        db = RecordingDB([make_stmt(first=row), make_stmt()])
        resp = await worker.api_delete_blog_post(_send("DELETE", "/api/blog/posts/p-1", None, token), _env(db), "p-1")
        return resp, db

    async def test_requires_login(self):
        resp, _ = await self._delete(None, MockRow(author_id="user-1"))
        assert resp.status == 401

    async def test_author_can_delete(self):
        resp, db = await self._delete(_token("user-1"), MockRow(author_id="user-1"))
        assert resp.status == 200
        assert db.bound_args("DELETE FROM blog_posts") == ("p-1",)

    async def test_admin_can_delete_any_post(self):
        resp, _ = await self._delete(_token("admin-1", "admin"), MockRow(author_id="user-1"))
        assert resp.status == 200

    async def test_other_users_and_missing_posts_get_the_same_404(self):
        other, db = await self._delete(_token("someone-else"), MockRow(author_id="user-1"))
        missing, _ = await self._delete(_token("user-1"), None)
        assert other.status == missing.status == 404
        assert other.body == missing.body
        assert not any(sql.startswith("DELETE") for sql, _ in db.prepared)


class TestRouting:
    async def test_routes_reach_the_handlers(self):
        env = _env(RecordingDB([make_stmt(all_results=[])]))
        assert (await worker._dispatch(_get("/api/blog/posts"), env)).status == 200
        assert (await worker._dispatch(_send("POST", "/api/blog/posts", _valid()), _env(RecordingDB()))).status == 401
        assert (await worker._dispatch(_send("PATCH", "/api/blog/posts/p-1", {"title": "x"}), _env(RecordingDB()))).status == 401
        assert (await worker._dispatch(_send("DELETE", "/api/blog/posts/p-1", None), _env(RecordingDB()))).status == 401
        assert (await worker._dispatch(_get("/api/blog/posts/some-slug"), _env(RecordingDB()))).status == 404


class BindRecordingDB(MockDB):
    """MockDB that remembers every (sql, bound values) pair the handler runs."""

    def __init__(self):
        super().__init__()
        self.calls = []

    def prepare(self, sql):
        stmt = super().prepare(sql)
        normalized = " ".join(sql.split())
        original_bind = stmt.bind

        def bind(*args):
            self.calls.append((normalized, args))
            return original_bind(*args)

        stmt.bind = bind
        return stmt


class TestAccountDeletion:
    async def test_account_deletion_removes_the_users_posts(self):
        db = BindRecordingDB()
        req = json_request("/api/profile", {"confirmation": "DELETE"}, headers=_auth(_token()), method="DELETE")
        resp = await worker.api_delete_account(req, make_env(db=db))
        assert resp.status == 200
        assert ("DELETE FROM blog_posts WHERE author_id=?", ("user-1",)) in db.calls


class FailingPostCleanupDB(BindRecordingDB):
    """BindRecordingDB whose deletion of blog posts fails."""

    def prepare(self, sql):
        stmt = super().prepare(sql)
        if "blog_posts" in sql:
            original_bind = stmt.bind

            def bind(*args):
                bound = original_bind(*args)
                bound.run = AsyncMock(side_effect=Exception("disk on fire"))
                return bound

            stmt.bind = bind
        return stmt


class TestAccountDeletionFailure:
    async def test_a_failed_post_cleanup_does_not_report_success_or_anonymise_the_user(self):
        db = FailingPostCleanupDB()
        req = json_request("/api/profile", {"confirmation": "DELETE"}, headers=_auth(_token()), method="DELETE")
        resp = await worker.api_delete_account(req, make_env(db=db))
        assert resp.status == 500
        assert not any(sql.startswith("UPDATE users SET") for sql, _ in db.calls)


class TestSchemaInSync:
    def test_table_defined_in_migration_schema_and_ddl(self):
        migration = (LEARN_DIR / "migrations" / "0019_blog_posts.sql").read_text(encoding="utf-8")
        schema = (LEARN_DIR / "schema.sql").read_text(encoding="utf-8")
        ddl = "\n".join(worker._DDL)
        for text in (migration, schema, ddl):
            assert re.search(r"CREATE TABLE IF NOT EXISTS blog_posts\b", text)
            assert "slug         TEXT NOT NULL UNIQUE" in text or "slug TEXT NOT NULL UNIQUE" in " ".join(text.split())
            assert "idx_blog_posts_published" in text
            assert "'draft', 'published', 'archived'" in text

    async def test_init_db_still_matches_the_statement_count(self):
        env = make_env(db=MockDB(await make_init_db_stmts(worker)))
        await worker.init_db(env)
