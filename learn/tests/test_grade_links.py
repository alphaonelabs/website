"""
Unit and integration tests for Grade Links (homework/assignment URL submission
and instructor grading).

Covers:
- POST /api/activities/:id/grade-links (student submission, validation, host notification)
- PATCH /api/grade-links/:id/grade (instructor grading, feedback encryption, student notification, permission blocks)
- GET /api/grade-links & GET /api/activities/:id/grade-links & GET /api/grade-links/:id
- DELETE /api/grade-links/:id
- Worker dispatcher routing for grade-links API and /grade-links page
"""

import json
from unittest.mock import AsyncMock

from tests.helpers import (
    load_worker,
    MockRequest,
    MockRow,
    MockDB,
    make_env,
    make_stmt,
    json_request,
    set_static_content,
    make_init_db_stmts,
)

worker = load_worker()

JWT_SECRET = "test-jwt-secret"
ENC_KEY = "test-encryption-key"


def _parse(resp):
    return json.loads(resp.body)


def _token(uid="student-1", username="alice", role="member"):
    return worker.create_token(uid, username, role, JWT_SECRET)


def _auth(token):
    return {"Authorization": f"Bearer {token}"} if token else {}


# ---------------------------------------------------------------------------
# Student Link Submission
# ---------------------------------------------------------------------------

class TestSubmitGradeLink:
    async def test_submit_without_auth_returns_401(self):
        req = json_request(
            "/api/activities/act-1/grade-links",
            {"title": "Repo", "submission_url": "https://github.com/user/repo"},
        )
        r = await worker.api_submit_grade_link(req, make_env(), "act-1")
        assert r.status == 401

    async def test_submit_missing_activity_returns_404(self):
        tok = _token(uid="student-1")
        req = json_request(
            "/api/activities/missing/grade-links",
            {"title": "Repo", "submission_url": "https://github.com/user/repo"},
            headers=_auth(tok),
        )
        env = make_env(db=MockDB([make_stmt(first=None)]))
        r = await worker.api_submit_grade_link(req, env, "missing")
        assert r.status == 404

    async def test_submit_missing_title_returns_400(self):
        tok = _token(uid="student-1")
        act = MockRow(id="act-1", title="Web Dev", host_id="host-1")
        req = json_request(
            "/api/activities/act-1/grade-links",
            {"title": "   ", "submission_url": "https://github.com/user/repo"},
            headers=_auth(tok),
        )
        env = make_env(db=MockDB([make_stmt(first=act)]))
        r = await worker.api_submit_grade_link(req, env, "act-1")
        assert r.status == 400
        assert "title" in _parse(r)["error"].lower()

    async def test_submit_invalid_url_schemes_rejected(self):
        tok = _token(uid="student-1")
        act = MockRow(id="act-1", title="Web Dev", host_id="host-1")
        for bad_url in (
            "",
            "javascript:alert(1)",
            "ftp://example.com/file",
            "not-a-url",
            "https://example.com/has space",
            "https://@",
            "https://:443/path",
        ):
            req = json_request(
                "/api/activities/act-1/grade-links",
                {"title": "Assignment 1", "submission_url": bad_url},
                headers=_auth(tok),
            )
            env = make_env(db=MockDB([make_stmt(first=act)]))
            r = await worker.api_submit_grade_link(req, env, "act-1")
            assert r.status == 400, f"Expected 400 for URL {bad_url!r}"

    async def test_student_submit_valid_github_link_succeeds_and_notifies_host(self):
        tok = _token(uid="student-1", username="alice")
        act = MockRow(id="act-1", title="Web Dev", host_id="host-1")
        stmt_act = make_stmt(first=act)
        stmt_insert = make_stmt()
        stmt_pref = make_stmt(first=None)
        stmt_notif = make_stmt()
        env = make_env(db=MockDB([stmt_act, stmt_insert, stmt_pref, stmt_notif]))

        req = json_request(
            "/api/activities/act-1/grade-links",
            {
                "title": "Week 3 GitHub Repo",
                "submission_url": "https://github.com/alice/week3-api",
            },
            headers=_auth(tok),
        )
        r = await worker.api_submit_grade_link(req, env, "act-1")
        assert r.status == 200
        data = _parse(r)
        assert data["success"] is True
        sub = data["data"]
        assert sub["activity_id"] == "act-1"
        assert sub["user_id"] == "student-1"
        assert sub["title"] == "Week 3 GitHub Repo"
        assert sub["submission_url"] == "https://github.com/alice/week3-api"
        assert sub["status"] == "submitted"
        assert sub["grade"] is None

        assert stmt_insert.bind.return_value.run.called
        assert stmt_notif.bind.return_value.run.called
        assert stmt_notif.bind.call_args[0][1] == "host-1"

    async def test_submit_retries_after_init_db_on_missing_table(self):
        tok = _token(uid="student-1")
        act = MockRow(id="act-1", title="Web Dev", host_id="student-1")
        stmt_act = make_stmt(first=act)
        stmt_fail = make_stmt()
        stmt_fail.bind.return_value.run = AsyncMock(
            side_effect=Exception("no such table: grade_links")
        )
        init_stmts = await make_init_db_stmts(worker)
        stmt_retry_ok = make_stmt()
        env = make_env(db=MockDB([stmt_act, stmt_fail, *init_stmts, stmt_retry_ok]))

        req = json_request(
            "/api/activities/act-1/grade-links",
            {
                "title": "Figma Prototype",
                "submission_url": "https://www.figma.com/file/abc123/Design",
            },
            headers=_auth(tok),
        )
        r = await worker.api_submit_grade_link(req, env, "act-1")
        assert r.status == 200
        assert stmt_retry_ok.bind.return_value.run.called


# ---------------------------------------------------------------------------
# Instructor Grading & Permission Blocks
# ---------------------------------------------------------------------------

class TestGradeLinkReview:
    async def test_grade_without_auth_returns_401(self):
        req = json_request(
            "/api/grade-links/gl-1/grade",
            {"grade": "95", "feedback": "Nice work"},
            method="PATCH",
        )
        r = await worker.api_grade_link(req, make_env(), "gl-1")
        assert r.status == 401

    async def test_grade_missing_link_returns_404(self):
        tok = _token(uid="host-1", role="host")
        req = json_request(
            "/api/grade-links/missing/grade",
            {"grade": "95", "feedback": "Nice work"},
            headers=_auth(tok),
            method="PATCH",
        )
        env = make_env(db=MockDB([make_stmt(first=None)]))
        r = await worker.api_grade_link(req, env, "missing")
        assert r.status == 404

    async def test_student_blocked_from_grading_returns_403(self):
        tok = _token(uid="student-1", username="alice", role="member")
        link_row = MockRow(
            id="gl-1",
            activity_id="act-1",
            user_id="student-1",
            title="Week 3 GitHub Repo",
            submission_url="https://github.com/alice/week3-api",
            grade=None,
            feedback_encrypted="",
            status="submitted",
            created_at="2026-12-07 10:00:00",
            activity_title="Web Dev",
            host_id="host-1",
        )
        stmt_link = make_stmt(first=link_row)
        stmt_enr = make_stmt(first=None)  # not an instructor enrollment
        env = make_env(db=MockDB([stmt_link, stmt_enr]))

        req = json_request(
            "/api/grade-links/gl-1/grade",
            {"grade": "100", "feedback": "Self grading attempt"},
            headers=_auth(tok),
            method="PATCH",
        )
        r = await worker.api_grade_link(req, env, "gl-1")
        assert r.status == 403
        assert "Forbidden" in _parse(r)["error"]

    async def test_other_member_blocked_from_grading_returns_403(self):
        tok = _token(uid="student-2", username="bob", role="member")
        link_row = MockRow(
            id="gl-1",
            activity_id="act-1",
            user_id="student-1",
            title="Week 3 GitHub Repo",
            submission_url="https://github.com/alice/week3-api",
            grade=None,
            feedback_encrypted="",
            status="submitted",
            created_at="2026-12-07 10:00:00",
            activity_title="Web Dev",
            host_id="host-1",
        )
        env = make_env(db=MockDB([make_stmt(first=link_row), make_stmt(first=None)]))

        req = json_request(
            "/api/grade-links/gl-1/grade",
            {"grade": "80"},
            headers=_auth(tok),
            method="PATCH",
        )
        r = await worker.api_grade_link(req, env, "gl-1")
        assert r.status == 403

    async def test_host_grades_submission_encrypts_feedback_and_notifies_student(self):
        tok = _token(uid="host-1", username="prof", role="host")
        link_row = MockRow(
            id="gl-1",
            activity_id="act-1",
            user_id="student-1",
            title="Week 3 GitHub Repo",
            submission_url="https://github.com/alice/week3-api",
            grade=None,
            feedback_encrypted="",
            status="submitted",
            created_at="2026-12-07 10:00:00",
            activity_title="Web Dev",
            host_id="host-1",
        )
        stmt_link = make_stmt(first=link_row)
        stmt_update = make_stmt()
        stmt_pref = make_stmt(first=None)
        stmt_notif = make_stmt()
        env = make_env(db=MockDB([stmt_link, stmt_update, stmt_pref, stmt_notif]))

        req = json_request(
            "/api/grade-links/gl-1/grade",
            {"grade": "96/100", "feedback": "Clean architecture and solid tests.", "status": "graded"},
            headers=_auth(tok),
            method="PATCH",
        )
        r = await worker.api_grade_link(req, env, "gl-1")
        assert r.status == 200
        body = _parse(r)
        assert body["success"] is True
        assert body["data"]["grade"] == "96/100"
        assert body["data"]["feedback"] == "Clean architecture and solid tests."
        assert body["data"]["status"] == "graded"

        # Verify feedback stored encrypted in DB UPDATE
        update_args = stmt_update.bind.call_args[0]
        assert update_args[0] == "96/100"
        assert update_args[1].startswith("v1:")
        assert update_args[1] != "Clean architecture and solid tests."
        assert await worker.decrypt_aes(update_args[1], ENC_KEY) == "Clean architecture and solid tests."
        assert update_args[2] == "graded"
        assert update_args[3] == "host-1"
        assert update_args[4] == "gl-1"

        # Verify student received notification with grade & feedback
        assert stmt_notif.bind.return_value.run.called
        notif_args = stmt_notif.bind.call_args[0]
        assert notif_args[1] == "student-1"
        assert notif_args[2] == "success"
        notif_title = await worker.decrypt_aes(notif_args[3], ENC_KEY)
        notif_msg = await worker.decrypt_aes(notif_args[4], ENC_KEY)
        assert "Week 3 GitHub Repo" in notif_title
        assert "96/100" in notif_msg
        assert "Clean architecture" in notif_msg
        assert notif_args[5] == "gl-1"

    async def test_enrolled_instructor_can_grade_submission(self):
        tok = _token(uid="ta-1", username="ta_bob", role="member")
        link_row = MockRow(
            id="gl-1",
            activity_id="act-1",
            user_id="student-1",
            title="Figma Mockup",
            submission_url="https://www.figma.com/file/xyz/UI",
            grade=None,
            feedback_encrypted="",
            status="submitted",
            created_at="2026-12-07 10:00:00",
            activity_title="UI Design",
            host_id="host-1",
        )
        stmt_link = make_stmt(first=link_row)
        stmt_enr = make_stmt(first=MockRow(role="instructor"))
        stmt_update = make_stmt()
        stmt_pref = make_stmt(first=None)
        stmt_notif = make_stmt()
        env = make_env(db=MockDB([stmt_link, stmt_enr, stmt_update, stmt_pref, stmt_notif]))

        req = json_request(
            "/api/grade-links/gl-1/grade",
            {"grade": "0", "feedback": "Resubmit with prototype links.", "status": "returned"},
            headers=_auth(tok),
            method="PATCH",
        )
        r = await worker.api_grade_link(req, env, "gl-1")
        assert r.status == 200
        body = _parse(r)
        assert body["data"]["grade"] == "0"
        assert body["data"]["status"] == "returned"

    async def test_missing_grade_and_invalid_status_return_400(self):
        tok = _token(uid="host-1", role="host")
        link_row = MockRow(
            id="gl-1",
            activity_id="act-1",
            user_id="student-1",
            title="HW 1",
            submission_url="https://github.com/alice/hw1",
            grade=None,
            feedback_encrypted="",
            status="submitted",
            created_at="2026-12-07 10:00:00",
            activity_title="CS101",
            host_id="host-1",
        )
        req_missing = json_request(
            "/api/grade-links/gl-1/grade",
            {"grade": "   ", "feedback": "Missing score"},
            headers=_auth(tok),
            method="PATCH",
        )
        r1 = await worker.api_grade_link(req_missing, make_env(db=MockDB([make_stmt(first=link_row)])), "gl-1")
        assert r1.status == 400

        req_bad_status = json_request(
            "/api/grade-links/gl-1/grade",
            {"grade": "A", "status": "hacked"},
            headers=_auth(tok),
            method="PATCH",
        )
        r2 = await worker.api_grade_link(req_bad_status, make_env(db=MockDB([make_stmt(first=link_row)])), "gl-1")
        assert r2.status == 400

    async def test_grade_returns_404_and_skips_notification_when_zero_rows_updated(self):
        tok = _token(uid="host-1", role="host")
        link_row = MockRow(
            id="gl-1",
            activity_id="act-1",
            user_id="student-1",
            title="HW 1",
            submission_url="https://github.com/alice/hw1",
            grade=None,
            feedback_encrypted="",
            status="submitted",
            created_at="2026-12-07 10:00:00",
            activity_title="CS101",
            host_id="host-1",
        )
        stmt_update = make_stmt()
        stmt_update.bind.return_value.run = AsyncMock(
            return_value=MockRow(meta={"changes": 0})
        )
        stmt_notif = make_stmt()
        env = make_env(db=MockDB([make_stmt(first=link_row), stmt_update, stmt_notif]))

        req = json_request(
            "/api/grade-links/gl-1/grade",
            {"grade": "95", "feedback": "Well done"},
            headers=_auth(tok),
            method="PATCH",
        )
        r = await worker.api_grade_link(req, env, "gl-1")
        assert r.status == 404
        assert not stmt_notif.bind.return_value.run.called


# ---------------------------------------------------------------------------
# Listing, Detail, Deletion & Dispatcher Routing
# ---------------------------------------------------------------------------

class TestGradeLinksListingAndRouting:
    async def test_list_grade_links_requires_auth(self):
        req = MockRequest(method="GET", url="http://localhost/api/grade-links")
        r = await worker.api_list_grade_links(req, make_env())
        assert r.status == 401

    async def test_list_grade_links_decrypts_feedback_and_student_name(self):
        tok = _token(uid="host-1", role="host")
        enc_fb = await worker.encrypt_aes("Great repo structure!", ENC_KEY)
        enc_name = await worker.encrypt_aes("Alice Student", ENC_KEY)
        enc_user = await worker.encrypt_aes("alice", ENC_KEY)
        row = MockRow(
            id="gl-1",
            activity_id="act-1",
            activity_title="Web Dev",
            host_id="host-1",
            user_id="student-1",
            student_name_enc=enc_name,
            student_username_enc=enc_user,
            title="Final Project",
            submission_url="https://github.com/alice/final",
            grade="98",
            feedback_encrypted=enc_fb,
            status="graded",
            graded_by="host-1",
            graded_at="2026-12-07 12:00:00",
            created_at="2026-12-07 10:00:00",
            updated_at="2026-12-07 12:00:00",
            is_instructor_flag=1,
        )
        env = make_env(db=MockDB([make_stmt(all_results=[row])]))
        req = MockRequest(method="GET", url="http://localhost/api/grade-links", headers=_auth(tok))
        r = await worker.api_list_grade_links(req, env)
        assert r.status == 200
        items = _parse(r)["grade_links"]
        assert len(items) == 1
        assert items[0]["feedback"] == "Great repo structure!"
        assert items[0]["student_name"] == "Alice Student"
        assert items[0]["is_instructor"] is True

    async def test_get_grade_link_forbidden_for_unrelated_student(self):
        tok = _token(uid="student-2", role="member")
        row = MockRow(
            id="gl-1",
            activity_id="act-1",
            activity_title="Web Dev",
            host_id="host-1",
            user_id="student-1",
            title="Final Project",
            submission_url="https://github.com/alice/final",
            grade=None,
            feedback_encrypted="",
            status="submitted",
        )
        env = make_env(db=MockDB([make_stmt(first=row), make_stmt(first=None)]))
        req = MockRequest(method="GET", url="http://localhost/api/grade-links/gl-1", headers=_auth(tok))
        r = await worker.api_get_grade_link(req, env, "gl-1")
        assert r.status == 403

    async def test_delete_grade_link_owner_rules(self):
        tok = _token(uid="student-1", role="member")
        graded_row = MockRow(
            id="gl-1",
            activity_id="act-1",
            user_id="student-1",
            status="graded",
            host_id="host-1",
        )
        env1 = make_env(db=MockDB([make_stmt(first=graded_row), make_stmt(first=None)]))
        req1 = MockRequest(method="DELETE", url="http://localhost/api/grade-links/gl-1", headers=_auth(tok))
        r1 = await worker.api_delete_grade_link(req1, env1, "gl-1")
        assert r1.status == 403

        submitted_row = MockRow(
            id="gl-2",
            activity_id="act-1",
            user_id="student-1",
            status="submitted",
            host_id="host-1",
        )
        stmt_del = make_stmt()
        env2 = make_env(db=MockDB([make_stmt(first=submitted_row), make_stmt(first=None), stmt_del]))
        req2 = MockRequest(method="DELETE", url="http://localhost/api/grade-links/gl-2", headers=_auth(tok))
        r2 = await worker.api_delete_grade_link(req2, env2, "gl-2")
        assert r2.status == 200
        assert stmt_del.bind.return_value.run.called

    async def test_delete_grade_link_concurrent_grade_race_returns_403(self):
        tok = _token(uid="student-1", role="member")
        submitted_row = MockRow(
            id="gl-2",
            activity_id="act-1",
            user_id="student-1",
            status="submitted",
            host_id="host-1",
        )
        stmt_del = make_stmt()
        stmt_del.bind.return_value.run = AsyncMock(
            return_value=MockRow(meta={"changes": 0})
        )
        env = make_env(db=MockDB([make_stmt(first=submitted_row), make_stmt(first=None), stmt_del]))
        req = MockRequest(method="DELETE", url="http://localhost/api/grade-links/gl-2", headers=_auth(tok))
        r = await worker.api_delete_grade_link(req, env, "gl-2")
        assert r.status == 403
        assert "graded" in _parse(r)["error"].lower()

    async def test_list_grade_links_pagination_metadata(self):
        tok = _token(uid="host-1", role="host")
        rows = [
            MockRow(
                id=f"gl-{i}",
                activity_id="act-1",
                activity_title="Web Dev",
                host_id="host-1",
                user_id="student-1",
                student_name_enc="",
                student_username_enc="",
                title=f"Project {i}",
                submission_url=f"https://github.com/alice/p{i}",
                grade=None,
                feedback_encrypted="",
                status="submitted",
                graded_by=None,
                graded_at=None,
                created_at="2026-12-07 10:00:00",
                updated_at=None,
                is_instructor_flag=1,
            )
            for i in range(3)
        ]
        env = make_env(db=MockDB([make_stmt(all_results=rows)]))
        req = MockRequest(
            method="GET",
            url="http://localhost/api/grade-links?limit=2&offset=4",
            headers=_auth(tok),
        )
        r = await worker.api_list_grade_links(req, env)
        assert r.status == 200
        body = _parse(r)
        assert len(body["grade_links"]) == 2
        assert body["limit"] == 2
        assert body["offset"] == 4
        assert body["has_more"] is True
        assert body["next_offset"] == 6

    async def test_list_activity_grade_links_pagination_metadata(self):
        tok = _token(uid="host-1", role="host")
        act = MockRow(id="act-1", title="Web Dev", host_id="host-1")
        rows = [
            MockRow(
                id=f"gl-{i}",
                activity_id="act-1",
                activity_title="Web Dev",
                host_id="host-1",
                user_id="student-1",
                student_name_enc="",
                student_username_enc="",
                title=f"Project {i}",
                submission_url=f"https://github.com/alice/p{i}",
                grade=None,
                feedback_encrypted="",
                status="submitted",
                graded_by=None,
                graded_at=None,
                created_at="2026-12-07 10:00:00",
                updated_at=None,
            )
            for i in range(3)
        ]
        env = make_env(db=MockDB([make_stmt(first=act), make_stmt(all_results=rows)]))
        req = MockRequest(
            method="GET",
            url="http://localhost/api/activities/act-1/grade-links?limit=2&offset=0",
            headers=_auth(tok),
        )
        r = await worker.api_list_activity_grade_links(req, env, "act-1")
        assert r.status == 200
        body = _parse(r)
        assert len(body["grade_links"]) == 2
        assert body["has_more"] is True
        assert body["next_offset"] == 2

    async def test_dispatcher_routes_grade_links_endpoints_and_page(self):
        tok_student = _token(uid="student-1", role="member")
        act = MockRow(id="act-1", title="Web Dev", host_id="host-1")

        # POST /api/activities/:id/grade-links
        req_post = json_request(
            "/api/activities/act-1/grade-links",
            {"title": "PR #1", "submission_url": "https://github.com/org/repo/pull/1"},
            headers=_auth(tok_student),
        )
        r_post = await worker._dispatch(
            req_post,
            make_env(db=MockDB([make_stmt(first=act), make_stmt(), make_stmt(first=None), make_stmt()])),
        )
        assert r_post.status == 200

        # PATCH /api/grade-links/:id/grade blocked for student
        link_row = MockRow(
            id="gl-1",
            activity_id="act-1",
            user_id="student-1",
            title="PR #1",
            submission_url="https://github.com/org/repo/pull/1",
            grade=None,
            feedback_encrypted="",
            status="submitted",
            created_at="2026-12-07 10:00:00",
            activity_title="Web Dev",
            host_id="host-1",
        )
        req_patch = json_request(
            "/api/grade-links/gl-1/grade",
            {"grade": "100"},
            headers=_auth(tok_student),
            method="PATCH",
        )
        r_patch = await worker._dispatch(
            req_patch,
            make_env(db=MockDB([make_stmt(first=link_row), make_stmt(first=None)])),
        )
        assert r_patch.status == 403

        # GET /grade-links serves static HTML
        env_html = make_env()
        set_static_content(env_html, "<html>grade-links</html>")
        r_html = await worker._dispatch(MockRequest(method="GET", url="http://localhost/grade-links"), env_html)
        assert r_html.status == 200
