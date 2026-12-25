import base64
import json

import pytest

from tests.helpers import MockRequest, MockRow, basic_auth_header, load_worker, make_env

worker = load_worker()
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 16).decode()


def _fake_cipher(text):
    # The test crypto stub is an identity cipher, so this is a valid v1 payload.
    return "v1:" + base64.b64encode(b"\x00" * 12 + text.encode()).decode()


class FakeDB:
    """Small stateful stand-in for the statements the story handlers use."""

    def __init__(self):
        self.rows = []
        self.fail = False
        self.sql = []

    def prepare(self, sql):
        return _Stmt(self, sql)


class _Stmt:
    def __init__(self, db, sql):
        self.db, self.sql, self.args = db, sql, ()

    def bind(self, *args):
        self.args = args
        return self

    def _check(self):
        self.db.sql.append(self.sql)
        if self.db.fail:
            raise RuntimeError("D1 exploded: secret detail")

    async def first(self):
        self._check()
        return MockRow(role="v1:member")

    async def all(self):
        self._check()
        result = MockRow(results=[])
        if "FROM users" in self.sql:
            result.results = [MockRow(id=uid, name=_fake_cipher("Ada"), role="x", avatar_url="") for uid in self.args]
        elif "legacy_records" in self.sql:
            rows = self.db.rows
            if "user_id=?" in self.sql:
                rows = [r for r in rows if r.user_id == self.args[-3]]
            if "legacy_pk=?" in self.sql:
                rows = [r for r in rows if r.legacy_pk == self.args[-3]]
            limit, offset = self.args[-2:]
            result.results = rows[offset:offset + limit]
        return result

    async def run(self):
        self._check()
        a = self.args
        if self.sql.startswith("INSERT"):
            self.db.rows.append(MockRow(id=a[0], legacy_model=a[1], legacy_pk=a[2], user_id=a[3],
                                        payload=a[4], created_at="2026-01-01", updated_at="2026-01-01"))
        elif self.sql.startswith("UPDATE"):
            for row in self.db.rows:
                if row.id == a[1]:
                    row.payload = a[0]
        elif self.sql.startswith("DELETE"):
            if "payload=?" in self.sql and not any(r.id == a[0] and r.payload == a[1] for r in self.db.rows):
                return MockRow(meta=MockRow(changes=0))
            self.db.rows = [r for r in self.db.rows if r.id != a[0]]

class FakeBucket:
    def __init__(self):
        self.objects = {}

    async def put(self, key, data, options=None):
        self.objects[key] = data

    async def get(self, key):
        return self.objects.get(key)

    async def delete(self, key):
        self.objects.pop(key, None)


@pytest.fixture
def env():
    env = make_env(db=FakeDB())
    env.MY_BUCKET = FakeBucket()
    env.SENTRY_DSN = ""
    return env


def auth(env, uid="alice", role="member"):
    return {"Authorization": "Bearer " + worker.create_token(uid, uid, role, env.JWT_SECRET)}


def story(**extra):
    return {"title": "I shipped it", "description": "Details", "category": "Project", **extra}


async def call(env, method, path, body=None, headers=None):
    if body is not None and not isinstance(body, str):
        body = json.dumps(body)
    return await worker._dispatch(
        MockRequest(method, "http://localhost" + path, headers or {}, body), env)


async def create(env, uid="alice", **extra):
    res = await call(env, "POST", "/api/success-stories", story(**extra), auth(env, uid))
    assert res.status == 201, res.body
    return res.json()["data"]["id"]


def seed_legacy(env, pk="7", user_id="alice", **fields):
    record = {"model": "web.SuccessStory", "pk": pk,
              "fields": {"title": "Old win", "content": "From before", **fields}}
    payload = _fake_cipher(json.dumps(record))
    env.DB.rows.append(MockRow(id="old-" + pk, legacy_model="web.SuccessStory", legacy_pk=pk,
                               user_id=user_id, payload=payload, created_at="2020-01-01",
                               updated_at="2020-01-01"))


async def approve(env, sid, status="published"):
    admin = auth(env, "mod", "admin")
    queue = (await call(env, "GET", "/api/admin/success-stories", headers=admin)).json()
    version = next(s["updated_at"] for s in queue["data"]["stories"] if s["id"] == sid)
    return await call(env, "PATCH", f"/api/admin/success-stories/{sid}",
                      {"status": status, "updated_at": version}, admin)

async def version(env, uid="alice"):
    res = await call(env, "GET", "/api/success-stories/mine", headers=auth(env, uid))
    return res.json()["data"]["stories"][0]["updated_at"]


async def public_titles(env):
    res = await call(env, "GET", "/api/features?group=community&models=web.SuccessStory")
    return [r["title"] for r in res.json()["records"]]


async def page(env):
    return await worker._render_data_tag("records_list", {"models": "web.SuccessStory"}, env, None, {})


class TestCreation:
    async def test_anonymous_rejected(self, env):
        assert (await call(env, "POST", "/api/success-stories", story())).status == 401
        assert env.DB.rows == []

    async def test_author_status_and_encrypted_storage(self, env):
        await create(env, author="mallory", user_id="mallory", moderation_status="published")
        row = env.DB.rows[0]
        assert row.user_id == "alice"
        assert row.payload.startswith("v1:")
        fields = json.loads(await worker.decrypt_aes(row.payload, env.ENCRYPTION_KEY))["fields"]
        assert fields["author"] == "alice"
        assert fields["moderation_status"] == "pending"

    @pytest.mark.parametrize("body", [
        story(title=""), story(description="  "), story(title=None), story(title="x" * 121),
        story(description="x" * 5001), story(category="Nope"), story(url="javascript:alert(1)"),
        story(url="data:text/html,x"), story(url="//evil.example"), story(image_url="http://a.example/x.png"),
        story(image_data=base64.b64encode(b"<svg/>").decode(), image_type="image/png"),
        "not json", "[1]",
    ])
    async def test_invalid_input_rejected(self, env, body):
        res = await call(env, "POST", "/api/success-stories", body, auth(env))
        assert res.status == 400
        assert env.DB.rows == []

    async def test_pending_cap(self, env):
        for _ in range(5):
            await create(env)
        res = await call(env, "POST", "/api/success-stories", story(), auth(env))
        assert res.status == 429


class TestVisibility:
    async def test_pending_hidden_until_approved(self, env):
        sid = await create(env)
        assert await public_titles(env) == []
        assert "I shipped it" not in await page(env)
        assert (await approve(env, sid)).status == 200
        assert await public_titles(env) == ["I shipped it"]
        html = await page(env)
        assert f'data-story-id="{sid}"' in html
        assert ">Ada<" in html

    async def test_rejected_stays_hidden(self, env):
        sid = await create(env)
        await approve(env, sid, "rejected")
        assert await public_titles(env) == []

    async def test_legacy_story_stays_visible(self, env):
        seed_legacy(env, status="draft")
        assert await public_titles(env) == ["Old win"]
        assert "Old win" in await page(env)

    async def test_mine_only_returns_own_stories(self, env):
        await create(env)
        mine = await call(env, "GET", "/api/success-stories/mine", headers=auth(env))
        other = await call(env, "GET", "/api/success-stories/mine", headers=auth(env, "bob"))
        assert [s["status"] for s in mine.json()["data"]["stories"]] == ["pending"]
        assert other.json()["data"]["stories"] == []
        assert (await call(env, "GET", "/api/success-stories/mine")).status == 401

    async def test_html_and_template_injection_are_inert(self, env):
        sid = await create(env, title="<script>alert(1)</script>",
                           description='{% records_list models="web.SuccessStory" %} {{ path }}')
        await approve(env, sid)
        html = await page(env)
        assert "<script>" not in html
        assert "{" not in html


class TestAuthorization:
    async def test_owner_edit_returns_story_to_review(self, env):
        sid = await create(env)
        await approve(env, sid)
        res = await call(env, "PATCH", f"/api/success-stories/{sid}",
                         {"title": "New", "updated_at": await version(env)}, auth(env))
        assert res.json()["data"]["status"] == "pending"
        assert await public_titles(env) == []

    @pytest.mark.parametrize("method", ["PATCH", "DELETE"])
    async def test_other_user_cannot_change(self, env, method):
        seed_legacy(env)
        res = await call(env, method, "/api/success-stories/7", {"title": "x"}, auth(env, "bob"))
        assert res.status == 403
        assert len(env.DB.rows) == 1

    async def test_other_user_cannot_probe_pending(self, env):
        sid = await create(env)
        res = await call(env, "DELETE", f"/api/success-stories/{sid}", headers=auth(env, "bob"))
        assert res.status == 404

    async def test_owner_delete(self, env):
        sid = await create(env)
        assert (await call(env, "DELETE", f"/api/success-stories/{sid}", headers=auth(env))).status == 200
        assert env.DB.rows == []

    async def test_moderation_requires_moderator(self, env):
        sid = await create(env)
        path = f"/api/admin/success-stories/{sid}"
        body = {"status": "published"}
        assert (await call(env, "PATCH", path, body)).status == 401
        assert (await call(env, "PATCH", path, body, auth(env))).status == 403
        assert (await call(env, "GET", "/api/admin/success-stories", headers=auth(env))).status == 403

    async def test_basic_auth_admin_can_list(self, env):
        headers = {"Authorization": basic_auth_header("admin", "adminpass")}
        assert (await call(env, "GET", "/api/admin/success-stories", headers=headers)).status == 200

    async def test_stale_approval_rejected(self, env):
        sid = await create(env)
        res = await call(env, "PATCH", f"/api/admin/success-stories/{sid}",
                         {"status": "published", "updated_at": "old"}, auth(env, "mod", "admin"))
        assert res.status == 409


class TestImagesAndErrors:
    async def test_pending_image_is_private(self, env):
        sid = await create(env, image_data=PNG, image_type="image/png")
        path = f"/api/success-stories/{sid}/image"
        assert next(iter(env.MY_BUCKET.objects)).startswith("success-stories/")
        assert (await call(env, "GET", path)).status == 404
        assert (await call(env, "GET", path, headers=auth(env, "bob"))).status == 404
        assert (await call(env, "GET", path, headers=auth(env))).status == 200
        await approve(env, sid)
        assert (await call(env, "GET", path)).status == 200

    async def test_delete_removes_image(self, env):
        sid = await create(env, image_data=PNG, image_type="image/png")
        await call(env, "DELETE", f"/api/success-stories/{sid}", headers=auth(env))
        assert env.MY_BUCKET.objects == {}

    @pytest.mark.parametrize("sid", ["../x", "a%20b", "x" * 65])
    async def test_invalid_identifier(self, env, sid):
        res = await call(env, "DELETE", f"/api/success-stories/{sid}", headers=auth(env))
        assert res.status == 404

    async def test_database_error_is_not_leaked(self, env):
        env.DB.fail = True
        res = await call(env, "POST", "/api/success-stories", story(), auth(env))
        assert res.status == 500
        assert "secret detail" not in res.body

class TestReviewFixes:
    async def test_small_limit_still_finds_older_published_story(self, env):
        seed_legacy(env, user_id="bob")
        for _ in range(5):
            await create(env)
        for _ in range(5):
            await create(env, "carol")
        env.DB.rows.sort(key=lambda r: r.legacy_pk == "7")  # published story is oldest
        res = await call(env, "GET", "/api/features?group=community&models=web.SuccessStory&limit=1")
        assert [r["title"] for r in res.json()["records"]] == ["Old win"]

    async def test_test_records_do_not_use_up_the_cap(self, env):
        seed_legacy(env, pk="1", title="Test story")
        seed_legacy(env, pk="2")
        stories = await worker._load_success_stories(env, listed=worker._is_listed_story, limit=1)
        assert [row.legacy_pk for row, _, _ in stories] == ["2"]

    async def test_concurrent_create_cannot_exceed_pending_limit(self, env, monkeypatch):
        for _ in range(4):
            await create(env)
        real = worker._count_pending_stories
        calls = []

        async def racing(env_, uid):
            count = await real(env_, uid)
            calls.append(uid)
            if len(calls) == 1:  # another request saves after our first check
                await create(env_)
            return count

        monkeypatch.setattr(worker, "_count_pending_stories", racing)
        res = await call(env, "POST", "/api/success-stories", story(), auth(env))
        assert res.status == 429
        assert len(env.DB.rows) == 5

    async def test_delete_of_changed_story_keeps_image(self, env, monkeypatch):
        sid = await create(env, image_data=PNG, image_type="image/png")
        real = worker._find_success_story

        async def changed_after_read(env_, pk):
            found = await real(env_, pk)
            row = found[0]
            snapshot = MockRow(**vars(row))
            row.payload += " "
            return snapshot, found[1], found[2]

        monkeypatch.setattr(worker, "_find_success_story", changed_after_read)
        res = await call(env, "DELETE", f"/api/success-stories/{sid}", headers=auth(env))
        assert res.status == 409
        assert len(env.DB.rows) == 1 and len(env.MY_BUCKET.objects) == 1

    async def test_outdated_edit_rejected(self, env):
        sid = await create(env)
        old = await version(env)
        path = f"/api/success-stories/{sid}"
        first = await call(env, "PATCH", path, {"description": "D1", "updated_at": old}, auth(env))
        second = await call(env, "PATCH", path, {"description": "D0", "updated_at": old}, auth(env))
        assert (first.status, second.status) == (200, 409)

    async def test_second_decision_on_same_version_rejected(self, env):
        sid = await create(env)
        seen = await version(env)
        admin = auth(env, "mod", "admin")
        path = f"/api/admin/success-stories/{sid}"
        first = await call(env, "PATCH", path, {"status": "published", "updated_at": seen}, admin)
        second = await call(env, "PATCH", path, {"status": "rejected", "updated_at": seen}, admin)
        assert (first.status, second.status) == (200, 409)

    async def test_failed_rollback_keeps_image(self, env, monkeypatch):
        calls = []

        async def failing_count(env_, uid):
            calls.append(uid)
            if len(calls) == 2:
                raise RuntimeError("recount failed")
            return 0

        async def failing_remove(*args):
            raise RuntimeError("delete failed")

        monkeypatch.setattr(worker, "_count_pending_stories", failing_count)
        monkeypatch.setattr(worker, "_remove_story_row", failing_remove)
        res = await call(env, "POST", "/api/success-stories",
                         story(image_data=PNG, image_type="image/png"), auth(env))
        assert res.status == 500
        assert len(env.DB.rows) == 1 and len(env.MY_BUCKET.objects) == 1

    async def test_rollback_keeps_a_moderated_story(self, env, monkeypatch):
        calls = []

        async def moderated_meanwhile(env_, uid):
            calls.append(uid)
            if len(calls) == 2:
                env_.DB.rows[0].payload += " "
                return 6
            return 0

        monkeypatch.setattr(worker, "_count_pending_stories", moderated_meanwhile)
        res = await call(env, "POST", "/api/success-stories",
                         story(image_data=PNG, image_type="image/png"), auth(env))
        assert res.status == 201
        assert len(env.DB.rows) == 1 and len(env.MY_BUCKET.objects) == 1