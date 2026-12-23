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
    def __init__(self):
        self.bound = ()

    def bind(self, *args):
        self.bound = args
        return self

    async def all(self):
        return types.SimpleNamespace(results=[])


class _FakeDB:
    def __init__(self):
        self.stmt = _FakeStmt()

    def prepare(self, sql):
        self.stmt = _FakeStmt()
        return self.stmt


class _FakeEnv:
    def __init__(self):
        self.DB = _FakeDB()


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
