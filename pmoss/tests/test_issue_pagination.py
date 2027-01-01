import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from api import handle_get_issues


class SQLiteStatement:
    def __init__(self, connection, query, bindings=()):
        self.connection = connection
        self.query = query
        self.bindings = bindings

    def bind(self, *bindings):
        return SQLiteStatement(self.connection, self.query, bindings)

    async def all(self):
        rows = self.connection.execute(self.query, self.bindings).fetchall()
        return {"results": [dict(row) for row in rows]}

    async def first(self):
        row = self.connection.execute(self.query, self.bindings).fetchone()
        return dict(row) if row else None


class SQLiteDB:
    def __init__(self, connection):
        self.connection = connection
        self.prepare_count = 0

    def prepare(self, query):
        self.prepare_count += 1
        return SQLiteStatement(self.connection, query)


@pytest.fixture
def database():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript((Path(__file__).resolve().parents[1] / "schema.sql").read_text())
    connection.executemany(
        "INSERT INTO issues (id, number, title, state, created_at, updated_at, html_url, repository) "
        "VALUES (?, ?, ?, 'open', '2026-12-01', '2026-12-01', 'https://example.test', 'owner/repo')",
        [(number, number, f"Issue {number}") for number in range(1, 4)],
    )
    try:
        yield SQLiteDB(connection)
    finally:
        connection.close()


@pytest.mark.parametrize(
    "query",
    [
        "page=abc", "page=1.5", "page=0", "page=-1", "per_page=abc",
        "per_page=0", "per_page=-1", "per_page=101", "page=9007199254740993&per_page=100",
    ],
)
@pytest.mark.asyncio
async def test_invalid_pagination_returns_400_without_querying_database(database, query):
    request = SimpleNamespace(url=f"https://example.test/api/issues?{query}")
    response = await handle_get_issues(
        request, SimpleNamespace(DB=database), {}, {"Access-Control-Allow-Origin": "https://example.test"},
    )

    assert response.status == 400
    assert "error" in json.loads(await response.text())
    assert response.headers.get("Content-Type") == "application/json"
    assert response.headers.get("Access-Control-Allow-Origin") == "https://example.test"
    assert database.prepare_count == 0


@pytest.mark.parametrize(
    "query, expected_numbers, expected_page, expected_per_page, expected_total_pages",
    [
        ("", [1, 2, 3], 1, 50, 1),
        ("&page=2&per_page=2", [3], 2, 2, 2),
        ("&page=10&per_page=1", [], 10, 1, 3),
        ("&per_page=100", [1, 2, 3], 1, 100, 1),
    ],
)
@pytest.mark.asyncio
async def test_valid_pagination_preserves_results_and_metadata(
    database, query, expected_numbers, expected_page, expected_per_page, expected_total_pages,
):
    request = SimpleNamespace(url=f"https://example.test/api/issues?sort=number&order=asc{query}")
    response = await handle_get_issues(request, SimpleNamespace(DB=database), {}, {})

    assert response.status == 200
    body = json.loads(await response.text())
    assert [item["number"] for item in body["issues"]] == expected_numbers
    assert body["pagination"] == {
        "page": expected_page,
        "per_page": expected_per_page,
        "total": 3,
        "total_pages": expected_total_pages,
    }
