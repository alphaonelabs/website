"""
Tests for GET /api/features and /api/legacy-features (api_features).

It lists records carried over from the old site, one group at a time. They check how the group,
the optional models list and the limit are read, that groups with private data need a login and
are limited to the logged-in user, that models outside the chosen group are ignored, how stored
records are decrypted and summarised, and the routes.
"""

import json

from tests.helpers import MockDB, MockRequest, MockRow, load_worker, make_env, make_stmt

worker = load_worker()

JWT = "test-jwt-secret"
ENC_KEY = "test-encryption-key"

CHALLENGE_MODELS = ("web.Challenge", "web.ChallengeSubmission")
GROUP_IDS = [
    "community", "assessment", "progress", "challenges", "calendar", "videos", "grading", "donations",
]


def _parse(resp):
    return json.loads(resp.body)


def _headers(uid="user-1"):
    return {"Authorization": "Bearer " + worker.create_token(uid, "alice", "student", JWT)}


def _get(query="", headers=None, path="/api/features"):
    return MockRequest(method="GET", url="http://localhost" + path + query, headers=headers or {})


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

    def sql_of(self, prefix):
        for sql, _ in self.prepared:
            if sql.startswith(prefix):
                return sql
        raise AssertionError("no statement starting with " + prefix)

    def args_of(self, prefix):
        for sql, stmt in self.prepared:
            if sql.startswith(prefix):
                return stmt.bind.call_args.args
        raise AssertionError("no statement starting with " + prefix)


QUERY = "SELECT legacy_model,legacy_pk,payload,created_at,updated_at FROM legacy_records"


async def _record_row(model, pk, **fields):
    payload = json.dumps({"model": model, "pk": pk, "fields": fields})
    return MockRow(payload=await worker.encrypt_aes(payload, ENC_KEY))


class TestGroupsAndLogin:
    async def test_the_default_group_has_private_data_so_login_is_required(self):
        db = RecordingDB()
        r = await worker.api_features(_get(), make_env(db=db))
        assert r.status == 401
        assert db.prepared == []

    async def test_an_unknown_group_falls_back_to_the_default_group(self):
        db = RecordingDB([make_stmt(all_results=[])])
        r = await worker.api_features(_get("?group=nonsense", _headers()), make_env(db=db))
        assert r.status == 200
        assert _parse(r)["group"] == "community"
        assert _parse(r)["title"] == "Community"

    async def test_a_public_group_works_without_login(self):
        db = RecordingDB([make_stmt(all_results=[])])
        r = await worker.api_features(_get("?group=challenges"), make_env(db=db))
        assert r.status == 200
        body = _parse(r)
        assert body["group"] == "challenges"
        assert body["title"] == "Challenges"
        assert body["records"] == []

    async def test_the_response_lists_every_group(self):
        db = RecordingDB([make_stmt(all_results=[])])
        r = await worker.api_features(_get("?group=challenges"), make_env(db=db))
        groups = _parse(r)["groups"]
        assert [g["id"] for g in groups] == GROUP_IDS
        by_id = {g["id"]: g for g in groups}
        assert by_id["challenges"] == {"id": "challenges", "title": "Challenges", "count_models": 2}
        assert by_id["donations"]["count_models"] == 1

    async def test_private_groups_need_login(self):
        for group in ("community", "assessment", "progress", "calendar", "donations"):
            db = RecordingDB()
            r = await worker.api_features(_get("?group=" + group), make_env(db=db))
            assert r.status == 401, group
            assert db.prepared == [], group

    async def test_the_other_public_groups_work_without_login(self):
        for group in ("videos", "grading"):
            db = RecordingDB([make_stmt(all_results=[])])
            r = await worker.api_features(_get("?group=" + group), make_env(db=db))
            assert r.status == 200, group


class TestWhatIsQueried:
    async def test_a_public_group_queries_all_its_models_for_everyone(self):
        db = RecordingDB([make_stmt(all_results=[])])
        await worker.api_features(_get("?group=challenges", _headers("user-9")), make_env(db=db))
        sql = db.sql_of(QUERY)
        assert "WHERE legacy_model IN (?,?)" in sql
        assert "user_id" not in sql
        assert sql.endswith("ORDER BY updated_at DESC LIMIT ?")
        assert db.args_of(QUERY) == CHALLENGE_MODELS + (100,)

    async def test_a_private_group_is_limited_to_the_logged_in_user(self):
        db = RecordingDB([make_stmt(all_results=[])])
        await worker.api_features(_get("?group=donations", _headers("user-9")), make_env(db=db))
        sql = db.sql_of(QUERY)
        assert "WHERE legacy_model IN (?) AND user_id=?" in sql
        assert db.args_of(QUERY) == ("web.Donation", "user-9", 100)

    async def test_the_models_list_narrows_the_group(self):
        db = RecordingDB([make_stmt(all_results=[])])
        await worker.api_features(
            _get("?group=community&models=web.ForumTopic, web.ForumReply"), make_env(db=db)
        )
        assert db.args_of(QUERY) == ("web.ForumTopic", "web.ForumReply", 100)

    async def test_the_single_model_name_also_works(self):
        db = RecordingDB([make_stmt(all_results=[])])
        await worker.api_features(_get("?group=community&model=web.BlogPost"), make_env(db=db))
        assert db.args_of(QUERY) == ("web.BlogPost", 100)

    async def test_models_outside_the_group_are_ignored(self):
        db = RecordingDB([make_stmt(all_results=[])])
        await worker.api_features(_get("?group=challenges&models=web.Donation,web.Message"), make_env(db=db))
        assert db.args_of(QUERY) == CHALLENGE_MODELS + (100,)

    async def test_asking_for_a_private_model_in_a_public_group_does_not_expose_it(self):
        db = RecordingDB([make_stmt(all_results=[])])
        await worker.api_features(_get("?group=challenges&models=web.Message"), make_env(db=db))
        assert "web.Message" not in db.args_of(QUERY)
        assert "web.PeerMessage" not in db.args_of(QUERY)

    async def test_a_private_model_in_a_narrowed_list_still_needs_login(self):
        db = RecordingDB()
        r = await worker.api_features(_get("?group=community&models=web.PeerMessage"), make_env(db=db))
        assert r.status == 401
        assert db.prepared == []


class TestLimit:
    async def _limit(self, query):
        db = RecordingDB([make_stmt(all_results=[])])
        await worker.api_features(_get("?group=challenges" + query), make_env(db=db))
        return db.args_of(QUERY)[-1]

    async def test_the_default_limit_is_100(self):
        assert await self._limit("") == 100

    async def test_a_limit_in_range_is_used(self):
        assert await self._limit("&limit=5") == 5

    async def test_a_limit_above_250_is_cut_to_250(self):
        assert await self._limit("&limit=1000") == 250

    async def test_a_limit_below_one_is_raised_to_one(self):
        assert await self._limit("&limit=0") == 1
        assert await self._limit("&limit=-5") == 1

    async def test_a_limit_that_is_not_a_number_falls_back_to_100(self):
        assert await self._limit("&limit=abc") == 100


class TestRecords:
    async def test_stored_records_are_decrypted_and_summarised(self):
        row = await _record_row("web.Challenge", "7", title="Daily quiz", description="Do one quiz today")
        db = RecordingDB([make_stmt(all_results=[row])])
        r = await worker.api_features(_get("?group=challenges"), make_env(db=db))
        records = _parse(r)["records"]
        assert len(records) == 1
        assert records[0]["model"] == "web.Challenge"
        assert records[0]["legacy_pk"] == "7"
        assert records[0]["title"] == "Daily quiz"
        assert records[0]["description"] == "Do one quiz today"

    async def test_a_record_that_cannot_be_decrypted_is_skipped(self, monkeypatch):
        seen = []

        async def fake_capture(exc, *args, **kwargs):
            seen.append(kwargs.get("where"))

        monkeypatch.setattr(worker, "capture_exception", fake_capture)
        good = await _record_row("web.Challenge", "7", title="Daily quiz")
        broken = MockRow(payload="this is not encrypted")
        db = RecordingDB([make_stmt(all_results=[broken, good])])
        r = await worker.api_features(_get("?group=challenges"), make_env(db=db))
        assert r.status == 200
        assert [rec["title"] for rec in _parse(r)["records"]] == ["Daily quiz"]
        assert seen == ["template_records.decrypt"]

    async def test_test_success_stories_are_hidden(self):
        hidden = await _record_row("web.SuccessStory", "1", title="Test Success Story")
        shown = await _record_row("web.SuccessStory", "2", title="I learned Python")
        db = RecordingDB([make_stmt(all_results=[hidden, shown])])
        r = await worker.api_features(
            _get("?group=community&models=web.SuccessStory", _headers()), make_env(db=db)
        )
        assert [rec["title"] for rec in _parse(r)["records"]] == ["I learned Python"]

    async def test_a_missing_table_gives_an_empty_list(self):
        failing = make_stmt()
        failing.bind.return_value.all.side_effect = Exception("D1_ERROR: no such table: legacy_records")
        db = RecordingDB([failing])
        r = await worker.api_features(_get("?group=challenges"), make_env(db=db))
        assert r.status == 200
        assert _parse(r)["records"] == []

    async def test_other_database_errors_are_not_hidden(self):
        failing = make_stmt()
        failing.bind.return_value.all.side_effect = Exception("D1_ERROR: disk is full")
        db = RecordingDB([failing])
        try:
            await worker.api_features(_get("?group=challenges"), make_env(db=db))
        except Exception as exc:
            assert "disk is full" in str(exc)
        else:
            raise AssertionError("the error should not be hidden")


class TestRoutes:
    async def test_api_features_reaches_the_handler(self):
        db = RecordingDB([make_stmt(all_results=[])])
        r = await worker._dispatch(_get("?group=videos"), make_env(db=db))
        assert r.status == 200
        assert _parse(r)["group"] == "videos"

    async def test_the_legacy_features_path_is_an_alias(self):
        db = RecordingDB([make_stmt(all_results=[])])
        r = await worker._dispatch(_get("?group=videos", path="/api/legacy-features"), make_env(db=db))
        assert r.status == 200
        assert _parse(r)["group"] == "videos"

    async def test_the_private_group_is_refused_through_the_router(self):
        db = RecordingDB()
        r = await worker._dispatch(_get(), make_env(db=db))
        assert r.status == 401
        assert db.prepared == []
