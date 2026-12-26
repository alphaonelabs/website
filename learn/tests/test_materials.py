"""Unit and dispatcher tests for course materials R2 upload, listing, streaming, and deletion."""

import json
from unittest.mock import AsyncMock, MagicMock
import pytest

from src import worker
from tests.helpers import MockDB, MockRequest, MockRow, json_request, make_env, make_stmt

JWT = "test-jwt-secret"


def _token(uid="uid-alice", username="alice", role="host"):
    return worker.create_token(uid, username, role, JWT)


def _auth(uid="uid-alice", username="alice", role="host"):
    return {"Authorization": f"Bearer {_token(uid, username, role)}"}


def _parse(resp):
    return json.loads(resp.body)


def _multipart_req(
    url,
    *,
    headers=None,
    fields=None,
    file_field=None,
    boundary="----WebKitFormBoundaryTest123",
):
    parts = []
    for k, v in (fields or {}).items():
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
            f"{v}\r\n".encode("utf-8")
        )
    if file_field is not None:
        filename, content_type, data = file_field
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                f"Content-Type: {content_type}\r\n\r\n"
            ).encode("utf-8")
            + data
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)
    req_headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if headers:
        req_headers.update(headers)
    return MockRequest(method="POST", url=f"http://localhost{url}", headers=req_headers, body=body)


class TestUploadActivityMaterial:
    async def test_unauthenticated_upload_rejected(self):
        env = make_env()
        r = await worker.api_create_activity_material(
            "act-1",
            _multipart_req("/api/activities/act-1/materials", fields={"title": "Syllabus"}, file_field=("s.pdf", "application/pdf", b"%PDF-1.4")),
            env,
        )
        assert r.status == 401

    async def test_non_host_upload_rejected(self):
        env = make_env(db=MockDB([make_stmt(first=MockRow(id="act-1", title="Py", host_id="uid-alice"))]))
        r = await worker.api_create_activity_material(
            "act-1",
            _multipart_req(
                "/api/activities/act-1/materials",
                headers=_auth(uid="uid-bob", username="bob", role="member"),
                fields={"title": "Syllabus"},
                file_field=("s.pdf", "application/pdf", b"%PDF-1.4"),
            ),
            env,
        )
        assert r.status == 403

    async def test_missing_bucket_returns_503(self):
        env = make_env(db=MockDB([make_stmt(first=MockRow(id="act-1", title="Py", host_id="uid-alice"))]))
        env.MY_BUCKET = None
        env.R2 = None
        r = await worker.api_create_activity_material(
            "act-1",
            _multipart_req(
                "/api/activities/act-1/materials",
                headers=_auth(),
                fields={"title": "Syllabus"},
                file_field=("s.pdf", "application/pdf", b"%PDF-1.4"),
            ),
            env,
        )
        assert r.status == 503

    async def test_unsupported_mime_type_rejected(self):
        env = make_env(db=MockDB([make_stmt(first=MockRow(id="act-1", title="Py", host_id="uid-alice"))]))
        env.MY_BUCKET = MagicMock(put=AsyncMock())
        for bad_mime, fname in (("text/html", "evil.html"), ("image/svg+xml", "xss.svg"), ("application/x-msdownload", "a.exe")):
            env_i = make_env(db=MockDB([make_stmt(first=MockRow(id="act-1", title="Py", host_id="uid-alice"))]))
            env_i.MY_BUCKET = MagicMock(put=AsyncMock())
            r = await worker.api_create_activity_material(
                "act-1",
                _multipart_req(
                    "/api/activities/act-1/materials",
                    headers=_auth(),
                    fields={"title": "Bad"},
                    file_field=(fname, bad_mime, b"<script>alert(1)</script>"),
                ),
                env_i,
            )
            assert r.status == 400
            env_i.MY_BUCKET.put.assert_not_awaited()

    async def test_empty_and_oversized_file_rejected(self):
        env_empty = make_env(db=MockDB([make_stmt(first=MockRow(id="act-1", title="Py", host_id="uid-alice"))]))
        env_empty.MY_BUCKET = MagicMock(put=AsyncMock())
        r_empty = await worker.api_create_activity_material(
            "act-1",
            _multipart_req(
                "/api/activities/act-1/materials",
                headers=_auth(),
                fields={"title": "Empty"},
                file_field=("empty.pdf", "application/pdf", b""),
            ),
            env_empty,
        )
        assert r_empty.status == 400

        env_big = make_env(db=MockDB([make_stmt(first=MockRow(id="act-1", title="Py", host_id="uid-alice"))]))
        env_big.MY_BUCKET = MagicMock(put=AsyncMock())
        r_big = await worker.api_create_activity_material(
            "act-1",
            _multipart_req(
                "/api/activities/act-1/materials",
                headers=_auth(),
                fields={"title": "Huge"},
                file_field=("huge.pdf", "application/pdf", b"x" * (25 * 1024 * 1024 + 1)),
            ),
            env_big,
        )
        assert r_big.status == 413
        env_big.MY_BUCKET.put.assert_not_awaited()

    async def test_multipart_upload_streams_to_r2_and_records_d1(self):
        insert_stmt = make_stmt()
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1", title="Py", host_id="uid-alice")),
            insert_stmt,
        ]))
        env.MY_BUCKET = MagicMock(put=AsyncMock())
        pdf_bytes = b"%PDF-1.4\nCourse Syllabus"

        r = await worker._dispatch(
            _multipart_req(
                "/api/activities/act-1/materials",
                headers=_auth(),
                fields={"title": "Week 1 Syllabus", "description": "Read before Monday", "requires_enrollment": "1"},
                file_field=("syllabus.pdf", "application/pdf", pdf_bytes),
            ),
            env,
        )
        assert r.status == 200
        mat = _parse(r)["data"]["material"]
        assert mat["activity_id"] == "act-1"
        assert mat["title"] == "Week 1 Syllabus"
        assert mat["material_type"] == "pdf"
        assert mat["content_type"] == "application/pdf"
        assert mat["size_bytes"] == len(pdf_bytes)
        assert mat["file_r2_key"].startswith("materials/act-1/")
        assert mat["file_r2_key"].endswith(".pdf")

        env.MY_BUCKET.put.assert_awaited_once()
        put_args = env.MY_BUCKET.put.call_args.args
        assert put_args[0] == mat["file_r2_key"]
        assert put_args[1] == pdf_bytes
        assert put_args[2]["httpMetadata"]["contentType"] == "application/pdf"
        insert_stmt.bind.return_value.run.assert_awaited_once()

    async def test_multipart_code_file_octet_stream_fallback_and_db_cleanup_on_failure(self):
        insert_stmt = make_stmt()
        insert_stmt.bind.return_value.run.side_effect = Exception("D1 insert failed")
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1", title="Py", host_id="uid-alice")),
            insert_stmt,
        ]))
        env.MY_BUCKET = MagicMock(put=AsyncMock(), delete=AsyncMock())

        r = await worker.api_create_activity_material(
            "act-1",
            _multipart_req(
                "/api/activities/act-1/materials",
                headers=_auth(),
                fields={"title": "Starter Script"},
                file_field=("starter.py", "application/octet-stream", b"print('hello')"),
            ),
            env,
        )
        assert r.status == 500
        env.MY_BUCKET.put.assert_awaited_once()
        put_key = env.MY_BUCKET.put.call_args.args[0]
        assert put_key.endswith(".py")
        env.MY_BUCKET.delete.assert_awaited_once_with(put_key)

    async def test_external_url_material_validation_and_creation(self):
        env_bad = make_env(db=MockDB([make_stmt(first=MockRow(id="act-1", title="Py", host_id="uid-alice"))]))
        r_bad = await worker.api_create_activity_material(
            "act-1",
            json_request("/api/activities/act-1/materials", {"title": "Bad", "external_url": "javascript:alert(1)"}, headers=_auth()),
            env_bad,
        )
        assert r_bad.status == 400

        insert_stmt = make_stmt()
        env_ok = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1", title="Py", host_id="uid-alice")),
            insert_stmt,
        ]))
        r_ok = await worker.api_create_activity_material(
            "act-1",
            json_request(
                "/api/activities/act-1/materials",
                {"title": "Reference Docs", "external_url": "https://docs.python.org/3/", "requires_enrollment": False},
                headers=_auth(),
            ),
            env_ok,
        )
        assert r_ok.status == 200
        mat = _parse(r_ok)["data"]["material"]
        assert mat["external_url"] == "https://docs.python.org/3/"
        assert mat["material_type"] == "link"
        assert mat["requires_enrollment"] is False


class TestListAndRetrieveActivityMaterials:
    def _mat_rows(self):
        return [
            MockRow(
                id="mat-priv",
                activity_id="act-1",
                session_id=None,
                title="Private Slides",
                description="Enrolled only",
                material_type="pdf",
                file_url="/media/materials/act-1/priv.pdf",
                file_r2_key="materials/act-1/priv.pdf",
                external_url=None,
                display_order=1,
                is_downloadable=1,
                requires_enrollment=1,
                due_date=None,
                created_at="2026-01-01",
                updated_at="2026-01-01",
                legacy_metadata=json.dumps({"content_type": "application/pdf", "size_bytes": 4096}),
            ),
            MockRow(
                id="mat-pub",
                activity_id="act-1",
                session_id=None,
                title="Public Syllabus",
                description="Open preview",
                material_type="pdf",
                file_url="/media/materials/act-1/pub.pdf",
                file_r2_key="materials/act-1/pub.pdf",
                external_url=None,
                display_order=2,
                is_downloadable=1,
                requires_enrollment=0,
                due_date=None,
                created_at="2026-01-01",
                updated_at="2026-01-01",
                legacy_metadata=json.dumps({"content_type": "application/pdf", "size_bytes": 1024}),
            ),
        ]

    async def test_list_masks_private_materials_for_anonymous_and_unenrolled(self):
        env_anon = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1", host_id="uid-alice")),
            make_stmt(all_results=self._mat_rows()),
        ]))
        r = await worker._dispatch(MockRequest(method="GET", url="http://localhost/api/activities/act-1/materials"), env_anon)
        assert r.status == 200
        mats = _parse(r)["data"]["materials"]
        assert len(mats) == 2
        assert mats[0]["locked"] is True
        assert mats[0]["download_url"] is None
        assert mats[0]["file_url"] is None
        assert mats[1]["locked"] is False
        assert mats[1]["download_url"] == "/api/activities/act-1/materials/mat-pub"

    async def test_list_unlocks_for_enrolled_student(self):
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1", host_id="uid-alice")),
            make_stmt(first=MockRow(id="enr-1")),
            make_stmt(all_results=self._mat_rows()),
        ]))
        r = await worker._dispatch(
            MockRequest(method="GET", url="http://localhost/api/activities/act-1/materials", headers=_auth(uid="uid-bob", username="bob", role="member")),
            env,
        )
        assert r.status == 200
        mats = _parse(r)["data"]["materials"]
        assert mats[0]["locked"] is False
        assert mats[0]["download_url"] == "/api/activities/act-1/materials/mat-priv"
        assert mats[0]["size_bytes"] == 4096

    async def test_stream_material_sets_content_disposition_and_enforces_auth(self):
        mat_row = MockRow(
            id="mat-1",
            activity_id="act-1",
            title='Week 1; "Syllabus"\r\n',
            requires_enrollment=1,
            is_downloadable=1,
            host_id="uid-alice",
            file_r2_key="materials/act-1/week1.pdf",
            legacy_metadata=json.dumps({"content_type": "application/pdf", "size_bytes": 9}),
        )
        pdf_obj = MockRow(body=b"%PDF-1.4!", http_metadata=MockRow(contentType="application/pdf"))

        # Anonymous blocked before R2 read
        env_anon = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1")),
            make_stmt(first=mat_row),
            make_stmt(first=mat_row),
        ]))
        env_anon.MY_BUCKET = MagicMock(get=AsyncMock(return_value=pdf_obj))
        r_anon = await worker._dispatch(MockRequest(method="GET", url="http://localhost/api/activities/act-1/materials/mat-1"), env_anon)
        assert r_anon.status == 401
        env_anon.MY_BUCKET.get.assert_not_awaited()

        # Enrolled student gets inline stream with sanitized Content-Disposition
        env_inline = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1")),
            make_stmt(first=mat_row),
            make_stmt(first=mat_row),
            make_stmt(first=MockRow(id="enr-1")),
        ]))
        env_inline.MY_BUCKET = MagicMock(get=AsyncMock(return_value=pdf_obj))
        r_inline = await worker._dispatch(
            MockRequest(method="GET", url="http://localhost/api/activities/act-1/materials/mat-1", headers=_auth(uid="uid-bob", username="bob", role="member")),
            env_inline,
        )
        assert r_inline.status == 200
        assert r_inline.body == b"%PDF-1.4!"
        assert r_inline.headers["Content-Type"] == "application/pdf"
        assert r_inline.headers["X-Content-Type-Options"] == "nosniff"
        assert r_inline.headers["Content-Disposition"] == 'inline; filename="Week 1 Syllabus.pdf"'

        # ?download=1 forces attachment disposition
        env_dl = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1")),
            make_stmt(first=mat_row),
            make_stmt(first=mat_row),
            make_stmt(first=MockRow(id="enr-1")),
        ]))
        env_dl.MY_BUCKET = MagicMock(get=AsyncMock(return_value=pdf_obj))
        r_dl = await worker._dispatch(
            MockRequest(method="GET", url="http://localhost/api/activities/act-1/materials/mat-1?download=1", headers=_auth(uid="uid-bob", username="bob", role="member")),
            env_dl,
        )
        assert r_dl.status == 200
        assert r_dl.headers["Content-Disposition"] == 'attachment; filename="Week 1 Syllabus.pdf"'

        # Non-previewable code/zip material defaults to attachment even without ?download=1
        py_row = MockRow(
            id="mat-py",
            activity_id="act-1",
            title="Solution",
            requires_enrollment=0,
            is_downloadable=1,
            host_id="uid-alice",
            file_r2_key="materials/act-1/solution.py",
            legacy_metadata=json.dumps({"content_type": "text/x-python", "size_bytes": 12}),
        )
        py_obj = MockRow(body=b"print('ok')\n", http_metadata=None)
        env_py = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1")),
            make_stmt(first=py_row),
            make_stmt(first=py_row),
        ]))
        env_py.MY_BUCKET = MagicMock(get=AsyncMock(return_value=py_obj))
        r_py = await worker._dispatch(MockRequest(method="GET", url="http://localhost/api/activities/act-1/materials/mat-py"), env_py)
        assert r_py.status == 200
        assert r_py.headers["Content-Type"] == "text/x-python"
        assert r_py.headers["Content-Disposition"] == 'attachment; filename="Solution.py"'


class TestDeleteActivityMaterial:
    async def test_delete_requires_host_and_removes_d1_and_r2(self):
        env_401 = make_env()
        r_401 = await worker._dispatch(MockRequest(method="DELETE", url="http://localhost/api/activities/act-1/materials/mat-1"), env_401)
        assert r_401.status == 401

        env_403 = make_env(db=MockDB([make_stmt(first=MockRow(id="act-1", title="Py", host_id="uid-alice"))]))
        r_403 = await worker._dispatch(
            MockRequest(method="DELETE", url="http://localhost/api/activities/act-1/materials/mat-1", headers=_auth(uid="uid-bob", username="bob", role="member")),
            env_403,
        )
        assert r_403.status == 403

        del_stmt = make_stmt()
        del_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        env_ok = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1", title="Py", host_id="uid-alice")),
            make_stmt(first=MockRow(id="mat-1", file_r2_key="materials/act-1/slides.pdf")),
            del_stmt,
        ]))
        env_ok.MY_BUCKET = MagicMock(delete=AsyncMock())
        r_ok = await worker._dispatch(
            MockRequest(method="DELETE", url="http://localhost/api/activities/act-1/materials/mat-1", headers=_auth()),
            env_ok,
        )
        assert r_ok.status == 200
        assert _parse(r_ok)["data"]["deleted"] is True
        del_stmt.bind.assert_called_once_with("mat-1", "act-1")
        del_stmt.bind.return_value.run.assert_awaited_once()
        env_ok.MY_BUCKET.delete.assert_awaited_once_with("materials/act-1/slides.pdf")


class TestMaterialCompletionAndFormDataWrapper:
    async def test_complete_upload_idempotent_on_duplicate_r2_key(self):
        act_row = MockRow(id="act-1", title="Python 101", host_id="uid-alice")
        insert_stmt = make_stmt()
        insert_stmt.bind.return_value.run.side_effect = Exception("UNIQUE constraint failed: activity_materials.file_r2_key")
        existing_row = MockRow(
            id="mat-existing",
            activity_id="act-1",
            session_id=None,
            title="Week 1 Slides",
            description="Intro",
            material_type="pdf",
            file_url="/media/materials/act-1/slides.pdf",
            file_r2_key="materials/act-1/slides.pdf",
            external_url=None,
            display_order=0,
            is_downloadable=1,
            requires_enrollment=1,
            due_date=None,
            legacy_metadata=json.dumps({"content_type": "application/pdf", "size_bytes": 1024}),
        )
        env = make_env(db=MockDB([
            make_stmt(first=act_row),
            insert_stmt,
            make_stmt(first=existing_row),
        ]))
        mock_bucket = MagicMock()
        mock_bucket.head = AsyncMock(return_value=MockRow(size=1024))
        mock_bucket.delete = AsyncMock()
        env.MY_BUCKET = mock_bucket

        r = await worker._dispatch(
            json_request(
                "/api/uploads/complete",
                {
                    "purpose": "material",
                    "activity_id": "act-1",
                    "title": "Week 1 Slides",
                    "r2_key": "materials/act-1/slides.pdf",
                    "content_type": "application/pdf",
                    "size_bytes": 1024,
                },
                headers=_auth(),
            ),
            env,
        )
        assert r.status == 200
        mat = _parse(r)["data"]["material"]
        assert mat["id"] == "mat-existing"
        assert mat["file_r2_key"] == "materials/act-1/slides.pdf"
        mock_bucket.delete.assert_not_awaited()

    async def test_complete_upload_cleans_r2_on_db_failure(self):
        act_row = MockRow(id="act-1", title="Python 101", host_id="uid-alice")
        insert_stmt = make_stmt()
        insert_stmt.bind.return_value.run.side_effect = Exception("D1 outage")
        env = make_env(db=MockDB([make_stmt(first=act_row), insert_stmt]))
        mock_bucket = MagicMock()
        mock_bucket.head = AsyncMock(return_value=MockRow(size=2048))
        mock_bucket.delete = AsyncMock()
        env.MY_BUCKET = mock_bucket

        r = await worker._dispatch(
            json_request(
                "/api/uploads/complete",
                {
                    "purpose": "material",
                    "activity_id": "act-1",
                    "title": "Broken",
                    "r2_key": "materials/act-1/broken.pdf",
                    "content_type": "application/pdf",
                    "size_bytes": 2048,
                },
                headers=_auth(),
            ),
            env,
        )
        assert r.status == 500
        mock_bucket.delete.assert_awaited_once_with("materials/act-1/broken.pdf")

    async def test_multipart_form_data_wrapper_reads_content_type_for_extensionless_file(self):
        class _FileWrapper:
            name = "lesson"
            content_type = "application/pdf"

            async def array_buffer(self):
                return b"%PDF-1.4\nExtensionless"

        class _FormWrapper:
            def __init__(self):
                self._items = {
                    "title": "Extensionless Lesson",
                    "file": _FileWrapper(),
                }

            def get(self, key):
                return self._items.get(key)

        req = MockRequest(
            method="POST",
            url="http://localhost/api/activities/act-1/materials",
            headers={**_auth(), "Content-Type": "multipart/form-data; boundary=x"},
        )
        req.form_data = AsyncMock(return_value=_FormWrapper())

        insert_stmt = make_stmt()
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1", title="Py", host_id="uid-alice")),
            insert_stmt,
        ]))
        env.MY_BUCKET = MagicMock(put=AsyncMock())

        r = await worker._dispatch(req, env)
        assert r.status == 200
        mat = _parse(r)["data"]["material"]
        assert mat["title"] == "Extensionless Lesson"
        assert mat["content_type"] == "application/pdf"
        assert mat["file_r2_key"].endswith(".pdf")
        env.MY_BUCKET.put.assert_awaited_once()

