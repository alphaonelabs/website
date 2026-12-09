"""Tests for the course assessment builder."""

import base64
import json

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


def _parse(resp):
    return json.loads(resp.body)


class RecordingDB(MockDB):
    def __init__(self, stmts=None):
        super().__init__(stmts)
        self.sqls = []
        self.prepared = []   # (sql, statement) so tests can check what actually ran

    def prepare(self, sql):
        self.sqls.append(sql)
        stmt = super().prepare(sql)
        self.prepared.append((sql, stmt))
        return stmt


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
        env = make_env(db=MockDB([make_stmt(first=row), make_stmt(first=MockRow(cnt=0))]))
        r = await worker.api_update_assessment(self._req({"status": "published"}, _token()), env, "as-1")
        assert r.status == 400
        assert "question" in _parse(r)["error"]


class TestDeleteAssessment:
    def _req(self, token=None):
        return MockRequest(method="DELETE", url="http://localhost/api/assessments/as-1", headers=_auth(token) or {})

    async def test_deletes_row_and_files(self):
        bucket = MagicMock()
        bucket.delete = AsyncMock()
        stmts = [
            make_stmt(first=_assessment_row()),
            make_stmt(all_results=[MockRow(r2_key="assessments/as-1/k1")]),
            make_stmt(all_results=[]),
            make_stmt(), make_stmt(), make_stmt(),
        ]
        db = RecordingDB(stmts)
        db.batch = AsyncMock()
        env = make_env(db=db)
        env.ASSESSMENT_BUCKET = bucket
        r = await worker.api_delete_assessment(self._req(_token()), env, "as-1")
        assert r.status == 200
        db.batch.assert_awaited_once()
        assert len(db.batch.await_args.args[0]) == 3
        idx = next(i for i, s in enumerate(db.sqls) if s.startswith("DELETE FROM assessments WHERE id=?"))
        stmts[idx].bind.assert_called_with("as-1")
        bucket.delete.assert_awaited_once_with("assessments/as-1/k1")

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
        return json_request("/api/assessments/as-1/resources", payload, headers=_auth(token))

    def _env(self, *stmts):
        env = make_env(db=MockDB([make_stmt(first=_assessment_row())] + list(stmts)))
        env.ASSESSMENT_BUCKET = MagicMock()
        return env

    async def test_uploads_pdf(self, r2_put):
        raw = b"%PDF-1.4 hello"
        env = self._env(make_stmt(first=MockRow(cnt=0)), make_stmt())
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
        env = self._env(make_stmt(first=MockRow(cnt=10)))
        r = await worker.api_upload_assessment_resource(
            self._req({"file_name": "a.pdf", "file_data": _b64(b"%PDF-1")}, _token()), env, "as-1"
        )
        assert r.status == 400

    async def test_storage_not_configured(self, r2_put):
        env = make_env(db=MockDB([make_stmt(first=_assessment_row())]))
        env.ASSESSMENT_BUCKET = None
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
        env.ASSESSMENT_BUCKET = bucket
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
        env.ASSESSMENT_BUCKET = bucket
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

        ("GET", "/api/instructor/overview"),
        ("GET", "/api/activities/act-1/assessment-stats"),
        ("GET", "/api/assessments/as-1/analytics"),
        ("GET", "/api/assessments/as-1/roster"),
        ("GET", "/api/assessments/as-1/export.csv"),
        ("GET", "/api/activities/act-1/export.csv"),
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
        return json_request("/api/assessments/as-1/submissions", payload, headers=_auth(token))

    def _learner(self):
        return _token(uid="learner", role="member")

    @pytest.fixture
    def r2_put(self, monkeypatch):
        mock = AsyncMock()
        monkeypatch.setattr(worker, "_r2_put", mock)
        return mock

    def _env(self, *stmts, row=None):
        env = make_env(db=MockDB([make_stmt(first=row or _assessment_row()), make_stmt(first=MockRow(id="enr-1"))] + list(stmts)))
        env.ASSESSMENT_BUCKET = MagicMock()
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

    async def test_returned_submission_does_not_use_an_attempt(self, r2_put):
        returned = MockRow(attempt_no=1, status="returned", percent=None)
        env = self._env(
            make_stmt(all_results=[returned]),
            make_stmt(),
            row=_assessment_row(max_attempts=1),
        )
        r = await worker.api_submit_assessment(
            self._req(
                {"file_name": "a.pdf", "file_data": _b64(b"%PDF-1")},
                self._learner(),
            ),
            env,
            "as-1",
        )
        assert r.status == 200 and _parse(r)["data"]["attempt_no"] == 2

class TestGrade:
    SUB = MockRow(
        id="sub-1",
        user_id="learner",
        assessment_id="as-1",
        status="submitted",
        percent=None,
        max_score=100,
        kind="assignment",
        pass_mark=60,
        title="Essay",
        activity_id="act-1",
        host_id="host-1",
    )

    def _req(self, payload, token):
        return json_request(
            "/api/submissions/sub-1/grade",
            payload,
            headers=_auth(token),
            method="PATCH",
        )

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

    async def test_returned_blocks_and_asks_for_revision(self):
        r = await worker.compute_eligibility(
            _elig_env([_a()], [_s("returned")]),
            "act-1",
            "u",
        )
        assert not r["eligible"] and r["assessments"][0]["state"] == "returned"
        assert "Revise" in r["blockers"][0]


class TestCertificateGate:
    async def test_insert_refused_when_mandatory_pass_disappears(self):
        enrollment = MockRow(id="enr-1", user_id="learner", host_id="host-1", status="active", activity_id="act-1")
        insert = make_stmt()
        insert.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 0}))
        db = RecordingDB([
            make_stmt(first=enrollment),
            make_stmt(first=None),
            make_stmt(first=MockRow(id="enr-1", status="active")),
            make_stmt(first=MockRow(id="c")),
            make_stmt(all_results=[]),
            insert,
        ])
        req = MockRequest(method="POST", url="http://localhost/api/certificates/generate/enr-1",
                          headers=_auth(_token(uid="learner", role="member")))
        r = await worker.api_generate_certificate(req, make_env(db=db), "enr-1")
        assert r.status == 409 and _parse(r)["code"] == "not_eligible"
        assert not any(s.startswith("UPDATE enrollments") for s in db.sqls)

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

def _sub_row(**over):
    base = dict(
        id="sub-1", user_id="learner", assessment_id="as-1",
        status="submitted", percent=None, graded_at=None,
        max_score=100, kind="assignment", pass_mark=60,
        title="Essay", activity_id="act-1", host_id="host-1"
    )
    base.update(over)
    return MockRow(**base) 


def _notified(db):
    return any("INSERT INTO notifications" in sql and stmt.bind.return_value.run.await_count > 0
               for sql, stmt in db.prepared)


def _st(status, percent=None, attempt=1):
    return MockRow(status=status, percent=percent, attempt_no=attempt)


class TestStudentState:
    def test_states(self):
        f = worker._student_state
        assert f([], 60) == "not_started"
        assert f([_st("submitted")], 60) == "pending"
        assert f([_st("graded", 80.0)], 60) == "passed"
        assert f([_st("graded", 20.0)], 60) == "failed"
        assert f([_st("graded", 20.0), _st("returned", None, 2)], 60) == "returned"
        assert f([_st("returned"), _st("submitted", None, 2)], 60) == "pending"


class TestGradeLifecycle:
    def _req(self, payload):
        return json_request("/api/submissions/sub-1/grade", payload, headers=_auth(_token()), method="PATCH")

    async def _run(self, payload, **over):
        db = RecordingDB([make_stmt(first=_sub_row(**over))])
        r = await worker.api_grade_submission(self._req(payload), make_env(db=db), "sub-1")
        return r, db

    async def test_first_grade_notifies(self):
        r, db = await self._run({"score": 80, "feedback": "Nice"})
        assert _parse(r)["data"]["notification"] == "sent" and _notified(db)

    async def test_conflict_returns_409_and_does_not_notify(self):
        upd = make_stmt()
        upd.bind.return_value.run = AsyncMock(
            return_value=MockRow(meta={"changes": 0})
        )
        db = RecordingDB([make_stmt(first=_sub_row()), upd])
        r = await worker.api_grade_submission(
            self._req({"score": 80}),
            make_env(db=db),
            "sub-1"
        )
        assert r.status == 409 and not _notified(db)

    async def test_notification_skipped_by_preference_is_reported(self):
        pref = make_stmt(
            first=MockRow(
                enrollment_notify=1,
                session_notify=1,
                system_notify=0
            )
        )
        db = RecordingDB([
            make_stmt(first=_sub_row()),
            make_stmt(),
            pref
        ])

        r = await worker.api_grade_submission(
            self._req({"score": 80}),
            make_env(db=db),
            "sub-1"
        )

        assert (
            r.status == 200
            and _parse(r)["data"]["notification"] == "not_sent"
            and not _notified(db)
        )

    async def test_outcome_flip_notifies(self):
        r, db = await self._run(
            {"score": 90},
            status="graded",
            percent=40.0,
            graded_at="2030-01-01 10:00:00"
        )
        assert _parse(r)["data"]["notification"] == "sent" and _notified(db)

    async def test_return_requires_feedback(self):
        r, db = await self._run({"action": "return"})
        assert r.status == 400 and not _notified(db)

    async def test_return_notifies_and_sets_status(self):
        r, db = await self._run({"action": "return", "feedback": "Fix section 2"})
        assert r.status == 200 and _parse(r)["data"]["status"] == "returned" and _notified(db)
        assert any("status='returned'" in sql for sql in db.sqls)

    async def test_returned_submission_cannot_be_graded(self):
        r, _ = await self._run({"score": 50}, status="returned")
        assert r.status == 400

    async def test_unknown_action_rejected(self):
        r, _ = await self._run({"action": "delete"})
        assert r.status == 400

    async def test_regrade_with_same_outcome_does_not_notify(self):
        r, db = await self._run(
            {"score": 90},
            status="graded", percent=80.0, graded_at="2030-01-01 10:00:00",
        )
        assert r.status == 200
        assert _parse(r)["data"]["notification"] == "not_needed"
        assert not _notified(db)

class TestAnalytics:
    async def test_stats_counts(self):
        a = MockRow(id="as-1", pass_mark=60)
        enrolled = [MockRow(user_id=u) for u in ("u1", "u2", "u3", "u4", "u5")]
        mk = lambda uid, status, pct=None, late=0: MockRow(
            assessment_id="as-1", user_id=uid, attempt_no=1, status=status, percent=pct, is_late=late)
        subs = [mk("u1", "graded", 80.0), mk("u2", "graded", 20.0, 1), mk("u3", "submitted"), mk("u9", "graded", 90.0)]
        env = make_env(db=MockDB([make_stmt(all_results=enrolled), make_stmt(all_results=subs)]))
        s = (await worker._stats_for_activity(env, "act-1", "host-1", [a]))["as-1"]
        assert s["enrolled"] == 5 and s["submitted_students"] == 3 and s["not_submitted"] == 2
        assert s["awaiting_grading"] == 1 and s["graded"] == 2 and s["late"] == 1
        assert s["passed"] == 1 and s["failed"] == 1 and s["in_review"] == 1   # u9 is not enrolled: ignored

    async def test_overview_requires_auth(self):
        req = MockRequest(method="GET", url="http://localhost/api/instructor/overview", headers={})
        assert (await worker.api_instructor_overview(req, make_env())).status == 401

    async def test_roster_forbidden_for_learner(self):
        env = make_env(db=MockDB([make_stmt(first=_assessment_row())]))
        req = MockRequest(method="GET", url="http://localhost/api/assessments/as-1/roster",
                          headers=_auth(_token(uid="learner", role="member")))
        assert (await worker.api_assessment_roster(req, env, "as-1")).status == 403

    async def test_roster_filters_by_state(self):
        enrolled = [MockRow(user_id="u1", name_enc=_enc("Ada")), MockRow(user_id="u2", name_enc=_enc("Bob"))]
        subs = [MockRow(id="s1", user_id="u1", attempt_no=1, status="submitted", score=None, max_score=100,
                        percent=None, is_late=1, submitted_at="2030-01-01 10:00:00", graded_at=None)]
        env = make_env(db=MockDB([make_stmt(first=_assessment_row()), make_stmt(all_results=enrolled),
                                  make_stmt(all_results=subs)]))
        req = MockRequest(method="GET", url="http://localhost/api/assessments/as-1/roster?state=pending",
                          headers=_auth(_token()))
        data = _parse(await worker.api_assessment_roster(req, env, "as-1"))
        assert data["pagination"]["total"] == 1 and data["students"][0]["learner_name"] == "Ada"
        assert data["students"][0]["is_late"] is True

class TestCsvExport:
    def test_cell_escaping(self):
        c = worker._csv_cell
        assert c("=cmd|' /C calc'!A0").startswith("'=")
        assert c("+1") == "'+1" and c("@SUM(A1)") == "'@SUM(A1)"
        assert c("a,b") == '"a,b"'
        assert c('say "hi"') == '"say ""hi"""'
        assert c(5) == "5" and c(-3) == "-3" and c(80.0) == "80.0"
        assert c(None) == "" and c(True) == "Yes" and c(False) == "No"

    def _req(self, path, token):
        return MockRequest(method="GET", url="http://localhost" + path, headers=_auth(token))

    async def test_assessment_export(self):
        enrolled = [MockRow(user_id="u1", name_enc=_enc("Ada")), MockRow(user_id="u2", name_enc=_enc("=1+1"))]
        subs = [MockRow(id="s1", user_id="u1", attempt_no=1, status="graded", score=80, max_score=100,
                        percent=80.0, is_late=0, submitted_at="2030-01-01 10:00:00", graded_at="2030-01-02 09:00:00")]
        env = make_env(db=MockDB([make_stmt(first=_assessment_row()), make_stmt(all_results=enrolled),
                                  make_stmt(all_results=subs)]))
        r = await worker.api_export_assessment_csv(
            self._req("/api/assessments/as-1/export.csv", _token()), env, "as-1")
        assert r.status == 200
        assert r.headers["Content-Type"].startswith("text/csv")
        assert ".csv" in r.headers["Content-Disposition"]
        assert r.body.startswith("\ufeffLearner,Status")
        assert "Ada,Passed,1,graded,80,100,80.0,No,No," in r.body
        assert "'=1+1" in r.body                      # formula neutralised
        assert "Not submitted" in r.body

    async def test_assessment_export_forbidden_for_learner(self):
        env = make_env(db=MockDB([make_stmt(first=_assessment_row())]))
        r = await worker.api_export_assessment_csv(
            self._req("/api/assessments/as-1/export.csv", _token(uid="learner", role="member")), env, "as-1")
        assert r.status == 403

    async def test_activity_gradebook(self):
        assessments = [MockRow(id="as-1", title="Essay", is_mandatory=1, pass_mark=60)]
        enrolled = [MockRow(user_id="u1", name_enc=_enc("Ada"))]
        subs = [MockRow(assessment_id="as-1", user_id="u1", attempt_no=1, status="graded", percent=80.0)]
        env = make_env(db=MockDB([make_stmt(first=ACT), make_stmt(all_results=assessments),
                                  make_stmt(all_results=enrolled), make_stmt(all_results=subs)]))
        r = await worker.api_export_activity_csv(
            self._req("/api/activities/act-1/export.csv", _token()), env, "act-1")
        assert r.status == 200
        assert "Essay (status),Essay (best %)" in r.body
        assert "Ada,Passed,80.0,1,1,Yes" in r.body

    async def test_activity_gradebook_needs_published_assessments(self):
        env = make_env(db=MockDB([make_stmt(first=ACT), make_stmt(all_results=[])]))
        r = await worker.api_export_activity_csv(
            self._req("/api/activities/act-1/export.csv", _token()), env, "act-1")
        assert r.status == 400

    async def test_gradebook_applies_filters(self):
        db = RecordingDB([make_stmt(first=ACT),
                          make_stmt(all_results=[MockRow(id="as-1", title="Essay", is_mandatory=1, pass_mark=60)]),
                          make_stmt(all_results=[]), make_stmt(all_results=[])])
        req = MockRequest(method="GET", url="http://localhost/api/activities/act-1/export.csv?kind=assignment&q=ess",
                          headers=_auth(_token()))
        r = await worker.api_export_activity_csv(req, make_env(db=db), "act-1")
        assert r.status == 200 and "a.kind=?" in db.sqls[1] and "LIKE" in db.sqls[1]

    async def test_gradebook_refuses_truncated_data(self, monkeypatch):
        monkeypatch.setattr(worker, "_EXPORT_MAX_LEARNERS", 1)
        enrolled = [MockRow(user_id="u1", name_enc=_enc("Ada")), MockRow(user_id="u2", name_enc=_enc("Bob"))]
        env = make_env(db=MockDB([make_stmt(first=ACT),
                                  make_stmt(all_results=[MockRow(id="as-1", title="E", is_mandatory=1, pass_mark=60)]),
                                  make_stmt(all_results=enrolled), make_stmt(all_results=[])]))
        r = await worker.api_export_activity_csv(
            MockRequest(method="GET", url="http://localhost/api/activities/act-1/export.csv", headers=_auth(_token())),
            env, "act-1")
        assert r.status == 400 and "too large" in _parse(r)["error"]