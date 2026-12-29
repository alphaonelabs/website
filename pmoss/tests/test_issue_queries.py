import json
import sqlite3
import types
from pathlib import Path

import api

SCHEMA = (Path(__file__).resolve().parents[1] / 'schema.sql').read_text()


class Statement:
    def __init__(self, db, sql):
        self.db, self.sql, self.args = db, sql, ()

    def bind(self, *args):
        self.args = args
        return self

    def _rows(self):
        assert len(self.args) <= 100, "D1 allows at most 100 bound parameters"
        self.db.queries += 1
        return [dict(row) for row in self.db.conn.execute(self.sql, self.args)]

    async def all(self):
        return {'results': self._rows()}

    async def first(self):
        return self._rows()[0]


class FakeDB:
    def __init__(self, issue_count):
        self.queries = 0
        self.conn = sqlite3.connect(':memory:')
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        for n in range(1, issue_count + 1):
            self.conn.execute(
                "INSERT INTO issues (id, number, title, state, created_at, updated_at, html_url, repository)"
                " VALUES (?, ?, 'title', 'open', '2026-01-01', '2026-01-01', 'url', 'o/r')",
                (n, n),
            )
            self.conn.execute("INSERT INTO labels (issue_id, name, color) VALUES (?, ?, 'fff')", (n, f'label-{n}'))
            self.conn.execute("INSERT INTO assignees (issue_id, username) VALUES (?, ?)", (n, f'user-{n}'))

    def prepare(self, sql):
        return Statement(self, sql)


async def get_issues(db, per_page):
    request = types.SimpleNamespace(url=f'https://x/api/issues?per_page={per_page}')
    response = await api.handle_get_issues(request, types.SimpleNamespace(DB=db), {}, {})
    assert response.status == 200, response.body
    return json.loads(response.body)['issues']


async def test_each_issue_keeps_its_own_labels_and_assignees():
    issues = await get_issues(FakeDB(150), per_page=150)

    assert len(issues) == 150
    for issue in issues:
        assert issue['labels'] == [{'name': f"label-{issue['id']}", 'color': 'fff'}]
        assert issue['assignees'] == [f"user-{issue['id']}"]


async def test_query_count_does_not_grow_with_each_issue():
    db = FakeDB(50)

    await get_issues(db, per_page=50)

    assert db.queries == 4


async def test_empty_list():
    assert await get_issues(FakeDB(0), per_page=50) == []
