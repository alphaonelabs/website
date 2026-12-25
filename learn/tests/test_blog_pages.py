"""
Tests for the blog pages (migration-free: they only use the posts and comments APIs).
Covers:
- /write (write.html): route, template safety, API calls, limits, escaping
- /blog (blog.html): the community posts section
- /blog/<slug>: a post written on this site is shown (published only), user text is escaped
- GET comments tells the page whether the reader can moderate
"""

import json
import re
import tomllib
from pathlib import Path

from tests.helpers import MockDB, MockRequest, MockRow, load_worker, make_env, make_stmt, set_static_content

worker = load_worker()

PUBLIC = Path(__file__).parent.parent / "public"
ENC_KEY = "test-encryption-key"
JWT_SECRET = "test-jwt-secret"


def _file(name: str) -> str:
    return (PUBLIC / name).read_text(encoding="utf-8")


def _get(path, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return MockRequest(method="GET", url=f"http://localhost{path}", headers=headers)


class RoutingDB(MockDB):
    """Hands out the post row for blog_posts queries and an empty result for everything else."""

    def __init__(self, post=None):
        super().__init__()
        self.post = post
        self.sql = []

    def prepare(self, sql):
        clean = " ".join(sql.split())
        self.sql.append(clean)
        if "FROM blog_posts" in clean:
            return make_stmt(first=self.post)
        return make_stmt()


async def _post_row(**overrides):
    values = dict(
        id="p-1", slug="hello-world", title="Hello world", excerpt="Hi", status="published",
        tags="python,web", created_at="2026-11-01 10:00:00", updated_at=None,
        published_at="2026-11-02 10:00:00", author_id="user-1",
        author_name_enc=await worker.encrypt_aes("Alice", ENC_KEY), content="The body\nline two",
    )
    values.update(overrides)
    return MockRow(**values)


def _env(db):
    env = make_env(db=db)
    env.ENCRYPTION_KEY = ENC_KEY
    return env


class TestWriteRoute:
    def test_clean_route_maps_to_page(self):
        assert worker.STATIC_CLEAN_ROUTES["/write"] == "/write.html"

    async def test_write_route_is_served(self):
        env = make_env()
        set_static_content(env, "<html>write</html>")
        r = await worker._dispatch(_get("/write"), env)
        assert r.status == 200


class TestWorkerFirstRouting:
    def test_write_is_served_by_the_worker_not_the_raw_asset(self):
        # write.html extends base.html. If /write is not worker-first,
        # Cloudflare serves the raw file with the template tags in it.
        config = tomllib.loads((PUBLIC.parent / "wrangler.toml").read_text(encoding="utf-8"))
        assert "/write" in config["assets"]["run_worker_first"]


class TestWritePageFile:
    def test_page_extends_base_template(self):
        assert '{% extends "base.html" %}' in _file("write.html")

    def test_page_has_no_stray_template_tags(self):
        tags = re.findall(r"\{%.*?%\}|\{\{.*?\}\}", _file("write.html"))
        assert all(t.startswith("{% extends") or t.startswith("{% block") or t.startswith("{% endblock") for t in tags)

    def test_page_calls_every_post_and_moderation_endpoint(self):
        html = _file("write.html")
        assert "fetchAll('/api/blog/posts?mine=1', 'posts', MAX_POST_LIST)" in html
        assert "'/api/blog/posts'" in html
        assert "'/api/blog/posts/' + encodeURIComponent(article.dataset.slug)" in html
        assert "'/api/blog/posts/' + encodeURIComponent(editingId)" in html
        assert "'/api/blog/posts/' + encodeURIComponent(id)" in html
        assert "'/comments', 'comments', MAX_COMMENT_LIST)" in html
        assert "'/approve'" in html
        assert "'/api/blog/comments/' + encodeURIComponent(id)" in html
        for method in ("POST", "PATCH", "DELETE"):
            assert f"method: '{method}'" in html

    def test_page_limits_match_the_api(self):
        html = _file("write.html")
        assert f"const MAX_TITLE = {worker._BLOG_MAX_TITLE};" in html
        assert f"const MAX_EXCERPT = {worker._BLOG_MAX_EXCERPT};" in html
        assert f"const MAX_CONTENT = {worker._BLOG_MAX_CONTENT};" in html
        assert f"const MAX_COMMENT_LIST = {worker._BLOG_COMMENT_MAX_LIMIT};" in html

    def test_status_options_match_the_api(self):
        html = _file("write.html")
        for status in worker._BLOG_STATUSES:
            assert f'<option value="{status}">' in html

    def test_user_text_is_always_escaped(self):
        html = _file("write.html")
        for field in ("p.title", "p.slug", "p.id", "p.status", "c.author", "c.content", "c.id"):
            for match in re.finditer(re.escape(field) + r"\b(?!\s*[=!]==)", html):
                before = html[max(0, match.start() - 8):match.start()]
                assert before.endswith(("esc(", "day(", "ponent(")), (
                    f"{field} used without esc() near: {html[match.start() - 40:match.end() + 10]!r}"
                )
        assert "note.innerHTML" not in html

    def test_page_uses_the_login_token_not_a_hardcoded_one(self):
        html = _file("write.html")
        assert "localStorage.getItem('edu_token')" in html
        assert "Authorization: 'Bearer ' + token" in html

    def test_deleting_needs_a_second_click(self):
        html = _file("write.html")
        assert "Click again to delete" in html
        assert html.count("twoClick(btn") >= 2


class TestBlogListSection:
    def test_the_old_blog_list_is_still_there(self):
        html = _file("blog.html")
        assert 'data-models="web.BlogPost"' in html
        assert "records_list" in html

    def test_community_posts_are_loaded_from_the_api(self):
        html = _file("blog.html")
        assert 'id="community-posts"' in html
        assert "'/api/blog/posts?limit=' + MAX_LIST" in html
        assert 'href="/write"' in html
        assert "const MAX_LIST = 20;" in html and worker._BLOG_DEFAULT_LIMIT == 20

    def test_community_post_text_is_escaped(self):
        html = _file("blog.html")
        for field in ("p.title", "p.author", "p.excerpt", "t)"):
            assert f"esc({field}" in html
        assert "p.slug" in html and "encodeURIComponent(p.slug)" in html

    def test_page_has_no_stray_template_tags_in_the_new_script(self):
        tags = re.findall(r"\{%.*?%\}|\{\{.*?\}\}", _file("blog.html"))
        assert not [t for t in tags if t.startswith("{{") and "records" not in t and "block" not in t]
        script = _file("blog.html").split("const box = document.getElementById('community-posts');", 1)[1].split("</script>", 1)[0]
        assert "{{" not in script and "{%" not in script


class TestCommunityPostPage:
    async def test_a_published_post_is_shown_at_its_slug(self):
        db = RoutingDB(await _post_row())
        resp = await worker.render_blog_detail(_get("/blog/hello-world"), _env(db), "hello-world")
        assert resp.status == 200
        html = resp.body if isinstance(resp.body, str) else resp.body.decode()
        assert "<h1" in html and "Hello world" in html
        assert "By Alice" in html
        assert "2026-11-02" in html
        assert ">python<" in html and ">web<" in html
        assert 'id="comments"' in html
        assert 'const postId = "p-1";' in html
        assert f"const MAX_COMMENT = {worker._BLOG_MAX_COMMENT};" in html

    async def test_only_published_posts_are_looked_up(self):
        db = RoutingDB(None)
        resp = await worker.render_blog_detail(_get("/blog/draft-post"), _env(db), "draft-post")
        assert resp.status == 404
        query = next(s for s in db.sql if "FROM blog_posts" in s)
        assert "p.status = 'published'" in query

    async def test_title_content_author_and_tags_are_escaped(self):
        evil = "<script>alert(1)</script>"
        row = await _post_row(title=evil, content=evil, tags=evil + ",ok",
                              author_name_enc=await worker.encrypt_aes(evil, ENC_KEY))
        resp = await worker.render_blog_detail(_get("/blog/x"), _env(RoutingDB(row)), "x")
        html = resp.body if isinstance(resp.body, str) else resp.body.decode()
        assert evil not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html

    async def test_the_post_id_cannot_break_out_of_the_script(self):
        row = await _post_row(id='</script><script>alert(1)//')
        resp = await worker.render_blog_detail(_get("/blog/x"), _env(RoutingDB(row)), "x")
        html = resp.body if isinstance(resp.body, str) else resp.body.decode()
        assert "</script><script>alert(1)" not in html

    def test_comment_script_escapes_user_text_and_uses_the_comment_api(self):
        script = worker._BLOG_COMMENTS_SCRIPT
        for field in ("c.author", "c.content", "c.id", "target.author"):
            assert f"esc({field})" in script, field
        assert "'/api/blog/posts/' + encodeURIComponent(postId) + '/comments" in script
        assert "'/api/blog/comments/' + encodeURIComponent(id) + '/approve'" in script
        assert "{{" not in script and "{%" not in script
        assert "localStorage.getItem('edu_token')" in script

    def test_a_reply_cannot_be_started_on_a_reply_or_a_pending_comment(self):
        script = worker._BLOG_COMMENTS_SCRIPT
        assert "token && !isReply && c.is_approved" in script

    async def test_a_legacy_post_page_still_404s_for_unknown_slugs(self):
        resp = await worker.render_blog_detail(_get("/blog/nope"), _env(RoutingDB(None)), "nope")
        assert resp.status == 404


class TestCommentListTellsTheReaderIfTheyModerate:
    async def _list(self, token, post):
        stmts = [make_stmt(first=post), make_stmt(all_results=[])]
        env = _env(MockDB(stmts))
        return await worker.api_list_blog_comments(_get("/api/blog/posts/p-1/comments", token), env, "p-1")

    async def test_public_reader_cannot_moderate(self):
        resp = await self._list(None, MockRow(author_id="a", status="published"))
        assert json.loads(resp.body)["can_moderate"] is False

    async def test_post_author_and_admin_can_moderate(self):
        post = MockRow(author_id="a", status="published")
        author = worker.create_token("a", "alice", "student", JWT_SECRET)
        admin = worker.create_token("z", "root", "admin", JWT_SECRET)
        assert json.loads((await self._list(author, post)).body)["can_moderate"] is True
        assert json.loads((await self._list(admin, post)).body)["can_moderate"] is True
        other = worker.create_token("b", "bob", "student", JWT_SECRET)
        assert json.loads((await self._list(other, post)).body)["can_moderate"] is False

from tests.helpers import json_request

class TestReviewFixes:
    """Answers to the review on PR #1305."""

    def test_the_community_list_checks_the_http_status(self):
        html = _file("blog.html")
        assert "if (!res.ok) { throw new Error('Request failed'); }" in html
        assert html.index("if (!res.ok)") < html.index("res.json()")

    def test_save_cannot_be_submitted_twice(self):
        html = _file("write.html")
        assert "if (saving) { return; }" in html
        assert "saveButton.disabled = true;" in html
        assert "saving = false;" in html and "finally {" in html

    def test_a_finished_save_does_not_close_a_newer_editor(self):
        html = _file("write.html")
        assert "if (editSession === session) { closeEditor(); }" in html
        assert html.count("editSession += 1;") == 2  # openEditor and closeEditor

    def test_the_write_page_loads_every_page_of_posts_and_comments(self):
        html = _file("write.html")
        assert f"const MAX_POST_LIST = {worker._BLOG_MAX_LIMIT};" in html
        assert f"const MAX_OFFSET = {worker._BLOG_MAX_OFFSET};" in html
        assert "'&offset=' + offset" in html
        assert "if (page.length < size) { break; }" in html
        assert "?mine=1&limit=50" not in html and "'/comments?limit='" not in html

    async def test_the_comment_script_loads_every_page(self):
        row = await _post_row()
        resp = await worker.render_blog_detail(_get("/blog/hello-world"), _env(RoutingDB(row)), "hello-world")
        html = resp.body if isinstance(resp.body, str) else resp.body.decode()
        assert f"const PAGE = {worker._BLOG_COMMENT_MAX_LIMIT};" in html
        assert f"const MAX_OFFSET = {worker._BLOG_MAX_OFFSET};" in html
        assert "'&offset=' + offset" in html
        assert "if (page.length < PAGE) { break; }" in html
        assert "__PAGE__" not in html and "__MAX_OFFSET__" not in html


class _LegacyDB(MockDB):
    """First statement is the lookup of old Django posts; the rest are no-ops that remember the INSERT."""

    def __init__(self, legacy_rows):
        super().__init__([make_stmt(all_results=legacy_rows)])
        self.inserted = []

    def prepare(self, sql):
        stmt = super().prepare(sql)
        if " ".join(sql.split()).startswith("INSERT INTO blog_posts"):
            self.inserted.append(stmt)
        return stmt


async def _legacy_row(title, pk, slug=""):
    fields = {"title": title}
    if slug:
        fields["slug"] = slug
    payload = json.dumps({"model": "web.BlogPost", "pk": pk, "fields": fields})
    return MockRow(payload=await worker.encrypt_aes(payload, ENC_KEY))


async def _create_post(title, db):
    token = worker.create_token("user-1", "alice", "student", JWT_SECRET)
    req = json_request("/api/blog/posts", {"title": title, "content": "Body"},
                       headers={"Authorization": f"Bearer {token}"}, method="POST")
    return await worker.api_create_blog_post(req, _env(db))


class TestNewPostsDoNotHideBehindOldOnes:
    async def test_a_title_matching_an_old_post_gets_a_different_address(self):
        db = _LegacyDB([await _legacy_row("Hello World", "7", slug="hello-world")])
        resp = await _create_post("Hello World", db)
        slug = json.loads(resp.body)["data"]["slug"]
        assert re.fullmatch(r"hello-world-[0-9a-f]{6}", slug)
        assert db.inserted[0].bind.call_args.args[1] == slug

    async def test_a_title_matching_an_old_title_without_a_slug_field_is_also_avoided(self):
        db = _LegacyDB([await _legacy_row("Hello World", "7")])
        slug = json.loads((await _create_post("Hello World", db)).body)["data"]["slug"]
        assert slug != "hello-world"

    async def test_a_title_equal_to_an_old_post_id_is_avoided(self):
        db = _LegacyDB([await _legacy_row("Something else", "42")])
        slug = json.loads((await _create_post("42", db)).body)["data"]["slug"]
        assert slug.startswith("42-")

    async def test_an_unrelated_title_keeps_its_plain_address(self):
        db = _LegacyDB([await _legacy_row("Hello World", "7", slug="hello-world")])
        slug = json.loads((await _create_post("Brand new idea", db)).body)["data"]["slug"]
        assert slug == "brand-new-idea"
