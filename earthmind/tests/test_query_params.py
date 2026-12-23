"""Tests for EarthMind numeric query-parameter validation."""

import asyncio
import json
import os
import sys
import types
from urllib.parse import urlparse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))


def _install_workers_stub():
    if "workers" in sys.modules:
        return

    workers_mod = types.ModuleType("workers")

    class Response:
        def __init__(self, body="", headers=None, status=200):
            self.body = body
            self.headers = headers or {}
            self.status = status

    class WorkerEntrypoint:
        pass

    workers_mod.Response = Response
    workers_mod.WorkerEntrypoint = WorkerEntrypoint
    sys.modules["workers"] = workers_mod


_install_workers_stub()

import index  # noqa: E402


class _FakeStmt:
    def __init__(self, rows=None):
        self.bound = ()
        self.rows = rows or []

    def bind(self, *args):
        self.bound = args
        return self

    async def all(self):
        return types.SimpleNamespace(results=self.rows)


class _FakeDB:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.stmt = _FakeStmt(self.rows)

    def prepare(self, sql):
        self.stmt = _FakeStmt(self.rows)
        return self.stmt


class _FakeEnv:
    def __init__(self, rows=None):
        self.DB = _FakeDB(rows)


def _payload(response):
    return json.loads(response.body)


def test_data_rejects_non_integer_limit():
    env = _FakeEnv()
    parsed = urlparse("https://earthmind.example/api/data?limit=abc")
    response = asyncio.run(index._query_readings(None, env, parsed))
    assert response.status == 400
    assert "limit" in _payload(response)["error"]


def test_anomalies_rejects_non_integer_limit():
    env = _FakeEnv()
    parsed = urlparse("https://earthmind.example/api/anomalies?parameter=pm25&limit=abc")
    response = asyncio.run(index._get_anomalies(None, env, parsed))
    assert response.status == 400
    assert "limit" in _payload(response)["error"]


def test_anomalies_rejects_non_numeric_zscore_threshold():
    env = _FakeEnv()
    parsed = urlparse(
        "https://earthmind.example/api/anomalies?parameter=pm25&zscore_threshold=bad"
    )
    response = asyncio.run(index._get_anomalies(None, env, parsed))
    assert response.status == 400
    assert "zscore_threshold" in _payload(response)["error"]


def test_trends_rejects_non_integer_limit():
    env = _FakeEnv()
    parsed = urlparse("https://earthmind.example/api/trends?parameter=pm25&limit=abc")
    response = asyncio.run(index._get_trends(None, env, parsed))
    assert response.status == 400
    assert "limit" in _payload(response)["error"]


def test_valid_limit_and_default_still_query_the_database():
    env = _FakeEnv()
    parsed = urlparse("https://earthmind.example/api/data?limit=25")
    response = asyncio.run(index._query_readings(None, env, parsed))
    assert response.status == 200
    assert env.DB.stmt.bound[-1] == 25

    env = _FakeEnv()
    parsed = urlparse("https://earthmind.example/api/data")
    response = asyncio.run(index._query_readings(None, env, parsed))
    assert response.status == 200
    assert env.DB.stmt.bound[-1] == 100


def test_valid_zscore_threshold_is_accepted():
    env = _FakeEnv()
    parsed = urlparse(
        "https://earthmind.example/api/anomalies?parameter=pm25&zscore_threshold=3.5"
    )
    response = asyncio.run(index._get_anomalies(None, env, parsed))
    assert response.status == 200
    assert _payload(response)["message"] == "Insufficient data"


def test_negative_limit_returns_400():
    env = _FakeEnv()
    parsed = urlparse("https://earthmind.example/api/data?limit=-5")
    response = asyncio.run(index._query_readings(None, env, parsed))
    assert response.status == 400
    assert "limit" in _payload(response)["error"]
    assert env.DB.stmt.bound == ()


def test_zero_limit_remains_valid():
    env = _FakeEnv()
    parsed = urlparse("https://earthmind.example/api/data?limit=0")
    response = asyncio.run(index._query_readings(None, env, parsed))
    assert response.status == 200
    assert env.DB.stmt.bound[-1] == 0


def test_non_finite_zscore_threshold_returns_400():
    for raw in ("nan", "inf", "-inf", "1e999"):
        env = _FakeEnv()
        parsed = urlparse(
            "https://earthmind.example/api/anomalies"
            f"?parameter=pm25&zscore_threshold={raw}"
        )
        response = asyncio.run(index._get_anomalies(None, env, parsed))
        assert response.status == 400, raw
        assert _payload(response)["error"] == "'zscore_threshold' must be a number"


def _reading_rows():
    return [
        {"value": 10.0, "timestamp": "2026-01-01T00:00:00Z"},
        {"value": 11.0, "timestamp": "2026-01-01T01:00:00Z"},
        {"value": 12.0, "timestamp": "2026-01-01T02:00:00Z"},
    ]


def test_custom_zscore_threshold_reaches_detector(monkeypatch):
    seen = {}

    def fake_detect(values, timestamps, zscore_threshold=2.5):
        seen["threshold"] = zscore_threshold
        seen["values"] = values
        return {"summary": [], "zscore": [], "iqr": [], "rolling_avg": []}

    monkeypatch.setattr(index, "detect_anomalies", fake_detect)
    env = _FakeEnv(_reading_rows())
    parsed = urlparse(
        "https://earthmind.example/api/anomalies?parameter=pm25&zscore_threshold=3.5"
    )
    response = asyncio.run(index._get_anomalies(None, env, parsed))
    assert response.status == 200
    assert seen["threshold"] == 3.5
    assert seen["values"] == [10.0, 11.0, 12.0]


def test_missing_zscore_threshold_uses_default(monkeypatch):
    seen = {}

    def fake_detect(values, timestamps, zscore_threshold=2.5):
        seen["threshold"] = zscore_threshold
        return {"summary": [], "zscore": [], "iqr": [], "rolling_avg": []}

    monkeypatch.setattr(index, "detect_anomalies", fake_detect)
    env = _FakeEnv(_reading_rows())
    parsed = urlparse("https://earthmind.example/api/anomalies?parameter=pm25")
    response = asyncio.run(index._get_anomalies(None, env, parsed))
    assert response.status == 200
    assert seen["threshold"] == 2.5
