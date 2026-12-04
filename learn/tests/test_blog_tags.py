"""
Tests for blog tags and reading time (no new table).
Covers:
- reading time (about 200 words a minute, at least 1) in lists, single posts and the post page
- GET /api/blog/posts?tag= (clean the tag, escape LIKE characters, works with mine=1)
- GET /api/blog/tags (public, published posts only, most used first)
- the tag row and the reading time on /blog
"""

import json
from pathlib import Path

from tests.helpers import MockDB, MockRequest, MockRow, load_worker, make_env, make_stmt

worker = load_worker()

PUBLIC = Path(__file__).parent.parent / "public"
ENC_KEY = "test-encryption-key"
JWT_SECRET = "test-jwt-secret"


def _parse(resp):
    return json.loads(resp.body)


def _get(path, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return MockRequest(method="GET", url=f"http://localhost{path}", headers=headers)


def _env(db):
    env = make_env(db=db)
    env.ENCRYPTION_KEY = ENC_KEY
    return env


class RecordingDB(MockDB):
    def __init__(self, stmts=None):
        super().__init__(stmts)
        self.prepared = []

    def prepare(self, sql):
        clean = " ".join(sql.split())
        stmt = super().prepare(sql)
        self.prepared.append((clean, stmt))
        return stmt

    def bound_args(self, prefix):
        for sql, stmt in self.prepared:
            if sql.startswith(prefix):
                return stmt.bind.call_args.args
        raise AssertionError("no statement starting with " + prefix)


async def _row(**overrides):
    values = dict(
        id="p-1", slug="hello-world", title="Hello world", excerpt="Hi", status="published",
        tags="python,web", created_at="2026-11-01 10:00:00", updated_at=None,
        published_at="2026-11-01 10:00:00", author_id="user-1",
        author_name_enc=await worker.encrypt_aes("Alice", ENC_KEY), word_count=450,
    )
    values.update(overrides)
    return MockRow(**values)


class TestReadingMinutes:
    def test_rounds_up_and_is_at_least_one_minute(self):
        f = worker._blog_reading_minutes
        assert [f(0), f(1), f(200), f(201), f(400), f(1000)] == [1, 1, 1, 2, 2, 5]

    def test_unknown_word_counts_give_none(self):
        f = worker._blog_reading_minutes
        assert f(None) is None and f("lots") is None

    def test_word_count_comes_from_the_database_for_every_post_query(self):
        assert "AS word_count" in worker._BLOG_LIST_COLUMNS
        assert "char(10)" in worker._BLOG_LIST_COLUMNS

    async def test_list_posts_include_reading_minutes(self):
        db = RecordingDB([make_stmt(all_results=[await _row(word_count=450)])])
        resp = await worker.api_list_blog_posts(_get("/api/blog/posts"), _env(db))
        assert _parse(resp)["posts"][0]["reading_minutes"] == 3
        assert "AS word_count" in db.prepared[0][0]

    async def test_a_single_post_includes_reading_minutes(self):
        row = await _row(content="The body", word_count=1000)
        db = RecordingDB([make_stmt(first=row)])
        resp = await worker.api_get_blog_post(_get("/api/blog/posts/hello-world"), _env(db), "hello-world")
        assert _parse(resp)["data"]["reading_minutes"] == 5

    async def test_rows_without_a_word_count_leave_it_out(self):
        row = MockRow(id="p-1", slug="s", title="T", excerpt="", status="published", tags="", created_at="2026-11-01",
                      updated_at=None, published_at="2026-11-01", author_id="user-1",
                      author_name_enc=await worker.encrypt_aes("Alice", ENC_KEY))
        db = RecordingDB([make_stmt(all_results=[row])])
        resp = await worker.api_list_blog_posts(_get("/api/blog/posts"), _env(db))
        assert "reading_minutes" not in _parse(resp)["posts"][0]

    async def test_the_post_page_shows_the_reading_time(self):
        class PostDB(MockDB):
            def __init__(self, post):
                super().__init__()
                self.post = post

            def prepare(self, sql):
                return make_stmt(first=self.post) if "FROM blog_posts" in sql else make_stmt()

        row = await _row(content="The body", word_count=450)
        resp = await worker.render_blog_detail(_get("/blog/hello-world"), _env(PostDB(row)), "hello-world")
        html = resp.body if isinstance(resp.body, str) else resp.body.decode()
        assert "3 min read" in html


class TestTagFilter:
    async def _list(self, query, token=None):
        db = RecordingDB([make_stmt(all_results=[])])
        resp = await worker.api_list_blog_posts(_get("/api/blog/posts?" + query, token), _env(db))
        return resp, db

    async def test_no_tag_leaves_the_query_alone(self):
        resp, db = await self._list("")
        assert "LIKE" not in db.prepared[0][0]
        assert db.bound_args("SELECT") == (20, 0)

    async def test_a_tag_filters_published_posts(self):
        resp, db = await self._list("tag=python")
        assert resp.status == 200
        sql = db.prepared[0][0]
        assert "WHERE p.status = 'published' AND (',' || p.tags || ',') LIKE ? ESCAPE '\\'" in sql
        assert db.bound_args("SELECT") == ("%,python,%", 20, 0)

    async def test_the_tag_is_cleaned_like_a_saved_tag(self):
        _, db = await self._list("tag=%20%20Machine%20%20Learning%20")
        assert db.bound_args("SELECT")[0] == "%,machine learning,%"

    async def test_like_characters_in_the_tag_are_escaped(self):
        _, db = await self._list("tag=100%25_done")
        assert db.bound_args("SELECT")[0] == "%,100\\%\\_done,%"

    async def test_a_tag_with_a_comma_or_too_long_is_a_400(self):
        for query in ("tag=a%2Cb", "tag=" + "x" * 31):
            resp, db = await self._list(query)
            assert resp.status == 400, query
            assert not db.prepared

    async def test_the_filter_also_works_for_your_own_posts(self):
        token = worker.create_token("user-7", "alice", "student", JWT_SECRET)
        _, db = await self._list("mine=1&tag=python", token)
        sql = db.prepared[0][0]
        assert "WHERE p.author_id = ? AND (',' || p.tags || ',') LIKE ?" in sql
        assert "status = 'published'" not in sql
        assert db.bound_args("SELECT") == ("user-7", "%,python,%", 20, 0)


class TestTagList:
    async def test_returns_the_counted_tags_in_order(self):
        rows = [MockRow(tag="python", uses=3), MockRow(tag="ai", uses=2), MockRow(tag="web", uses=2)]
        db = RecordingDB([make_stmt(all_results=rows)])
        resp = await worker.api_list_blog_tags(_get("/api/blog/tags"), _env(db))
        assert resp.status == 200
        assert _parse(resp)["tags"] == [
            {"tag": "python", "count": 3}, {"tag": "ai", "count": 2}, {"tag": "web", "count": 2},
        ]
        assert "p.status = 'published'" in db.prepared[0][0]
        assert db.bound_args("WITH RECURSIVE") == (worker._BLOG_MAX_TAG_CLOUD,)

    def test_the_cap_is_30_and_applied_in_sql_after_counting(self):
        assert worker._BLOG_MAX_TAG_CLOUD == 30
        sql = worker._BLOG_TAG_COUNT_SQL
        assert sql.rstrip().endswith("ORDER BY uses DESC, tag LIMIT ?")
        assert "GROUP BY tag" in sql

    async def test_nothing_published_gives_an_empty_list(self):
        db = RecordingDB([make_stmt(all_results=[])])
        resp = await worker.api_list_blog_tags(_get("/api/blog/tags"), _env(db))
        assert _parse(resp) == {"tags": []}

    async def test_the_route_is_public(self):
        env = _env(RecordingDB([make_stmt(all_results=[])]))
        assert (await worker._dispatch(_get("/api/blog/tags"), env)).status == 200


class TestBlogPageTags:
    def _html(self):
        return (PUBLIC / "blog.html").read_text(encoding="utf-8")

    def test_the_page_loads_tags_and_filters_posts_by_them(self):
        html = self._html()
        assert 'id="community-tags"' in html
        assert "'/api/blog/tags'" in html
        assert "'&tag=' + encodeURIComponent(activeTag)" in html
        assert "'/api/blog/posts?limit=' + MAX_LIST" in html

    def test_tag_and_reading_time_text_is_escaped(self):
        html = self._html()
        assert "esc(label)" in html and "esc(value)" in html
        assert "esc(p.reading_minutes)" in html


import sqlite3


def _sql_words(content):
    con = sqlite3.connect(":memory:")
    expr = worker._blog_word_count_sql("p.content")
    return con.execute(f"SELECT {expr} FROM (SELECT ? AS content) AS p", (content,)).fetchone()[0]


class TestWordCountSql:
    """Runs the real SQL in SQLite."""

    def test_plain_words(self):
        assert _sql_words("one") == 1
        assert _sql_words("two words") == 2
        assert _sql_words("  leading and trailing  ") == 3

    def test_empty_and_blank_text_have_no_words(self):
        assert _sql_words("") == 0
        assert _sql_words("   ") == 0
        assert _sql_words(" \t\n\r\n ") == 0

    def test_repeated_spaces_count_once(self):
        assert _sql_words("a" + " " * 1000 + "b") <= 6  # long runs are nearly collapsed, never 1001
        assert _sql_words("a" + " " * 100 + "b") == 2

    def test_tabs_blank_lines_and_windows_line_breaks_count_once(self):
        assert _sql_words("a\t\tb\n\n\nc") == 3
        assert _sql_words("line one\r\nline two\r\n\r\nline three") == 6

    def test_the_list_query_uses_it(self):
        assert worker._blog_word_count_sql("p.content") in worker._BLOG_LIST_COLUMNS


class TestTagCountSql:
    """Runs the real tag query in SQLite, with more posts than the old 500 limit."""

    def _run(self, rows):
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE blog_posts (id INTEGER PRIMARY KEY, tags TEXT, status TEXT)")
        con.executemany("INSERT INTO blog_posts (tags, status) VALUES (?, ?)", rows)
        return con.execute(worker._BLOG_TAG_COUNT_SQL, (30,)).fetchall()

    def test_counts_every_published_post_not_just_the_newest_500(self):
        rows = [("python", "published")] * 501 + [("rare", "published")]
        assert self._run(rows) == [("python", 501), ("rare", 1)]

    def test_counts_each_tag_of_each_post_and_ignores_drafts_and_untagged_posts(self):
        rows = [("python,web", "published"), ("python", "published"), ("web,ai", "published"),
                ("python", "draft"), ("", "published"), ("ai,python", "archived")]
        assert self._run(rows) == [("python", 2), ("web", 2), ("ai", 1)]

    def test_the_cap_applies_after_counting(self):
        rows = [(f"t{i:02d}", "published") for i in range(40)] + [("late", "published")] * 3
        result = self._run(rows)
        assert len(result) == 30
        assert result[0] == ("late", 3)


class TestReviewFixesOnThePages:
    def test_old_filter_requests_cannot_replace_newer_results(self):
        html = (PUBLIC / "blog.html").read_text(encoding="utf-8")
        assert "const mine = ++requestId;" in html
        assert html.count("if (mine !== requestId) { return; }") == 2  # success and failure

    def test_the_selected_chip_is_announced_and_toggles_off_and_keeps_focus(self):
        html = (PUBLIC / "blog.html").read_text(encoding="utf-8")
        assert "aria-pressed=" in html
        assert "activeTag = picked === activeTag ? '' : picked;" in html
        assert "b.focus()" in html

    def test_a_late_edit_answer_cannot_overwrite_the_editor(self):
        html = (PUBLIC / "write.html").read_text(encoding="utf-8")
        assert "const request = ++editRequest;" in html
        assert "if (request !== editRequest || session !== editSession) { return; }" in html
        assert html.index("if (request !== editRequest") < html.index("openEditor(body.data)")
