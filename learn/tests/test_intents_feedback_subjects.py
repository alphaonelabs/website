"""
Tests for three small public endpoints that had no tests:
- GET/POST /api/intents   (api_list_learning_intents, api_create_learning_intent)
- POST /api/feedback      (api_feedback)
- GET /api/subjects       (api_list_subjects)

They check validation, that free text is stored encrypted, the honeypot field on feedback,
the retry when a table is missing, and that database errors do not leak details.
"""

import json

from tests.helpers import MockDB, MockRequest, MockRow, json_request, load_worker, make_env, make_stmt

worker = load_worker()

KEY = "test-encryption-key"
JWT = "test-jwt-secret"


def _parse(resp):
    return json.loads(resp.body)


def _headers(uid="user-1"):
    return {"Authorization": "Bearer " + worker.create_token(uid, "alice", "student", JWT)}


class RecordingDB(MockDB):
    def __init__(self, stmts=None):
        super().__init__(stmts)
        self.prepared = []

    def prepare(self, sql):
        stmt = super().prepare(sql)
        self.prepared.append((" ".join(sql.split()), stmt))
        return stmt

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

    def ran(self, prefix):
        return any(sql.startswith(prefix) for sql, _ in self.prepared)

    def executed(self, prefix):
        for sql, stmt in self.prepared:
            if sql.startswith(prefix):
                stmt.bind.return_value.run.assert_awaited_once()
                return True
        raise AssertionError("no statement starting with " + prefix)


def _failing(message):
    stmt = make_stmt()
    for name in ("first", "run", "all"):
        getattr(stmt.bind.return_value, name).side_effect = Exception(message)
    return stmt


# ---------------------------------------------------------------------------
# /api/intents
# ---------------------------------------------------------------------------

async def _intent_row(**overrides):
    values = dict(
        id="i-1", kind="learn", title="Learn Python", subject="coding", status="open",
        description=await worker.encrypt_aes("Beginner level", KEY), created_at="2026-12-01 10:00:00",
        name_enc=await worker.encrypt_aes("Alice", KEY),
    )
    values.update(overrides)
    return MockRow(**values)


class TestListIntents:
    def _get(self, query=""):
        return MockRequest(method="GET", url="http://localhost/api/intents" + query)

    async def test_an_unknown_kind_is_a_400(self):
        r = await worker.api_list_learning_intents(self._get("?kind=other"), make_env(db=RecordingDB()))
        assert r.status == 400

    async def test_no_kind_lists_all_open_intents(self):
        db = RecordingDB([make_stmt(all_results=[])])
        r = await worker.api_list_learning_intents(self._get(), make_env(db=db))
        assert r.status == 200
        assert _parse(r) == {"intents": []}
        sql = db.sql_of("SELECT")
        assert "li.status='open'" in sql and "li.kind=?" not in sql
        assert "LIMIT 100" in sql

    async def test_a_kind_filters_the_list_and_is_passed_as_a_parameter(self):
        for kind in ("learn", "teach"):
            db = RecordingDB([make_stmt(all_results=[])])
            await worker.api_list_learning_intents(self._get("?kind=" + kind), make_env(db=db))
            assert "li.kind=?" in db.sql_of("SELECT")
            assert db.args_of("SELECT") == (kind,)

    async def test_description_and_name_are_decrypted(self):
        db = RecordingDB([make_stmt(all_results=[await _intent_row()])])
        r = await worker.api_list_learning_intents(self._get(), make_env(db=db))
        assert _parse(r)["intents"] == [{
            "id": "i-1", "kind": "learn", "title": "Learn Python", "subject": "coding",
            "description": "Beginner level", "status": "open",
            "created_at": "2026-12-01 10:00:00", "user_name": "Alice",
        }]


class TestCreateIntent:
    def _post(self, payload, headers=None):
        return json_request("/api/intents", payload, headers=headers)

    async def test_login_is_required(self):
        db = RecordingDB()
        r = await worker.api_create_learning_intent(self._post({"kind": "learn", "title": "x"}), make_env(db=db))
        assert r.status == 401
        assert db.prepared == []

    async def test_bad_json_is_a_400(self):
        req = MockRequest(method="POST", url="http://localhost/api/intents", headers=_headers(), body="nope")
        r = await worker.api_create_learning_intent(req, make_env(db=RecordingDB()))
        assert r.status == 400

    async def test_kind_must_be_learn_or_teach(self):
        for kind in ("", "other", None, 5):
            db = RecordingDB()
            r = await worker.api_create_learning_intent(self._post({"kind": kind, "title": "x"}, _headers()), make_env(db=db))
            assert r.status == 400, kind
            assert not db.ran("INSERT")

    async def test_a_title_is_required(self):
        for title in ("", "   ", None):
            db = RecordingDB()
            r = await worker.api_create_learning_intent(self._post({"kind": "learn", "title": title}, _headers()), make_env(db=db))
            assert r.status == 400, title
            assert not db.ran("INSERT")

    async def test_a_request_is_saved_for_the_logged_in_user_with_an_encrypted_description(self):
        db = RecordingDB([make_stmt()])
        payload = {"kind": "teach", "title": "  Teach chess  ", "subject": " games ", "description": "  secret details  "}
        r = await worker.api_create_learning_intent(self._post(payload, _headers("user-7")), make_env(db=db))
        assert r.status == 200
        body = _parse(r)
        assert body["message"] == "Request posted"
        args = db.args_of("INSERT INTO learning_intents")
        assert args[0] == body["data"]["id"]
        assert args[1:4] == ("user-7", "teach", "Teach chess")
        assert args[4] == "games"
        assert "secret details" not in args[5]  # stored encrypted
        assert await worker.decrypt_aes(args[5], KEY) == "secret details"
        assert args[6] == "open"
        assert db.executed("INSERT INTO learning_intents")

    async def test_the_description_is_optional(self):
        db = RecordingDB([make_stmt()])
        r = await worker.api_create_learning_intent(self._post({"kind": "learn", "title": "Math"}, _headers()), make_env(db=db))
        assert r.status == 200
        args = db.args_of("INSERT INTO learning_intents")
        assert args[4] == ""
        assert await worker.decrypt_aes(args[5], KEY) == ""

    async def test_the_user_id_in_the_body_is_ignored(self):
        db = RecordingDB([make_stmt()])
        payload = {"kind": "learn", "title": "Math", "user_id": "someone-else"}
        await worker.api_create_learning_intent(self._post(payload, _headers("user-7")), make_env(db=db))
        assert "someone-else" not in db.args_of("INSERT INTO learning_intents")
        assert db.args_of("INSERT INTO learning_intents")[1] == "user-7"

    async def test_routes(self):
        db = RecordingDB([make_stmt(all_results=[])])
        r = await worker._dispatch(MockRequest(method="GET", url="http://localhost/api/intents"), make_env(db=db))
        assert r.status == 200
        r = await worker._dispatch(self._post({"kind": "learn", "title": "x"}), make_env(db=RecordingDB()))
        assert r.status == 401


# ---------------------------------------------------------------------------
# /api/feedback
# ---------------------------------------------------------------------------

class TestFeedback:
    def _post(self, payload, headers=None):
        return json_request("/api/feedback", payload, headers=headers)

    async def test_only_post_is_allowed(self):
        req = MockRequest(method="GET", url="http://localhost/api/feedback")
        r = await worker.api_feedback(req, make_env(db=RecordingDB()))
        assert r.status == 405

    async def test_bad_json_is_a_400(self):
        req = MockRequest(method="POST", url="http://localhost/api/feedback", body="nope")
        r = await worker.api_feedback(req, make_env(db=RecordingDB()))
        assert r.status == 400

    async def test_a_message_is_required(self):
        for message in ("", "   ", None):
            db = RecordingDB()
            r = await worker.api_feedback(self._post({"message": message}), make_env(db=db))
            assert r.status == 400, message
            assert not db.ran("INSERT")

    async def test_a_message_over_5000_characters_is_rejected(self):
        db = RecordingDB([make_stmt()])
        r = await worker.api_feedback(self._post({"message": "x" * 5001}), make_env(db=db))
        assert r.status == 400
        assert not db.ran("INSERT")
        r = await worker.api_feedback(self._post({"message": "x" * 5000}), make_env(db=RecordingDB([make_stmt()])))
        assert r.status == 200

    async def test_the_honeypot_field_pretends_to_succeed_and_saves_nothing(self):
        db = RecordingDB()
        r = await worker.api_feedback(self._post({"message": "buy now", "company_website": "http://spam"}), make_env(db=db))
        assert r.status == 200
        assert db.prepared == []

    async def test_anonymous_feedback_is_saved_encrypted_without_a_user(self):
        db = RecordingDB([make_stmt()])
        payload = {"name": "Sam", "email": "sam@example.com", "message": "Great site"}
        r = await worker.api_feedback(self._post(payload), make_env(db=db))
        assert r.status == 200
        args = db.args_of("INSERT INTO feedback_messages")
        assert args[1] is None
        for plain, stored in (("Sam", args[2]), ("sam@example.com", args[3]), ("Great site", args[4])):
            assert plain not in stored
            assert await worker.decrypt_aes(stored, KEY) == plain
        assert db.executed("INSERT INTO feedback_messages")

    async def test_feedback_from_a_logged_in_user_is_linked_to_them(self):
        db = RecordingDB([make_stmt()])
        await worker.api_feedback(self._post({"message": "Hi"}, _headers("user-7")), make_env(db=db))
        assert db.args_of("INSERT INTO feedback_messages")[1] == "user-7"

    async def test_name_and_email_are_cut_to_their_limits(self):
        db = RecordingDB([make_stmt()])
        payload = {"name": "n" * 500, "email": "e" * 500, "message": "Hi"}
        await worker.api_feedback(self._post(payload), make_env(db=db))
        args = db.args_of("INSERT INTO feedback_messages")
        assert len(await worker.decrypt_aes(args[2], KEY)) == 160
        assert len(await worker.decrypt_aes(args[3], KEY)) == 240

    async def test_a_missing_table_is_created_and_the_insert_is_retried(self, monkeypatch):
        calls = []

        async def fake_init(env):
            calls.append("init")

        monkeypatch.setattr(worker, "init_db", fake_init)
        first = make_stmt()
        first.bind.return_value.run.side_effect = Exception("D1_ERROR: no such table: feedback_messages")
        second = make_stmt()
        db = RecordingDB([first, second])
        r = await worker.api_feedback(self._post({"message": "Hi"}), make_env(db=db))
        assert r.status == 200
        assert calls == ["init"]
        assert sum(1 for sql, _ in db.prepared if sql.startswith("INSERT INTO feedback_messages")) == 2
        second.bind.return_value.run.assert_awaited_once()

    async def test_other_database_errors_are_a_500_without_details(self):
        db = RecordingDB([_failing("secret db detail")])
        r = await worker.api_feedback(self._post({"message": "Hi"}), make_env(db=db))
        assert r.status == 500
        assert "secret db detail" not in r.body

    async def test_route(self):
        r = await worker._dispatch(self._post({"message": ""}), make_env(db=RecordingDB()))
        assert r.status == 400


# ---------------------------------------------------------------------------
# /api/subjects
# ---------------------------------------------------------------------------

class TestSubjects:
    def _get(self):
        return MockRequest(method="GET", url="http://localhost/api/subjects")

    async def test_subjects_are_listed_in_display_order_with_decrypted_descriptions(self):
        rows = [
            MockRow(id="s1", name="Math", slug="math", icon="calc", description=await worker.encrypt_aes("Numbers", KEY)),
            MockRow(id="s2", name="Art", slug="art", icon="", description=""),
        ]
        db = RecordingDB([make_stmt(all_results=rows)])
        r = await worker.api_list_subjects(self._get(), make_env(db=db))
        assert r.status == 200
        assert _parse(r)["subjects"] == [
            {"id": "s1", "name": "Math", "slug": "math", "description": "Numbers", "icon": "calc"},
            {"id": "s2", "name": "Art", "slug": "art", "description": "", "icon": ""},
        ]
        assert "ORDER BY display_order ASC, name ASC" in db.sql_of("SELECT")

    async def test_missing_optional_columns_become_empty_strings(self):
        db = RecordingDB([make_stmt(all_results=[MockRow(id="s1", name="Math")])])
        r = await worker.api_list_subjects(self._get(), make_env(db=db))
        assert _parse(r)["subjects"] == [{"id": "s1", "name": "Math", "slug": "", "description": "", "icon": ""}]

    async def test_no_subjects_gives_an_empty_list(self):
        db = RecordingDB([make_stmt(all_results=[])])
        r = await worker.api_list_subjects(self._get(), make_env(db=db))
        assert _parse(r) == {"subjects": []}

    async def test_route_is_public(self):
        db = RecordingDB([make_stmt(all_results=[])])
        r = await worker._dispatch(self._get(), make_env(db=db))
        assert r.status == 200
