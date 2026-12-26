import base64
import json
from urllib.parse import urlencode
import pytest

from tests.helpers import MockRequest, MockRow, basic_auth_header, load_worker, make_env

worker = load_worker()
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 16).decode()


def _fake_cipher(text):
    # The test crypto stub is an identity cipher, so this is a valid v1 payload.
    return "v1:" + base64.b64encode(b"\x00" * 12 + text.encode()).decode()


class FakeDB:
    """In-memory stand-in that honours the story handlers' WHERE clauses."""

    def __init__(self):
        self.rows = []
        self.roles = {"mod": "admin"}
        self.fail = False
        self.private = set()
        self.commit_then_fail = False

    def prepare(self, sql):
        return _Stmt(self, sql)


class _Stmt:
    def __init__(self, db, sql):
        self.db, self.sql, self.args = db, sql, ()

    def bind(self, *args):
        self.args = args
        return self

    def _check(self):
        if self.db.fail:
            raise RuntimeError("D1 exploded: secret detail")

    async def first(self):
        self._check()
        role = self.db.roles.get(self.args[0], "member")
        return MockRow(role=role if role == "deleted" else _fake_cipher(role))

    async def all(self):
        self._check()
        if "FROM users" in self.sql:
           return MockRow(results=[
               MockRow(
                   id=uid,
                   name=_fake_cipher("Ada"),
                   role="x",
                   avatar_url="",
                   is_profile_public=int(uid not in self.db.private)
                )
                for uid in self.args
            ])
        if "updated_at>?" in self.sql:
            model, after_time, _, after_id, limit = self.args
            rows = sorted(
                (
                    r for r in self.db.rows
                    if r.legacy_model == model
                    and (r.updated_at, r.id) > (after_time, after_id)
            ),
            key=lambda r: (r.updated_at, r.id)
            )
            return MockRow(
                results=[MockRow(**vars(r)) for r in rows[:limit]]
            )
        args = list(self.args)
        limit, offset = args[-2:]
        args = args[:-2]
        count = self.sql.count("?", 0, self.sql.index("ORDER BY"))
        models, extra = args[:count], None
        if "user_id=?" in self.sql or "legacy_pk=?" in self.sql:
            models, extra = args[:count - 1], args[count - 1]
        rows = [r for r in self.db.rows if r.legacy_model in models]
        if "user_id=?" in self.sql:
            rows = [r for r in rows if r.user_id == extra]
        if "legacy_pk=?" in self.sql:
            rows = [r for r in rows if r.legacy_pk == extra]
        return MockRow(results=[MockRow(**vars(r)) for r in rows[offset:offset + limit]])

    async def run(self):
        self._check()
        a, changes = self.args, 0
        if self.sql.startswith("INSERT"):
            pending = [r for r in self.db.rows if r.legacy_model == a[6] and r.user_id == a[7]]
            if len(pending) < a[8]:
                self.db.rows.append(MockRow(id=a[0], legacy_model=a[1], legacy_pk=a[2], user_id=a[3],
                                            payload=a[4], created_at="2026-01-01", updated_at=a[5]))
                changes = 1
        else:
            update = self.sql.startswith("UPDATE")
            where = self.sql.split(" WHERE ")[1]
            timed = "CASE WHEN" in self.sql
            key = a[4:] if timed else a[2:] if update else a
            for row in list(self.db.rows):
                if row.id != key[0] or ("payload=?" in where and row.payload != key[1]):
                    continue
                if "COUNT(*)" in where and row.legacy_model != key[2]:
                    pending = [r for r in self.db.rows
                               if r.legacy_model == key[3] and r.user_id == key[4]]
                    if len(pending) >= key[5]:
                        continue
                if update:
                    if not (timed and row.legacy_model == a[2]):
                        row.updated_at = a[3] if timed else "2026-01-01 00:00:00"
                    row.legacy_model, row.payload = a[0], a[1]
                else:
                    self.db.rows.remove(row)
                changes += 1
        if self.db.commit_then_fail:
            raise RuntimeError("lost the acknowledgement")

        return MockRow(meta=MockRow(changes=changes))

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


def admin_auth(env):
    return auth(env, "mod", "admin")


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
    env.DB.rows.append(MockRow(id="old-" + pk, legacy_model="web.SuccessStory", legacy_pk=pk,
                               user_id=user_id, payload=_fake_cipher(json.dumps(record)),
                               created_at="2020-01-01", updated_at="2020-01-01"))


async def version(env, sid, uid="alice"):
    res = await call(env, "GET", "/api/success-stories/mine", headers=auth(env, uid))
    return next(s["updated_at"] for s in res.json()["data"]["stories"] if s["id"] == sid)


async def decide(env, sid, status="published", seen=None):
    seen = seen or await version(env, sid)
    return await call(env, "PATCH", f"/api/admin/success-stories/{sid}",
                      {"status": status, "updated_at": seen}, admin_auth(env))


async def edit(env, sid, seen=None, **changes):
    seen = seen or await version(env, sid)
    return await call(env, "PATCH", f"/api/success-stories/{sid}",
                      {"updated_at": seen, **changes}, auth(env))


async def delete(env, sid, seen=None, headers=None):
    seen = seen or await version(env, sid)
    return await call(env, "DELETE", f"/api/success-stories/{sid}",
                      {"updated_at": seen}, headers or auth(env))


async def public_titles(env, query=""):
    res = await call(env, "GET", "/api/features?group=community&models=web.SuccessStory" + query)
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
        story(url="data:text/html,x"), story(url="//evil.example"), story(image_url="https://a.example/x.png"),
        story(image_data=base64.b64encode(b"<svg/>").decode(), image_type="image/png"),
        "not json", "[1]",
    ])
    async def test_invalid_input_rejected(self, env, body):
        res = await call(env, "POST", "/api/success-stories", body, auth(env))
        assert res.status == 400
        assert env.DB.rows == []

    async def test_pending_cap_leaves_no_orphan_image(self, env):
        for _ in range(5):
            await create(env)
        res = await call(env, "POST", "/api/success-stories",
                         story(image_data=PNG, image_type="image/png"), auth(env))
        assert res.status == 429
        assert len(env.DB.rows) == 5 and env.MY_BUCKET.objects == {}


class TestVisibility:
    async def test_model_name_follows_status(self, env):
        sid = await create(env)
        assert env.DB.rows[0].legacy_model == "web.SuccessStoryPending"
        await decide(env, sid, "rejected")
        assert env.DB.rows[0].legacy_model == "web.SuccessStoryRejected"
        await edit(env, sid, title="Again")
        await decide(env, sid)
        assert env.DB.rows[0].legacy_model == "web.SuccessStory"

    async def test_pending_hidden_until_approved(self, env):
        sid = await create(env)
        assert await public_titles(env) == []
        assert "I shipped it" not in await page(env)
        assert (await decide(env, sid)).status == 200
        assert await public_titles(env) == ["I shipped it"]
        html = await page(env)
        assert f'data-story-id="{sid}"' in html
        assert ">Ada<" in html

    async def test_legacy_story_stays_visible(self, env):
        seed_legacy(env, status="draft")
        assert await public_titles(env) == ["Old win"]
        assert "Old win" in await page(env)

    async def test_small_limit_finds_older_published_story(self, env):
        seed_legacy(env, user_id="bob")
        for _ in range(5):
            await create(env)
        assert await public_titles(env, "&limit=1") == ["Old win"]

    async def test_test_records_do_not_use_up_the_cap(self, env):
        seed_legacy(env, pk="1", title="Test story")
        seed_legacy(env, pk="2")
        stories = await worker._load_success_stories(env, listed=worker._is_listed_story, limit=1)
        assert [row.legacy_pk for row, _, _ in stories] == ["2"]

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
        await decide(env, sid)
        html = await page(env)
        assert "<script>" not in html
        assert "{" not in html


class TestAuthorization:
    async def test_owner_edit_returns_story_to_review(self, env):
        sid = await create(env)
        await decide(env, sid)
        res = await edit(env, sid, title="New")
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
        res = await delete(env, sid, await version(env, sid), auth(env, "bob"))
        assert res.status == 404

    async def test_owner_delete(self, env):
        sid = await create(env)
        assert (await delete(env, sid)).status == 200
        assert env.DB.rows == []

    async def test_delete_from_outdated_view_rejected(self, env):
        sid = await create(env, image_data=PNG, image_type="image/png")
        seen = await version(env, sid)
        await edit(env, sid, title="Newer")
        assert (await delete(env, sid, seen)).status == 409
        assert len(env.DB.rows) == 1 and len(env.MY_BUCKET.objects) == 1

    async def test_outdated_edit_rejected(self, env):
        sid = await create(env)
        seen = await version(env, sid)
        first = await edit(env, sid, seen, description="D1")
        second = await edit(env, sid, seen, description="D0")
        assert (first.status, second.status) == (200, 409)

    async def test_moderation_requires_moderator(self, env):
        sid = await create(env)
        path = f"/api/admin/success-stories/{sid}"
        body = {"status": "published"}
        assert (await call(env, "PATCH", path, body)).status == 401
        assert (await call(env, "PATCH", path, body, auth(env))).status == 403
        assert (await call(env, "GET", "/api/admin/success-stories", headers=auth(env))).status == 403

    @pytest.mark.parametrize("role", ["deleted", "member"])
    async def test_old_admin_token_loses_access(self, env, role):
        sid = await create(env, image_data=PNG, image_type="image/png")
        env.DB.roles["mod"] = role
        assert (await call(env, "GET", "/api/admin/success-stories", headers=admin_auth(env))).status == 403
        assert (await decide(env, sid)).status == 403
        res = await call(env, "GET", f"/api/success-stories/{sid}/image", headers=admin_auth(env))
        assert res.status == 404

    async def test_basic_auth_admin_can_list(self, env):
        headers = {"Authorization": basic_auth_header("admin", "adminpass")}
        assert (await call(env, "GET", "/api/admin/success-stories", headers=headers)).status == 200

    async def test_second_decision_on_same_version_rejected(self, env):
        sid = await create(env)
        seen = await version(env, sid)
        first = await decide(env, sid, "published", seen)
        second = await decide(env, sid, "rejected", seen)
        assert (first.status, second.status) == (200, 409)

    async def test_conditional_write_protects_concurrent_change(self, env, monkeypatch):
        sid = await create(env)
        real = worker._find_success_story
        changed = _fake_cipher("concurrent change")

        async def change_after_read(env_, pk):
            found = await real(env_, pk)
            env_.DB.rows[0].payload = changed
            return found

        seen = await version(env, sid)
        monkeypatch.setattr(worker, "_find_success_story", change_after_read)
        res = await decide(env, sid, seen=seen)
        assert res.status == 409
        assert env.DB.rows[0].payload == changed

class TestModerationQueue:
    async def queue(self, env, cursor=None):
        query = "?" + urlencode(cursor) if cursor else ""
        res = await call(env, "GET", "/api/admin/success-stories" + query, headers=admin_auth(env))
        return res.json()["data"]

    async def test_decisions_do_not_shift_later_pages(self, env):
        for i in range(60):
            seed_legacy(env, pk=str(i))
        ids = [await create(env, f"user{i}") for i in range(51)]
        first = await self.queue(env)
        assert len(first["stories"]) == 50 and first["next_cursor"]
        decided = first["stories"][0]
        await decide(env, decided["id"], seen=decided["updated_at"])
        rest = await self.queue(env, first["next_cursor"])
        assert rest["next_cursor"] is None
        seen = {s["id"] for s in first["stories"] + rest["stories"]}
        assert len(rest["stories"]) == 1 and seen == set(ids)


class TestPendingCapOnEdit:
    async def test_edit_cannot_add_a_sixth_pending_story(self, env):
        sid = await create(env)
        await decide(env, sid)
        for _ in range(5):
            await create(env)
        res = await edit(env, sid, title="Changed", image_data=PNG, image_type="image/png")
        assert res.status == 429
        assert await public_titles(env) == ["I shipped it"]
        assert env.MY_BUCKET.objects == {}

    async def test_pending_story_stays_editable_at_the_cap(self, env):
        ids = [await create(env) for _ in range(5)]
        assert (await edit(env, ids[0], title="Fixed typo")).status == 200

class TestImagesAndErrors:
    async def test_pending_image_is_private(self, env):
        sid = await create(env, image_data=PNG, image_type="image/png")
        path = f"/api/success-stories/{sid}/image"
        assert next(iter(env.MY_BUCKET.objects)).startswith("success-stories/")
        assert (await call(env, "GET", path)).status == 404
        assert (await call(env, "GET", path, headers=auth(env, "bob"))).status == 404
        assert (await call(env, "GET", path, headers=auth(env))).status == 200
        await decide(env, sid)
        assert (await call(env, "GET", path)).status == 200

    async def test_delete_and_remove_clean_up_images(self, env):
        sid = await create(env, image_data=PNG, image_type="image/png")
        await edit(env, sid, remove_image=True)
        assert env.MY_BUCKET.objects == {}
        await edit(env, sid, image_data=PNG, image_type="image/png")
        await delete(env, sid)
        assert env.MY_BUCKET.objects == {}

    async def test_lost_acknowledgement_on_create_keeps_image(self, env):
        env.DB.commit_then_fail = True
        res = await call(env, "POST", "/api/success-stories",
                         story(image_data=PNG, image_type="image/png"), auth(env))
        assert res.status == 500
        assert len(env.DB.rows) == 1 and len(env.MY_BUCKET.objects) == 1

    async def test_lost_acknowledgement_on_edit_keeps_new_image(self, env):
        sid = await create(env)
        seen = await version(env, sid)
        env.DB.commit_then_fail = True
        res = await edit(env, sid, seen, image_data=PNG, image_type="image/png")
        assert res.status == 500
        assert len(env.MY_BUCKET.objects) == 1

    @pytest.mark.parametrize("sid", ["../x", "a%20b", "x" * 65])
    async def test_invalid_identifier(self, env, sid):
        res = await call(env, "DELETE", f"/api/success-stories/{sid}", headers=auth(env))
        assert res.status == 404

    async def test_database_error_is_not_leaked(self, env):
        env.DB.fail = True
        res = await call(env, "POST", "/api/success-stories", story(), auth(env))
        assert res.status == 500
        assert "secret detail" not in res.body

class TestPrivacyAndReview:
    async def test_private_profile_is_not_disclosed(self, env):
        env.DB.private.add("alice")
        sid = await create(env)
        await decide(env, sid)
        html = await page(env)
        assert ">Ada<" not in html and "Community member" in html

    async def test_admin_owner_edit_needs_review(self, env):
        env.DB.roles["alice"] = "admin"
        sid = await create(env)
        await decide(env, sid)
        res = await call(env, "PATCH", f"/api/success-stories/{sid}",
                         {"title": "New", "updated_at": await version(env, sid)},
                         auth(env, "alice", "admin"))
        assert res.json()["data"]["status"] == "pending"
        assert await public_titles(env) == []

    async def test_linked_cover_dropped_once_reviewed(self, env):
        seed_legacy(env, featured_image="https://tracker.example/a.png")
        assert "tracker.example" in await page(env)
        await edit(env, "7", title="Updated")
        res = await call(env, "GET", "/api/admin/success-stories", headers=admin_auth(env))
        assert res.json()["data"]["stories"][0]["image_url"] == ""

    async def test_resubmission_joins_the_end_of_the_queue(self, env):
        seed_legacy(env)
        first = await create(env, "bob")
        await edit(env, "7", title="Resubmitted")
        res = await call(env, "GET", "/api/admin/success-stories", headers=admin_auth(env))
        assert [s["id"] for s in res.json()["data"]["stories"]] == [first, "7"]

    async def test_editing_a_pending_story_keeps_its_place(self, env):
        first = await create(env)
        entered = env.DB.rows[0].updated_at
        await edit(env, first, title="Fixed typo")
        assert env.DB.rows[0].updated_at == entered

    async def test_concurrent_change_at_the_cap_is_a_conflict(self, env, monkeypatch):
        sid = await create(env)
        await decide(env, sid)
        seen = await version(env, sid)
        for _ in range(4):
            await create(env)
        real = worker._write_success_story

        async def other_tab_saves_first(env_, row, record):
            monkeypatch.setattr(worker, "_write_success_story", real)
            assert (await edit(env_, sid, seen, title="Tab A")).status == 200
            return await real(env_, row, record)

        monkeypatch.setattr(worker, "_write_success_story", other_tab_saves_first)
        assert (await edit(env, sid, seen, title="Tab B")).status == 409