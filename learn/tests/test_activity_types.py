"""Tests for per-type activity settings."""

import json
import pathlib
import sqlite3

from tests.helpers import load_worker, MockDB, MockRequest, MockRow, make_env, make_stmt, json_request

worker = load_worker()
ROOT = pathlib.Path(__file__).resolve().parents[1]


def _auth():
    token = worker.create_token("u1", "alice", "host", "test-jwt-secret")
    return {"Authorization": "Bearer " + token}


def test_every_type_has_a_schema():
    assert set(worker.ACTIVITY_TYPE_SCHEMA) == set(worker._ACTIVITY_TYPES)


def test_validation_cleans_values():
    config, error = worker.validate_type_config("course", {"syllabus": "A\n\n B ", "duration_weeks": "4"})
    assert error is None
    assert config == {"syllabus": ["A", "B"], "duration_weeks": 4}


def test_validation_rejects_bad_input():
    bad = [
        ("course", []),
        ("course", {"venue": "x"}),
        ("course", {"duration_weeks": 0}),
        ("course", {"duration_weeks": True}),
        ("video", {"video_url": "javascript:alert(1)"}),
        ("event", {"starts_at": "2026-13-40T10:00"}),
        ("club", {"mission": "x" * 3001}),
    ]
    for atype, raw in bad:
        assert worker.validate_type_config(atype, raw)[1], (atype, raw)


async def test_private_fields_need_access():
    stored = {"venue": "Library", "join_link": "https://meet.example/x", "stale": "old"}
    row = MockRow(type="meetup", type_config=await worker.encrypt_aes(json.dumps(stored), "k"))
    assert await worker._read_type_config(row, "k", False) == {"venue": "Library"}
    full = await worker._read_type_config(row, "k", True)
    assert full == {"venue": "Library", "join_link": "https://meet.example/x"}


async def test_old_activity_without_settings():
    assert await worker._read_type_config(MockRow(type="course"), "k", True) == {}


async def test_create_rejects_invalid_config():
    req = json_request("/api/activities", {"title": "T", "type": "video",
                       "type_config": {"video_url": "nope"}}, headers=_auth())
    resp = await worker.api_create_activity(req, make_env())
    assert resp.status == 400


async def test_update_validates_against_stored_type():
    act = MockRow(id="a1", host_id="u1", slug="s", type="course")
    env = make_env(db=MockDB([make_stmt(first=act)]))
    req = json_request("/api/activities/a1", {"type_config": {"venue": "x"}},
                       headers=_auth(), method="PATCH")
    resp = await worker.api_update_activity("a1", req, env)
    assert resp.status == 400


def test_migration_adds_column():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE activities (id TEXT)")
    db.executescript((ROOT / "migrations/0016_add_activity_type_config.sql").read_text())
    assert "type_config" in [r[1] for r in db.execute("PRAGMA table_info(activities)")]