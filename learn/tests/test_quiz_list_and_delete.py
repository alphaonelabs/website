"""
Tests for two quiz endpoints that had no tests:
- GET    /api/quizzes        (api_list_quizzes)
- DELETE /api/quizzes/:id    (api_delete_quiz)

They check the list (optional activity filter, field defaults, who counts as host, the
250 limit, retry when the tables are missing), and that only the activity host or an admin
can delete a quiz, that the questions are deleted before the quiz, and the routes.
"""

import json

from tests.helpers import MockDB, MockRequest, MockRow, load_worker, make_env, make_stmt

worker = load_worker()

JWT = "test-jwt-secret"


def _parse(resp):
    return json.loads(resp.body)


def _headers(uid="user-1", role="student"):
    return {"Authorization": "Bearer " + worker.create_token(uid, "alice", role, JWT)}


def _get(path, headers=None):
    return MockRequest(method="GET", url="http://localhost" + path, headers=headers or {})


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

    def sqls(self):
        return [sql for sql, _ in self.prepared]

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

    def executed(self, prefix):
        """True if the statement was prepared and its run() was awaited once."""
        for sql, stmt in self.prepared:
            if sql.startswith(prefix):
                stmt.bind.return_value.run.assert_awaited_once()
                return True
        raise AssertionError("no statement starting with " + prefix)


def _quiz_row(**overrides):
    values = dict(
        id="q-1",
        activity_id="act-1",
        activity_title="Intro to Python",
        title="Week 1 quiz",
        description="Basics",
        time_limit_minutes=15,
        passing_score=80,
        question_count=4,
        created_at="2026-01-01 10:00:00",
        updated_at="2026-01-02 10:00:00",
        host_id="host-1",
    )
    values.update(overrides)
    return MockRow(**values)


class TestListQuizzes:
    async def test_it_is_public_and_returns_the_quiz_fields(self):
        db = RecordingDB([make_stmt(all_results=[_quiz_row()])])
        r = await worker.api_list_quizzes(_get("/api/quizzes"), make_env(db=db))
        assert r.status == 200
        assert _parse(r)["quizzes"] == [
            {
                "id": "q-1",
                "activity_id": "act-1",
                "activity_title": "Intro to Python",
                "title": "Week 1 quiz",
                "description": "Basics",
                "time_limit_minutes": 15,
                "passing_score": 80,
                "question_count": 4,
                "created_at": "2026-01-01 10:00:00",
                "updated_at": "2026-01-02 10:00:00",
                "is_host": False,
            }
        ]

    async def test_an_empty_table_gives_an_empty_list(self):
        db = RecordingDB([make_stmt(all_results=[])])
        r = await worker.api_list_quizzes(_get("/api/quizzes"), make_env(db=db))
        assert r.status == 200
        assert _parse(r) == {"quizzes": []}

    async def test_empty_values_get_defaults(self):
        row = _quiz_row(
            description=None, time_limit_minutes=None, passing_score=None, question_count=None, activity_title=None
        )
        db = RecordingDB([make_stmt(all_results=[row])])
        r = await worker.api_list_quizzes(_get("/api/quizzes"), make_env(db=db))
        quiz = _parse(r)["quizzes"][0]
        assert quiz["description"] == ""
        assert quiz["activity_title"] == ""
        assert quiz["time_limit_minutes"] == 0
        assert quiz["passing_score"] == 70
        assert quiz["question_count"] == 0

    async def test_without_a_filter_it_lists_everything_newest_first_up_to_250(self):
        db = RecordingDB([make_stmt(all_results=[])])
        await worker.api_list_quizzes(_get("/api/quizzes"), make_env(db=db))
        sql = db.sql_of("SELECT q.id")
        assert "WHERE q.activity_id" not in sql
        assert sql.endswith("ORDER BY q.created_at DESC LIMIT 250")

    async def test_the_activity_filter_is_bound_not_pasted_into_the_sql(self):
        db = RecordingDB([make_stmt(all_results=[])])
        evil = "act-1' OR '1'='1"
        await worker.api_list_quizzes(_get("/api/quizzes?activity_id=" + evil), make_env(db=db))
        sql = db.sql_of("SELECT q.id")
        assert "WHERE q.activity_id = ?" in sql
        assert sql.endswith("ORDER BY q.created_at DESC LIMIT 250")
        assert evil not in sql
        assert db.args_of("SELECT q.id") == (evil,)

    async def test_the_host_sees_is_host_true_on_their_own_quizzes_only(self):
        rows = [_quiz_row(id="q-1", host_id="host-1"), _quiz_row(id="q-2", host_id="someone-else")]
        db = RecordingDB([make_stmt(all_results=rows)])
        r = await worker.api_list_quizzes(_get("/api/quizzes", _headers("host-1")), make_env(db=db))
        flags = {q["id"]: q["is_host"] for q in _parse(r)["quizzes"]}
        assert flags == {"q-1": True, "q-2": False}

    async def test_an_admin_is_host_on_every_quiz(self):
        rows = [_quiz_row(id="q-1", host_id="host-1"), _quiz_row(id="q-2", host_id="someone-else")]
        db = RecordingDB([make_stmt(all_results=rows)])
        r = await worker.api_list_quizzes(_get("/api/quizzes", _headers("admin-1", "admin")), make_env(db=db))
        assert all(q["is_host"] for q in _parse(r)["quizzes"])

    async def test_a_bad_token_is_treated_as_logged_out(self):
        db = RecordingDB([make_stmt(all_results=[_quiz_row()])])
        req = _get("/api/quizzes", {"Authorization": "Bearer not-a-real-token"})
        r = await worker.api_list_quizzes(req, make_env(db=db))
        assert r.status == 200
        assert _parse(r)["quizzes"][0]["is_host"] is False

    async def test_missing_tables_are_created_and_the_query_retried(self, monkeypatch):
        calls = []

        async def fake_init(env):
            calls.append("init")

        monkeypatch.setattr(worker, "init_db", fake_init)
        failing = make_stmt()
        failing.all.side_effect = Exception("D1_ERROR: no such table: quizzes")
        db = RecordingDB([failing, make_stmt(all_results=[_quiz_row()])])
        r = await worker.api_list_quizzes(_get("/api/quizzes"), make_env(db=db))
        assert r.status == 200
        assert calls == ["init"]
        assert len(_parse(r)["quizzes"]) == 1

    async def test_other_database_errors_are_not_swallowed(self, monkeypatch):
        async def fake_init(env):
            raise AssertionError("init_db must not run for other errors")

        monkeypatch.setattr(worker, "init_db", fake_init)
        failing = make_stmt()
        failing.all.side_effect = Exception("D1_ERROR: disk is full")
        db = RecordingDB([failing])
        try:
            await worker.api_list_quizzes(_get("/api/quizzes"), make_env(db=db))
        except Exception as exc:
            assert "disk is full" in str(exc)
        else:
            raise AssertionError("the error should not be hidden")


class TestDeleteQuiz:
    async def test_login_is_required_and_nothing_is_read_or_deleted(self):
        db = RecordingDB()
        r = await worker.api_delete_quiz(_delete("/api/quizzes/q-1"), make_env(db=db), "q-1")
        assert r.status == 401
        assert db.prepared == []

    async def test_a_missing_quiz_gives_404_and_deletes_nothing(self):
        db = RecordingDB([make_stmt(first=None)])
        r = await worker.api_delete_quiz(_delete("/api/quizzes/nope", _headers("host-1")), make_env(db=db), "nope")
        assert r.status == 404
        assert not db.ran("DELETE")

    async def test_the_lookup_finds_the_quiz_with_its_host(self):
        db = RecordingDB([make_stmt(first=None)])
        await worker.api_delete_quiz(_delete("/api/quizzes/q-1", _headers("host-1")), make_env(db=db), "q-1")
        sql = db.sql_of("SELECT q.id")
        assert "JOIN activities a ON a.id = q.activity_id" in sql
        assert "WHERE q.id = ?" in sql
        assert db.args_of("SELECT q.id") == ("q-1",)

    async def test_someone_who_is_not_the_host_gets_403_and_deletes_nothing(self):
        db = RecordingDB([make_stmt(first=MockRow(id="q-1", host_id="host-1"))])
        r = await worker.api_delete_quiz(_delete("/api/quizzes/q-1", _headers("other-user")), make_env(db=db), "q-1")
        assert r.status == 403
        assert "host" in _parse(r)["error"]
        assert not db.ran("DELETE")

    async def test_a_teacher_who_is_not_the_host_is_also_refused(self):
        db = RecordingDB([make_stmt(first=MockRow(id="q-1", host_id="host-1"))])
        r = await worker.api_delete_quiz(
            _delete("/api/quizzes/q-1", _headers("teacher-2", "teacher")), make_env(db=db), "q-1"
        )
        assert r.status == 403
        assert not db.ran("DELETE")

    async def test_the_host_can_delete_the_quiz(self):
        db = RecordingDB([make_stmt(first=MockRow(id="q-1", host_id="host-1")), make_stmt(), make_stmt()])
        r = await worker.api_delete_quiz(_delete("/api/quizzes/q-1", _headers("host-1")), make_env(db=db), "q-1")
        assert r.status == 200
        assert _parse(r)["message"] == "Quiz deleted"
        assert db.executed("DELETE FROM quizzes WHERE id = ?")
        assert db.args_of("DELETE FROM quizzes WHERE id = ?") == ("q-1",)

    async def test_an_admin_can_delete_a_quiz_they_do_not_host(self):
        db = RecordingDB([make_stmt(first=MockRow(id="q-1", host_id="host-1")), make_stmt(), make_stmt()])
        r = await worker.api_delete_quiz(
            _delete("/api/quizzes/q-1", _headers("admin-1", "admin")), make_env(db=db), "q-1"
        )
        assert r.status == 200
        assert db.executed("DELETE FROM quizzes WHERE id = ?")

    async def test_the_questions_are_deleted_before_the_quiz(self):
        order = []
        delete_questions = make_stmt()
        delete_questions.bind.return_value.run.side_effect = lambda: order.append("questions")
        delete_quiz = make_stmt()
        delete_quiz.bind.return_value.run.side_effect = lambda: order.append("quiz")
        db = RecordingDB([make_stmt(first=MockRow(id="q-1", host_id="host-1")), delete_questions, delete_quiz])
        await worker.api_delete_quiz(_delete("/api/quizzes/q-1", _headers("host-1")), make_env(db=db), "q-1")
        assert order == ["questions", "quiz"]
        assert db.executed("DELETE FROM quiz_questions WHERE quiz_id = ?")
        assert db.args_of("DELETE FROM quiz_questions WHERE quiz_id = ?") == ("q-1",)
        deletes = [sql for sql in db.sqls() if sql.startswith("DELETE")]
        assert deletes == ["DELETE FROM quiz_questions WHERE quiz_id = ?", "DELETE FROM quizzes WHERE id = ?"]

    async def test_missing_tables_are_created_and_the_delete_retried(self, monkeypatch):
        calls = []

        async def fake_init(env):
            calls.append("init")

        monkeypatch.setattr(worker, "init_db", fake_init)
        failing = make_stmt()
        failing.bind.return_value.run.side_effect = Exception("D1_ERROR: no such table: quiz_questions")
        retried_questions = make_stmt()
        retried_quiz = make_stmt()
        db = RecordingDB(
            [make_stmt(first=MockRow(id="q-1", host_id="host-1")), failing, retried_questions, retried_quiz]
        )
        r = await worker.api_delete_quiz(_delete("/api/quizzes/q-1", _headers("host-1")), make_env(db=db), "q-1")
        assert r.status == 200
        assert calls == ["init"]
        assert db.sqls().count("DELETE FROM quiz_questions WHERE quiz_id = ?") == 2
        retried_questions.bind.return_value.run.assert_awaited_once()
        retried_quiz.bind.return_value.run.assert_awaited_once()


class TestRoutes:
    async def test_get_on_the_collection_lists_quizzes(self):
        db = RecordingDB([make_stmt(all_results=[_quiz_row()])])
        r = await worker._dispatch(_get("/api/quizzes"), make_env(db=db))
        assert r.status == 200
        assert _parse(r)["quizzes"][0]["id"] == "q-1"

    async def test_delete_on_an_id_reaches_the_delete_handler(self):
        db = RecordingDB([make_stmt(first=MockRow(id="q-1_a", host_id="host-1")), make_stmt(), make_stmt()])
        r = await worker._dispatch(_delete("/api/quizzes/q-1_a", _headers("host-1")), make_env(db=db))
        assert r.status == 200
        assert _parse(r)["message"] == "Quiz deleted"
        assert db.args_of("DELETE FROM quizzes WHERE id = ?") == ("q-1_a",)

    async def test_an_unauthenticated_delete_is_rejected_through_the_router(self):
        db = RecordingDB()
        r = await worker._dispatch(_delete("/api/quizzes/q-1"), make_env(db=db))
        assert r.status == 401
        assert db.prepared == []
