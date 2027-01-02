"""Tests for the course assessment builder."""

import base64
import json
import pathlib
import sqlite3

import pytest
from unittest.mock import AsyncMock, MagicMock

from tests.helpers import load_worker, MockRequest, MockRow, MockDB, make_env, make_stmt, json_request

worker = load_worker()
JWT = "test-jwt-secret"


def _enc(val: str) -> str:
    return "v1:" + base64.b64encode(b"\x00" * 12 + val.encode("utf-8")).decode("ascii")


def _token(uid="host-1", role="host"):
    return worker.create_token(uid, "someone", role, JWT)


def _auth(token):
    return {"Authorization": f"Bearer {token}"} if token else None


def _upload_request(path, payload, token):
    headers = {**(_auth(token) or {}), "Content-Length": str(len(json.dumps(payload)))}
    return json_request(path, payload, headers=headers)


def _parse(resp):
    return json.loads(resp.body)


class RecordingDB(MockDB):
    def __init__(self, stmts=None):
        super().__init__(stmts)
        self.sqls = []

    def prepare(self, sql):
        self.sqls.append(sql)
        return super().prepare(sql)


ACT = MockRow(id="act-1", title="Course", host_id="host-1")


def _assessment_row(**over):
    base = dict(
        id="as-1", activity_id="act-1", kind="assignment", quiz_id=None, title="Essay",
        description=_enc("Write it"), is_mandatory=1, pass_mark=60, max_score=100,
        max_attempts=2, due_at="2030-01-01 10:00:00", allow_late=0,
        allowed_file_types="pdf,docx", status="published", display_order=0,
        created_at="2024-01-01", updated_at=None, host_id="host-1",
    )
    base.update(over)
    return MockRow(**base)


# ---------------------------------------------------------------------------
# create
# ---------------------------------------------------------------------------

class TestCreateAssessment:
    def _req(self, payload, token=None):
        return json_request("/api/activities/act-1/assessments", payload, headers=_auth(token))

    async def test_requires_auth(self):
        r = await worker.api_create_assessment(self._req({"kind": "assignment", "title": "x"}), make_env(), "act-1")
        assert r.status == 401

    async def test_non_host_is_forbidden(self):
        env = make_env(db=MockDB([make_stmt(first=ACT)]))
        req = self._req({"kind": "assignment", "title": "x"}, _token(uid="intruder", role="member"))
        r = await worker.api_create_assessment(req, env, "act-1")
        assert r.status == 403

    async def test_creates_assignment_with_settings(self):
        insert = make_stmt()
        env = make_env(db=MockDB([make_stmt(first=ACT), make_stmt(first=MockRow(next_order=2)), insert]))
        payload = {
            "kind": "assignment", "title": "Essay 1", "description": "Write it",
            "pass_mark": 60, "max_attempts": 3, "is_mandatory": True,
            "due_at": "2030-01-01T10:00:00Z", "allowed_file_types": ["pdf", "docx"],
        }
        r = await worker.api_create_assessment(self._req(payload, _token()), env, "act-1")
        assert r.status == 200
        values = insert.bind.call_args[0]
        assert "Essay 1" in values
        assert _enc("Write it") in values
        assert 60 in values and 3 in values and 2 in values
        assert "2030-01-01 10:00:00" in values
        assert "pdf,docx" in values

    @pytest.mark.parametrize("payload,message", [
        ({"kind": "essay", "title": "x"}, "kind"),
        ({"kind": "assignment"}, "title"),
        ({"kind": "assignment", "title": "x", "pass_mark": 101}, "pass_mark"),
        ({"kind": "assignment", "title": "x", "max_attempts": -1}, "max_attempts"),
        ({"kind": "assignment", "title": "x", "due_at": "not a date"}, "due_at"),
        ({"kind": "assignment", "title": "x", "due_at": "2030-01-01T25:00:00Z"}, "due_at"),
        ({"kind": "assignment", "title": "x", "allowed_file_types": ["exe"]}, "file type"),
        ({"kind": "assignment", "title": "x", "is_mandatory": "yes"}, "is_mandatory"),
        ({"kind": "quiz", "title": "x", "max_score": 50}, "only apply"),
    ])
    async def test_validation_errors(self, payload, message):
        env = make_env(db=MockDB([make_stmt(first=ACT)]))
        r = await worker.api_create_assessment(self._req(payload, _token()), env, "act-1")
        assert r.status == 400
        assert message in _parse(r)["error"]

    async def test_quiz_requires_quiz_id(self):
        env = make_env(db=MockDB([make_stmt(first=ACT)]))
        r = await worker.api_create_assessment(self._req({"kind": "quiz", "title": "Q"}, _token()), env, "act-1")
        assert r.status == 400
        assert "quiz_id" in _parse(r)["error"]

    async def test_quiz_must_belong_to_activity(self):
        env = make_env(db=MockDB([make_stmt(first=ACT), make_stmt(first=None)]))
        req = self._req({"kind": "quiz", "title": "Q", "quiz_id": "quiz-x"}, _token())
        r = await worker.api_create_assessment(req, env, "act-1")
        assert r.status == 404

    async def test_quiz_inherits_pass_mark_from_quiz(self):
        insert = make_stmt()
        env = make_env(db=MockDB([
            make_stmt(first=ACT),
            make_stmt(first=MockRow(id="quiz-1", passing_score=80)),
            make_stmt(first=MockRow(next_order=0)),
            insert,
        ]))
        req = self._req({"kind": "quiz", "title": "Quiz 1", "quiz_id": "quiz-1"}, _token())
        r = await worker.api_create_assessment(req, env, "act-1")
        assert r.status == 200
        values = insert.bind.call_args[0]
        assert 80 in values and "quiz-1" in values

    async def test_quiz_already_attached_returns_409(self):
        insert = make_stmt()
        insert.bind.return_value.run.side_effect = Exception("UNIQUE constraint failed: assessments.quiz_id")
        env = make_env(db=MockDB([
            make_stmt(first=ACT),
            make_stmt(first=MockRow(id="quiz-1", passing_score=70)),
            make_stmt(first=MockRow(next_order=0)),
            insert,
        ]))
        req = self._req({"kind": "quiz", "title": "Quiz 1", "quiz_id": "quiz-1"}, _token())
        r = await worker.api_create_assessment(req, env, "act-1")
        assert r.status == 409


# ---------------------------------------------------------------------------
# list / get
# ---------------------------------------------------------------------------

class TestListAssessments:
    def _req(self, token=None):
        return MockRequest(method="GET", url="http://localhost/api/activities/act-1/assessments", headers=_auth(token) or {})

    async def test_requires_auth(self):
        r = await worker.api_list_assessments(self._req(), make_env(), "act-1")
        assert r.status == 401

    async def test_unenrolled_learner_forbidden(self):
        env = make_env(db=MockDB([make_stmt(first=ACT), make_stmt(first=None)]))
        r = await worker.api_list_assessments(self._req(_token(uid="learner", role="member")), env, "act-1")
        assert r.status == 403

    async def test_learner_query_only_asks_for_published(self):
        db = RecordingDB([
            make_stmt(first=ACT),
            make_stmt(first=MockRow(id="enr-1")),
            make_stmt(all_results=[_assessment_row()]),
            make_stmt(all_results=[MockRow(id="res-1", assessment_id="as-1", file_name="brief.pdf",
                                           content_type="application/pdf", size_bytes=10, created_at="2024-01-01")]),
        ])
        r = await worker.api_list_assessments(self._req(_token(uid="learner", role="member")), make_env(db=db), "act-1")
        assert r.status == 200
        assert "status='published'" in db.sqls[2]
        item = _parse(r)["assessments"][0]
        assert item["title"] == "Essay"
        assert item["description"] == "Write it"
        assert item["allowed_file_types"] == ["pdf", "docx"]
        assert item["resources"][0]["file_name"] == "brief.pdf"

    async def test_host_sees_drafts_and_skips_enrollment_check(self):
        db = RecordingDB([
            make_stmt(first=ACT),
            make_stmt(all_results=[_assessment_row(status="draft")]),
            make_stmt(all_results=[]),
        ])
        r = await worker.api_list_assessments(self._req(_token()), make_env(db=db), "act-1")
        assert r.status == 200
        assert "status='published'" not in db.sqls[1]
        assert _parse(r)["assessments"][0]["status"] == "draft"


class TestGetAssessment:
    def _req(self, token=None):
        return MockRequest(method="GET", url="http://localhost/api/assessments/as-1", headers=_auth(token) or {})

    async def test_draft_hidden_from_learner(self):
        env = make_env(db=MockDB([make_stmt(first=_assessment_row(status="draft"))]))
        r = await worker.api_get_assessment(self._req(_token(uid="learner", role="member")), env, "as-1")
        assert r.status == 404

    async def test_unknown_assessment_404(self):
        env = make_env(db=MockDB([make_stmt(first=None)]))
        r = await worker.api_get_assessment(self._req(_token()), env, "nope")
        assert r.status == 404


# ---------------------------------------------------------------------------
# update / delete
# ---------------------------------------------------------------------------

class TestUpdateAssessment:
    def _req(self, payload, token=None):
        return json_request("/api/assessments/as-1", payload, headers=_auth(token), method="PATCH")

    async def test_host_can_update(self):
        update = make_stmt()
        env = make_env(db=MockDB([make_stmt(first=_assessment_row()), update]))
        r = await worker.api_update_assessment(self._req({"pass_mark": 55, "is_mandatory": False}, _token()), env, "as-1")
        assert r.status == 200
        values = update.bind.call_args[0]
        assert 55 in values and 0 in values and values[-1] == "as-1"

    async def test_learner_cannot_update(self):
        env = make_env(db=MockDB([make_stmt(first=_assessment_row())]))
        r = await worker.api_update_assessment(self._req({"pass_mark": 1}, _token(uid="learner", role="member")), env, "as-1")
        assert r.status == 403
        assert env.DB._idx == 1

    async def test_kind_cannot_change(self):
        env = make_env(db=MockDB([make_stmt(first=_assessment_row())]))
        r = await worker.api_update_assessment(self._req({"kind": "quiz"}, _token()), env, "as-1")
        assert r.status == 400

    async def test_empty_patch_rejected(self):
        env = make_env(db=MockDB([make_stmt(first=_assessment_row())]))
        r = await worker.api_update_assessment(self._req({}, _token()), env, "as-1")
        assert r.status == 400

    async def test_cannot_publish_quiz_without_questions(self):
        row = _assessment_row(kind="quiz", quiz_id="quiz-1", status="draft")
        env = make_env(db=MockDB([make_stmt(first=row), make_stmt(all_results=[])]))
        r = await worker.api_update_assessment(self._req({"status": "published"}, _token()), env, "as-1")
        assert r.status == 400
        assert "question" in _parse(r)["error"]


class TestPublishQuiz:
    """Creating as published and publishing a draft apply the same check."""

    @pytest.mark.parametrize("key,message", [("", "correct answer"), ("v1:broken", "cannot be read")])
    async def test_quiz_without_usable_answer_key(self, key, message):
        question = make_stmt(all_results=[MockRow(id="q1", correct_answer_encrypted=key)])
        row = _assessment_row(kind="quiz", quiz_id="quiz-1", status="draft")
        env = make_env(db=MockDB([make_stmt(first=row), question]))
        req = json_request("/api/assessments/as-1", {"status": "published"}, headers=_auth(_token()), method="PATCH")
        r = await worker.api_update_assessment(req, env, "as-1")
        assert r.status == 400 and message in _parse(r)["error"]

        env = make_env(db=MockDB([make_stmt(first=ACT), make_stmt(first=MockRow(id="quiz-1", passing_score=70)), question]))
        payload = {"kind": "quiz", "title": "Q", "quiz_id": "quiz-1", "status": "published"}
        r = await worker.api_create_assessment(
            json_request("/api/activities/act-1/assessments", payload, headers=_auth(_token())), env, "act-1")
        assert r.status == 400 and message in _parse(r)["error"]


def test_long_file_name_keeps_its_extension():
    name = worker._safe_filename("a" * 150 + ".pdf")
    assert len(name) == 100 and name.endswith(".pdf")


def test_deleted_rows_queue_their_files():
    """Run the migrations in SQLite: a cascade must queue every stored file."""
    db = sqlite3.connect(":memory:")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("CREATE TABLE activities (id TEXT PRIMARY KEY); CREATE TABLE users (id TEXT PRIMARY KEY);"
                     "CREATE TABLE quizzes (id TEXT PRIMARY KEY);")
    folder = pathlib.Path(__file__).parents[1] / "migrations"
    for name in ("0016_add_assessments", "0017_assessment_submissions", "0023_pending_file_deletions"):
        db.executescript((folder / f"{name}.sql").read_text())
    db.executescript("""
        INSERT INTO activities VALUES ('act'); INSERT INTO users VALUES ('u1'), ('u2');
        INSERT INTO assessments (id,activity_id,kind,title) VALUES ('as','act','assignment','T');
        INSERT INTO assessment_resources (id,assessment_id,file_name,content_type,r2_key) VALUES ('r','as','f','t','res');
        INSERT INTO assessment_submissions (id,assessment_id,user_id,attempt_no,r2_key)
            VALUES ('s1','as','u1',1,'sub1'), ('s2','as','u2',1,'sub2'), ('s3','as','u2',2,NULL);
        DELETE FROM assessment_submissions WHERE user_id='u1';
        DELETE FROM assessments WHERE id='as';
    """)
    assert {k for (k,) in db.execute("SELECT r2_key FROM pending_file_deletions")} == {"res", "sub1", "sub2"}


class TestDeleteAssessment:
    def _req(self, token=None):
        return MockRequest(method="DELETE", url="http://localhost/api/assessments/as-1", headers=_auth(token) or {})

    async def test_deletes_row_and_files(self):
        bucket = MagicMock()
        bucket.delete = AsyncMock()
        db = RecordingDB([
            make_stmt(first=_assessment_row()),  # access check
            make_stmt(),                         # delete (children go through the cascade)
            make_stmt(all_results=[MockRow(r2_key="assessments/as-1/k1")]),  # queued files
        ])
        env = make_env(db=db)
        env.MY_BUCKET = bucket
        r = await worker.api_delete_assessment(self._req(_token()), env, "as-1")
        assert r.status == 200
        assert db.sqls[1] == "DELETE FROM assessments WHERE id=?"
        db._stmts[1].bind.assert_called_once_with("as-1")
        db._stmts[1].bind.return_value.run.assert_awaited_once()
        bucket.delete.assert_awaited_once_with("assessments/as-1/k1")
        assert db.sqls[3] == "DELETE FROM pending_file_deletions WHERE r2_key=?"

    async def test_failed_delete_keeps_files(self):
        delete = make_stmt()
        delete.bind.return_value.run.side_effect = Exception("D1 down")
        env = make_env(db=MockDB([make_stmt(first=_assessment_row()), delete]))
        env.MY_BUCKET = MagicMock(delete=AsyncMock())
        r = await worker.api_delete_assessment(self._req(_token()), env, "as-1")
        assert r.status == 500
        env.MY_BUCKET.delete.assert_not_awaited()

    async def test_file_stays_queued_when_storage_fails(self):
        db = RecordingDB([make_stmt(all_results=[MockRow(r2_key="k1"), MockRow(r2_key="k2")])])
        env = make_env(db=db)
        env.MY_BUCKET = MagicMock(delete=AsyncMock(side_effect=[Exception("R2 down"), None]))
        assert await worker._delete_pending_files(env) == 1
        assert len(db.sqls) == 2  # only k2 was taken off the queue

    async def test_learner_cannot_delete(self):
        env = make_env(db=MockDB([make_stmt(first=_assessment_row())]))
        r = await worker.api_delete_assessment(self._req(_token(uid="learner", role="member")), env, "as-1")
        assert r.status == 403


class TestQuizDeleteGuard:
    async def test_quiz_attached_to_assessment_cannot_be_deleted(self):
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="quiz-1", host_id="host-1")),
            make_stmt(first=MockRow(id="as-1")),
        ]))
        req = MockRequest(method="DELETE", url="http://localhost/api/quizzes/quiz-1", headers=_auth(_token()))
        r = await worker.api_delete_quiz(req, env, "quiz-1")
        assert r.status == 409

    async def test_quiz_attached_during_delete_keeps_its_questions(self):
        delete = make_stmt()
        delete.bind.return_value.run.side_effect = Exception("FOREIGN KEY constraint failed")
        db = RecordingDB([make_stmt(first=MockRow(id="quiz-1", host_id="host-1")), make_stmt(first=None), delete])
        req = MockRequest(method="DELETE", url="http://localhost/api/quizzes/quiz-1", headers=_auth(_token()))
        r = await worker.api_delete_quiz(req, make_env(db=db), "quiz-1")
        assert r.status == 409
        assert not any("DELETE FROM quiz_questions" in sql for sql in db.sqls)


# ---------------------------------------------------------------------------
# resources
# ---------------------------------------------------------------------------

def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


class TestResourceUpload:
    @pytest.fixture
    def r2_put(self, monkeypatch):
        mock = AsyncMock()
        monkeypatch.setattr(worker, "_r2_put", mock)
        return mock

    def _req(self, payload, token=None):
        return _upload_request("/api/assessments/as-1/resources", payload, token)

    def _env(self, *stmts):
        env = make_env(db=MockDB([make_stmt(first=_assessment_row())] + list(stmts)))
        env.MY_BUCKET = MagicMock()
        return env

    async def test_uploads_pdf(self, r2_put):
        raw = b"%PDF-1.4 hello"
        env = self._env(make_stmt(first=MockRow(id="res-1")))
        r = await worker.api_upload_assessment_resource(
            self._req({"file_name": "Brief v1.pdf", "file_data": _b64(raw)}, _token()), env, "as-1"
        )
        assert r.status == 200
        assert _parse(r)["data"]["file_name"] == "Brief_v1.pdf"
        key, data, content_type = r2_put.await_args.args[1:]
        assert key.startswith("assessments/as-1/")
        assert not key.startswith("media/")
        assert data == raw and content_type == "application/pdf"

    @pytest.mark.parametrize("payload", [
        {"file_name": "run.exe", "file_data": _b64(b"MZ")},
        {"file_name": "fake.pdf", "file_data": _b64(b"not a pdf")},
        {"file_name": "a.pdf", "file_data": "!!!not-base64!!!"},
        {"file_name": "a.pdf"},
    ])
    async def test_rejects_bad_files(self, r2_put, payload):
        r = await worker.api_upload_assessment_resource(self._req(payload, _token()), self._env(), "as-1")
        assert r.status == 400
        r2_put.assert_not_awaited()

    async def test_resource_limit(self, r2_put):
        env = self._env(make_stmt(first=None))  # the conditional insert adds no row
        env.MY_BUCKET.delete = AsyncMock()
        r = await worker.api_upload_assessment_resource(
            self._req({"file_name": "a.pdf", "file_data": _b64(b"%PDF-1")}, _token()), env, "as-1"
        )
        assert r.status == 400
        env.MY_BUCKET.delete.assert_awaited_once_with(r2_put.await_args.args[1])

    @pytest.mark.parametrize("length,status", [("20000000", 413), (None, 411)])
    async def test_oversized_body_is_not_read(self, r2_put, length, status):
        req = self._req({"file_name": "a.pdf", "file_data": ""}, _token())
        req.headers.pop("Content-Length")
        if length:
            req.headers["Content-Length"] = length
        req.text = AsyncMock()
        r = await worker.api_upload_assessment_resource(req, self._env(), "as-1")
        assert r.status == status
        req.text.assert_not_awaited()

    async def test_storage_not_configured(self, r2_put):
        env = make_env(db=MockDB([make_stmt(first=_assessment_row())]))
        env.MY_BUCKET = None  # the public avatar bucket is not a fallback
        r = await worker.api_upload_assessment_resource(
            self._req({"file_name": "a.pdf", "file_data": _b64(b"%PDF-1")}, _token()), env, "as-1"
        )
        assert r.status == 500

    async def test_learner_cannot_upload(self, r2_put):
        r = await worker.api_upload_assessment_resource(
            self._req({"file_name": "a.pdf", "file_data": _b64(b"%PDF-1")}, _token(uid="learner", role="member")),
            self._env(), "as-1",
        )
        assert r.status == 403


class TestResourceDownload:
    def _req(self, token):
        return MockRequest(method="GET", url="http://localhost/api/assessments/as-1/resources/res-1", headers=_auth(token))

    async def test_enrolled_learner_can_download(self):
        bucket = MagicMock()
        bucket.get = AsyncMock(return_value=MagicMock(body=b"%PDF-1.4"))
        env = make_env(db=MockDB([
            make_stmt(first=_assessment_row()),
            make_stmt(first=MockRow(id="enr-1")),
            make_stmt(first=MockRow(id="res-1", file_name="brief.pdf", content_type="application/pdf",
                                    r2_key="assessments/as-1/res-1-brief.pdf")),
        ]))
        env.MY_BUCKET = bucket
        r = await worker.api_download_assessment_resource(self._req(_token(uid="learner", role="member")), env, "as-1", "res-1")
        assert r.status == 200
        assert 'filename="brief.pdf"' in r.headers["Content-Disposition"]
        assert r.headers["Cache-Control"] == "private, no-store"
        bucket.get.assert_awaited_once_with("assessments/as-1/res-1-brief.pdf")

    async def test_unenrolled_learner_forbidden(self):
        env = make_env(db=MockDB([make_stmt(first=_assessment_row()), make_stmt(first=None)]))
        r = await worker.api_download_assessment_resource(self._req(_token(uid="learner", role="member")), env, "as-1", "res-1")
        assert r.status == 403

    async def test_missing_file_in_storage(self):
        bucket = MagicMock()
        bucket.get = AsyncMock(return_value=None)
        env = make_env(db=MockDB([
            make_stmt(first=_assessment_row()),
            make_stmt(first=MockRow(id="res-1", file_name="a.pdf", content_type="application/pdf", r2_key="k")),
        ]))
        env.MY_BUCKET = bucket
        r = await worker.api_download_assessment_resource(self._req(_token()), env, "as-1", "res-1")
        assert r.status == 404


# ---------------------------------------------------------------------------
# routing
# ---------------------------------------------------------------------------

class TestRouting:
    @pytest.mark.parametrize("method,path", [
        ("POST", "/api/activities/act-1/assessments"),
        ("GET", "/api/activities/act-1/assessments"),
        ("GET", "/api/assessments/as-1"),
        ("PATCH", "/api/assessments/as-1"),
        ("DELETE", "/api/assessments/as-1"),
        ("POST", "/api/assessments/as-1/resources"),
        ("GET", "/api/assessments/as-1/resources/res-1"),

        # Submission and eligibility routes
        ("GET", "/api/activities/act-1/submissions"),
        ("GET", "/api/activities/act-1/eligibility"),
        ("GET", "/api/assessments/as-1/submissions/sub-1/file"),
        ("POST", "/api/assessments/as-1/submissions"),
        ("GET", "/api/assessments/as-1/submissions"),
        ("PATCH", "/api/submissions/sub-1/grade"),

        ("POST", "/api/assessments/as-1/submissions"),
        ("GET", "/api/assessments/as-1/submissions"),
        ("GET", "/api/assessments/as-1/submissions/s-1/file"),
        ("PATCH", "/api/submissions/s-1/grade"),
        ("GET", "/api/activities/act-1/submissions"),
        ("GET", "/api/activities/act-1/eligibility"),
    ])
    async def test_routes_exist_and_require_auth(self, method, path):
        req = MockRequest(
            method=method,
            url="http://localhost" + path,
            headers={},
            body="{}"
        )
        r = await worker._dispatch(req, make_env())
        assert r.status == 401

class TestSubmit:
    def _req(self, payload, token):
        return _upload_request("/api/assessments/as-1/submissions", payload, token)

    def _learner(self):
        return _token(uid="learner", role="member")

    @pytest.fixture
    def r2_put(self, monkeypatch):
        mock = AsyncMock()
        monkeypatch.setattr(worker, "_r2_put", mock)
        return mock

    def _env(self, *stmts, row=None):
        env = make_env(db=MockDB([make_stmt(first=row or _assessment_row()), make_stmt(first=MockRow(id="enr-1"))] + list(stmts)))
        env.MY_BUCKET = MagicMock()
        return env

    async def test_host_cannot_submit(self):
        env = make_env(db=MockDB([make_stmt(first=_assessment_row())]))
        r = await worker.api_submit_assessment(self._req({}, _token()), env, "as-1")
        assert r.status == 403

    async def test_assignment_submission_saved(self, r2_put):
        insert = make_stmt()
        env = self._env(make_stmt(all_results=[]), insert)
        payload = {"file_name": "essay.pdf", "file_data": _b64(b"%PDF-1.4 x")}
        r = await worker.api_submit_assessment(self._req(payload, self._learner()), env, "as-1")
        assert r.status == 200
        assert _parse(r)["data"]["status"] == "submitted"
        assert r2_put.await_args.args[1].startswith("submissions/as-1/learner/")

    async def test_wrong_file_type_rejected(self, r2_put):
        env = self._env(make_stmt(all_results=[]))
        r = await worker.api_submit_assessment(
            self._req({"file_name": "a.zip", "file_data": _b64(b"PK")}, self._learner()), env, "as-1")
        assert r.status == 400
        r2_put.assert_not_awaited()

    async def test_blocked_while_pending(self, r2_put):
        pending = MockRow(attempt_no=1, status="submitted", percent=None)
        env = self._env(make_stmt(all_results=[pending]))
        r = await worker.api_submit_assessment(
            self._req({"file_name": "a.pdf", "file_data": _b64(b"%PDF-1")}, self._learner()), env, "as-1")
        assert r.status == 400 and "waiting" in _parse(r)["error"]

    async def test_attempt_limit_enforced(self, r2_put):
        failed = MockRow(attempt_no=1, status="graded", percent=10.0)
        env = self._env(make_stmt(all_results=[failed]), row=_assessment_row(max_attempts=1))
        r = await worker.api_submit_assessment(
            self._req({"file_name": "a.pdf", "file_data": _b64(b"%PDF-1")}, self._learner()), env, "as-1")
        assert r.status == 400 and "attempts" in _parse(r)["error"]

    async def test_resubmission_after_failure_allowed(self, r2_put):
        failed = MockRow(attempt_no=1, status="graded", percent=10.0)
        env = self._env(make_stmt(all_results=[failed]), make_stmt())
        r = await worker.api_submit_assessment(
            self._req({"file_name": "a.pdf", "file_data": _b64(b"%PDF-1")}, self._learner()), env, "as-1")
        assert r.status == 200 and _parse(r)["data"]["attempt_no"] == 2

    async def test_quiz_is_auto_graded(self):
        quiz_row = _assessment_row(kind="quiz", quiz_id="quiz-1", pass_mark=50, max_score=None)
        questions = [MockRow(id="q1", correct_answer_encrypted=_enc("A")),
                     MockRow(id="q2", correct_answer_encrypted=_enc("B"))]
        env = self._env(make_stmt(all_results=[]), make_stmt(all_results=questions), make_stmt(), row=quiz_row)
        r = await worker.api_submit_assessment(
            self._req({"answers": {"q1": "a", "q2": "wrong"}}, self._learner()), env, "as-1")
        data = _parse(r)["data"]
        assert data["percent"] == 50.0 and data["passed"] is True


    async def test_late_attempt_follows_the_setting(self, r2_put):
        payload = {"file_name": "a.pdf", "file_data": _b64(b"%PDF-1")}
        past = "2020-01-01 10:00:00"
        env = self._env(make_stmt(all_results=[]), row=_assessment_row(due_at=past))
        r = await worker.api_submit_assessment(self._req(payload, self._learner()), env, "as-1")
        assert r.status == 400 and "deadline" in _parse(r)["error"]
        r2_put.assert_not_awaited()
        env = self._env(make_stmt(all_results=[]), make_stmt(), row=_assessment_row(due_at=past, allow_late=1))
        r = await worker.api_submit_assessment(self._req(payload, self._learner()), env, "as-1")
        assert r.status == 200 and _parse(r)["data"]["is_late"] is True

    async def test_unreadable_answer_key_does_not_use_an_attempt(self):
        quiz_row = _assessment_row(kind="quiz", quiz_id="quiz-1")
        questions = [MockRow(id="q1", correct_answer_encrypted=_enc("A")),
                     MockRow(id="q2", correct_answer_encrypted="v1:broken")]
        insert = make_stmt()
        env = self._env(make_stmt(all_results=[]), make_stmt(all_results=questions), insert, row=quiz_row)
        r = await worker.api_submit_assessment(self._req({"answers": {"q1": "A"}}, self._learner()), env, "as-1")
        assert r.status == 500
        insert.bind.assert_not_called()


class TestGrade:
    SUB = MockRow(id="sub-1", user_id="learner", max_score=100, kind="assignment",
                  pass_mark=60, title="Essay", activity_id="act-1", host_id="host-1")

    def _req(self, payload, token):
        return json_request("/api/submissions/sub-1/grade", payload, headers=_auth(token), method="PATCH")

    async def test_host_grades(self):
        update = make_stmt()
        env = make_env(db=MockDB([make_stmt(first=self.SUB), update, make_stmt()]))
        r = await worker.api_grade_submission(self._req({"score": 75, "feedback": "Good"}, _token()), env, "sub-1")
        assert r.status == 200 and _parse(r)["data"]["passed"] is True

    async def test_score_above_max_rejected(self):
        env = make_env(db=MockDB([make_stmt(first=self.SUB)]))
        r = await worker.api_grade_submission(self._req({"score": 101}, _token()), env, "sub-1")
        assert r.status == 400

    async def test_learner_forbidden(self):
        env = make_env(db=MockDB([make_stmt(first=self.SUB)]))
        r = await worker.api_grade_submission(self._req({"score": 1}, _token(uid="learner", role="member")), env, "sub-1")
        assert r.status == 403
    async def test_quiz_cannot_be_graded_manually(self):
        quiz = MockRow(
            id="sub-1",
            user_id="learner",
            max_score=1,
            kind="quiz",
            pass_mark=60,
            title="Q",
            activity_id="act-1",
            host_id="host-1",
        )
        env = make_env(db=MockDB([make_stmt(first=quiz)]))
        r = await worker.api_grade_submission(
            self._req({"score": 1}, _token()), env, "sub-1"
        )
        assert r.status == 400

def _a(**over):
    base = dict(id="as-1", kind="assignment", title="Essay", pass_mark=60, max_attempts=2,
                due_at=None, is_mandatory=1)
    base.update(over)
    return MockRow(**base)


def _s(status="graded", percent=None, aid="as-1"):
    return MockRow(assessment_id=aid, status=status, percent=percent)


def _elig_env(assessments=(), subs=(), enr_status="active", completion=None):
    stmts = [make_stmt(first=MockRow(id="enr-1", status=enr_status)),
             make_stmt(first=completion),
             make_stmt(all_results=list(assessments))]
    if assessments:
        stmts.append(make_stmt(all_results=list(subs)))
    return make_env(db=MockDB(stmts))


class TestEligibility:
    async def test_no_assessments_needs_completion(self):
        r = await worker.compute_eligibility(_elig_env(), "act-1", "u")
        assert r["eligible"] is False
        r = await worker.compute_eligibility(_elig_env(completion=MockRow(id="c")), "act-1", "u")
        assert r["eligible"] is True

    async def test_not_started_blocks(self):
        r = await worker.compute_eligibility(_elig_env([_a()]), "act-1", "u")
        assert not r["eligible"] and r["assessments"][0]["state"] == "not_started"

    async def test_pending_grade_blocks(self):
        r = await worker.compute_eligibility(_elig_env([_a()], [_s("submitted")]), "act-1", "u")
        assert not r["eligible"] and r["assessments"][0]["state"] == "pending"

    async def test_failed_with_retake_available(self):
        r = await worker.compute_eligibility(_elig_env([_a()], [_s(percent=30.0)]), "act-1", "u")
        item = r["assessments"][0]
        assert not r["eligible"] and item["state"] == "failed" and item["attempts_left"] == 1

    async def test_failed_with_no_attempts_left(self):
        subs = [_s(percent=30.0), _s(percent=40.0)]
        r = await worker.compute_eligibility(_elig_env([_a()], subs), "act-1", "u")
        assert not r["eligible"] and "no attempts" in r["blockers"][0]

    async def test_retake_pass_makes_eligible(self):
        subs = [_s(percent=30.0), _s(percent=85.0)]
        r = await worker.compute_eligibility(_elig_env([_a()], subs), "act-1", "u")
        assert r["eligible"] is True

    async def test_optional_failure_does_not_block(self):
        rows = [_a(), _a(id="as-2", is_mandatory=0)]
        subs = [_s(percent=90.0), _s(percent=5.0, aid="as-2")]
        r = await worker.compute_eligibility(_elig_env(rows, subs), "act-1", "u")
        assert r["eligible"] is True

    async def test_not_enrolled(self):
        env = make_env(db=MockDB([make_stmt(first=None), make_stmt(first=None), make_stmt(all_results=[])]))
        r = await worker.compute_eligibility(env, "act-1", "u")
        assert r["eligible"] is False and r["blockers"][0].startswith("Not enrolled")


class TestEligibilityEndpoint:
    async def _get(self, uid, *stmts):
        env = make_env(db=MockDB([make_stmt(first=ACT), *stmts]))
        req = MockRequest(method="GET", url="http://localhost/api/activities/act-1/eligibility",
                          headers=_auth(_token(uid=uid, role="member")))
        r = await worker.api_activity_eligibility(req, env, "act-1")
        assert r.status == 200
        return _parse(r)["eligibility"]

    async def test_outsider_gets_no_assessment_details(self):
        e = await self._get("outsider", make_stmt(first=None), make_stmt(first=None),
                            make_stmt(all_results=[_a()]), make_stmt(all_results=[]))
        assert e["assessments"] == [] and e["blockers"] == ["Not enrolled in this activity"]

    async def test_issued_certificate_is_reported_when_requirements_change(self):
        e = await self._get("learner", make_stmt(first=MockRow(id="enr-1", status="completed")), make_stmt(first=None),
                            make_stmt(all_results=[_a()]), make_stmt(all_results=[]), make_stmt(first=MockRow(id="c-1")))
        assert e["eligible"] is False and e["certificate_issued"] is True


class TestCertificateGate:
    async def test_certificate_refused_when_not_eligible(self):
        enrollment = MockRow(id="enr-1", user_id="learner", host_id="host-1", status="active", activity_id="act-1")
        env = make_env(db=MockDB([
            make_stmt(first=enrollment),                                   # enrollment by id
            make_stmt(first=None),                                         # existing certificate
            make_stmt(first=MockRow(id="enr-1", status="active")),         # eligibility: enrollment
            make_stmt(first=None),                                         # eligibility: completion
            make_stmt(all_results=[_a()]),                                 # eligibility: assessments
            make_stmt(all_results=[_s(percent=20.0)]),                     # eligibility: submissions
        ]))
        req = MockRequest(method="POST", url="http://localhost/api/certificates/generate/enr-1",
                          headers=_auth(_token(uid="learner", role="member")))
        r = await worker.api_generate_certificate(req, env, "enr-1")
        assert r.status == 400 and _parse(r)["code"] == "not_eligible"