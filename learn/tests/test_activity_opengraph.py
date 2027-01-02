"""
Tests for activity OpenGraph previews, Twitter card metadata, and dynamic SVG banner.
"""

from pathlib import Path
from unittest.mock import AsyncMock

from tests.helpers import (
    MockDB,
    MockRequest,
    MockRow,
    load_worker,
    make_env,
    make_stmt,
)

worker = load_worker()
_PUBLIC_DIR = Path(__file__).parent.parent / "public"
_ENC_KEY = "test-encryption-key"


def _wire_real_static_templates(env):
    async def _get_asset(key, _mode="text"):
        target = _PUBLIC_DIR / key.lstrip("/")
        if target.is_file():
            return target.read_text(encoding="utf-8")
        return None

    getattr(env, "__STATIC_CONTENT").get = AsyncMock(side_effect=_get_asset)


class _PageDB(MockDB):
    """Answers the page's status lookup; every other query follows the listed order."""

    def __init__(self, stmts, act_row):
        super().__init__(stmts)
        self._act_row = act_row

    def prepare(self, sql):
        if sql.startswith("SELECT status FROM activities"):
            return make_stmt(first=self._act_row)
        return super().prepare(sql)


async def _activity_db(
    *,
    act_id="act-py-1",
    slug="python-for-beginners",
    title="Python for Beginners",
    description="Learn Python from scratch with hands-on labs.",
    host_name="Alice Chen",
    image_url="",
    atype="course",
    fmt="live",
    price_cents=4900,
    found_by_slug=True,
):
    enc_desc = await worker.encrypt_aes(description, _ENC_KEY) if description else ""
    enc_host = await worker.encrypt_aes(host_name, _ENC_KEY) if host_name else ""

    act_row = MockRow(
        id=act_id,
        title=title,
        description=enc_desc,
        learning_objectives="",
        prerequisites="",
        type=atype,
        format=fmt,
        schedule_type="ongoing",
        status="published",
        slug=slug,
        image_url=image_url,
        price_cents=price_cents,
        price_currency="USD",
        max_students=30,
        invite_only=0,
        allow_individual_sessions=0,
        subject_id="",
        level="Beginner",
        is_featured=1,
        legacy_metadata="",
        host_name_enc=enc_host,
        host_uid="usr-alice",
        created_at="2026-01-01T00:00:00Z",
    )

    stmts = []
    if found_by_slug:
        stmts.append(make_stmt(first=act_row))
    else:
        stmts.append(make_stmt(first=None))
        stmts.append(make_stmt(first=act_row))
    stmts.extend([
        make_stmt(all_results=[]),  # sessions
        make_stmt(all_results=[MockRow(name="Python")]),  # tags
        make_stmt(first=MockRow(cnt=12)),  # enrollments
        make_stmt(first=MockRow(cnt=3)),  # interest
    ])
    return _PageDB(stmts, act_row)


class TestActivityOpenGraphSSR:
    async def test_slug_route_injects_og_and_twitter_meta_with_banner_fallback(self):
        worker._STATIC_TEXT_CACHE.clear()
        db = await _activity_db(image_url="")
        env = make_env(db=db, enc_key=_ENC_KEY)
        _wire_real_static_templates(env)

        req = MockRequest(
            method="GET",
            url="https://learn.alphaonelabs.com/activity/python-for-beginners",
        )
        resp = await worker._dispatch(req, env)

        assert resp.status == 200
        body = resp.body
        assert "<title>Python for Beginners - Alpha One Labs</title>" in body
        assert '<meta name="description" content="Hosted by Alice Chen · Learn Python from scratch with hands-on labs." />' in body
        assert '<link rel="canonical" href="https://learn.alphaonelabs.com/activity/python-for-beginners" />' in body
        assert '<meta property="og:title" content="Python for Beginners - Alpha One Labs" />' in body
        assert '<meta property="og:description" content="Hosted by Alice Chen · Learn Python from scratch with hands-on labs." />' in body
        assert '<meta property="og:image" content="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png?v=' in body
        assert '<meta property="og:image:type" content="image/png" />' in body
        assert '<meta name="twitter:card" content="summary_large_image" />' in body
        assert '<meta name="twitter:title" content="Python for Beginners - Alpha One Labs" />' in body
        assert '<meta name="twitter:description" content="Hosted by Alice Chen · Learn Python from scratch with hands-on labs." />' in body
        assert '<meta name="twitter:image" content="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png?v=' in body
        assert '<meta name="author" content="Alice Chen" />' in body
        assert 'id="server-activity-detail-data"' in body
        # Context cache prevents duplicate D1 queries across activity_meta, activity_social_meta, activity_detail_json
        assert db._idx == 5

    async def test_slug_route_uses_r2_course_image_for_og_image(self):
        worker._STATIC_TEXT_CACHE.clear()
        db = await _activity_db(image_url="/media/courses/python-cover.png")
        env = make_env(db=db, enc_key=_ENC_KEY)
        _wire_real_static_templates(env)

        req = MockRequest(
            method="GET",
            url="https://learn.alphaonelabs.com/activity/python-for-beginners",
        )
        resp = await worker._dispatch(req, env)

        assert resp.status == 200
        body = resp.body
        assert '<meta property="og:image" content="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png?v=' in body
        assert '<meta name="twitter:image" content="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png?v=' in body
        assert '<meta property="og:image:type" content="image/png" />' in body

    async def test_query_slug_route_injects_dynamic_meta(self):
        worker._STATIC_TEXT_CACHE.clear()
        db = await _activity_db(
            act_id="act-js-2",
            slug="js-meetup",
            title="JS Meetup",
            description="Monthly JavaScript talk",
            host_name="Bob Martinez",
            image_url="courses/js.jpg",
        )
        env = make_env(db=db, enc_key=_ENC_KEY)
        _wire_real_static_templates(env)

        req = MockRequest(
            method="GET",
            url="http://127.0.0.1:8787/activity?slug=js-meetup",
        )
        resp = await worker._dispatch(req, env)

        assert resp.status == 200
        body = resp.body
        assert '<meta property="og:title" content="JS Meetup - Alpha One Labs" />' in body
        assert '<meta property="og:url" content="http://127.0.0.1:8787/activity/js-meetup" />' in body
        assert '<meta property="og:image" content="http://127.0.0.1:8787/activity/js-meetup/og-image.png?v=' in body

    async def test_not_found_activity_renders_safe_fallback_meta(self):
        worker._STATIC_TEXT_CACHE.clear()
        db = MockDB([make_stmt(first=None), make_stmt(first=None)])
        env = make_env(db=db, enc_key=_ENC_KEY)
        _wire_real_static_templates(env)

        req = MockRequest(
            method="GET",
            url="https://learn.alphaonelabs.com/activity/missing-course",
        )
        resp = await worker._dispatch(req, env)

        assert resp.status == 404
        body = resp.body
        assert "<title>Activity Details - Alpha One Labs</title>" in body
        assert '<meta property="og:title" content="Activity Details - Alpha One Labs" />' in body
        assert '<meta property="og:image" content="https://learn.alphaonelabs.com/images/logo.png" />' in body

    async def test_escapes_html_and_rejects_unsafe_image_urls(self):
        worker._STATIC_TEXT_CACHE.clear()
        db = await _activity_db(
            title='Learn "Python" <Fast> {% evil %}',
            description='Intro & {{ secrets }}',
            host_name='Alice "A1"',
            image_url="javascript:alert(1)",
        )
        env = make_env(db=db, enc_key=_ENC_KEY)
        _wire_real_static_templates(env)

        req = MockRequest(
            method="GET",
            url="https://learn.alphaonelabs.com/activity/python-for-beginners",
        )
        resp = await worker._dispatch(req, env)

        assert resp.status == 200
        body = resp.body
        head_html = body.split("</head>", 1)[0]
        assert "&quot;Python&quot; &lt;Fast&gt;" in head_html
        assert "<Fast>" not in head_html
        assert "javascript:alert(1)" not in head_html
        assert '<meta property="og:image" content="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.svg?v=' in head_html
        json_block = body.split('id="server-activity-detail-data" type="application/json">', 1)[1].split("</script>", 1)[0]
        assert "{\\u0025 evil %}" in json_block
        assert "{\\u007b secrets }}" in json_block
        import json as _json
        parsed_json = _json.loads(json_block)
        assert parsed_json["activity"]["description"] == "Intro & {{ secrets }}"


class TestActivityOgBannerSvg:
    async def test_svg_banner_links_to_r2_course_image(self):
        db = await _activity_db(image_url="/media/courses/python-cover.png")
        env = make_env(db=db, enc_key=_ENC_KEY)

        req = MockRequest(
            method="GET",
            url="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.svg",
        )
        resp = await worker._dispatch(req, env)

        assert resp.status == 200
        assert resp.headers.get("Content-Type") == "image/svg+xml; charset=utf-8"
        assert 'viewBox="0 0 1200 630"' in resp.body
        assert "PYTHON FOR BEGINNERS" in resp.body
        assert "Barlow Condensed" in resp.body
        assert "JetBrains Mono" in resp.body
        assert "Inter" in resp.body
        assert "Hosted by Alice Chen" in resp.body
        assert "USD 49.00" in resp.body
        defs_part, body_part = resp.body.split("</defs>", 1)
        assert '<linearGradient id="og-scrim"' in defs_part
        assert "<image " not in defs_part
        assert '<image href="https://learn.alphaonelabs.com/media/courses/python-cover.png" x="0" y="0" width="1200" height="630"' in body_part
        assert 'fill="url(#og-scrim)"' in body_part

    async def test_svg_banner_without_cover_image_uses_default_backdrop(self):
        db = await _activity_db(image_url="", price_cents=0)
        env = make_env(db=db, enc_key=_ENC_KEY)

        req = MockRequest(
            method="GET",
            url="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.svg",
        )
        resp = await worker._dispatch(req, env)

        assert resp.status == 200
        assert '<image href="https://learn.alphaonelabs.com/images/features/study_groups.jpg"' in resp.body
        assert "FREE" in resp.body
        assert "ALPHA ONE LABS" in resp.body

    async def test_svg_banner_head_returns_200_headers_only(self):
        db = await _activity_db(image_url="")
        env = make_env(db=db, enc_key=_ENC_KEY)

        req = MockRequest(
            method="HEAD",
            url="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.svg",
        )
        resp = await worker._dispatch(req, env)
        assert resp.status == 200
        assert resp.headers.get("Content-Type") == "image/svg+xml; charset=utf-8"
        assert resp.body == ""

    async def test_svg_banner_unknown_activity_returns_404(self):
        db = MockDB([make_stmt(first=None), make_stmt(first=None)])
        env = make_env(db=db, enc_key=_ENC_KEY)

        req = MockRequest(
            method="GET",
            url="https://learn.alphaonelabs.com/activity/unknown/og-image.svg",
        )
        resp = await worker._dispatch(req, env)
        assert resp.status == 404

    async def test_png_banner_returns_valid_png(self):
        db = await _activity_db(image_url="")
        env = make_env(db=db, enc_key=_ENC_KEY)

        req = MockRequest(
            method="GET",
            url="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png",
        )
        resp = await worker._dispatch(req, env)

        assert resp.status == 200
        assert resp.headers.get("Content-Type") == "image/png"
        assert resp.body.startswith(b"\x89PNG\r\n\x1a\n")
        assert resp.body[25] == 2

    async def test_png_banner_unsupported_cover_falls_back_to_prebaked_backdrop(self):
        from unittest.mock import MagicMock

        webp_bytes = b"RIFF\x18\x00\x00\x00WEBPVP8 \x0c\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
        bucket = MagicMock()
        bucket.get = AsyncMock(return_value=MockRow(body=webp_bytes))

        db = await _activity_db(image_url="/media/courses/cover.webp")
        env = make_env(db=db, enc_key=_ENC_KEY)
        env.MY_BUCKET = bucket

        resp = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png"),
            env,
        )
        assert resp.status == 200
        assert resp.headers.get("Content-Type") == "image/png"
        assert resp.body.startswith(b"\x89PNG\r\n\x1a\n")
        assert resp.body[25] == 2

    async def test_png_banner_embeds_r2_jpeg_and_png_backdrops(self):
        import struct
        import zlib
        from unittest.mock import MagicMock

        def _extract_rgb_pixel(png_bytes: bytes, px: int, py: int):
            pos = 8
            w = h = color_type = 0
            palette = None
            idat = bytearray()
            while pos + 8 <= len(png_bytes):
                length = struct.unpack(">I", png_bytes[pos : pos + 4])[0]
                ctype = png_bytes[pos + 4 : pos + 8]
                chunk = png_bytes[pos + 8 : pos + 8 + length]
                pos += 12 + length
                if ctype == b"IHDR":
                    w, h, _, color_type, _, _, _ = struct.unpack(">IIBBBBB", chunk[:13])
                elif ctype == b"PLTE":
                    palette = chunk
                elif ctype == b"IDAT":
                    idat.extend(chunk)
                elif ctype == b"IEND":
                    break
            raw = zlib.decompress(bytes(idat))
            bpp = 3 if color_type == 2 else 1
            stride = w * bpp
            row = raw[py * (stride + 1) + 1 : py * (stride + 1) + 1 + stride]
            if color_type == 2:
                return tuple(row[px * 3 : px * 3 + 3])
            pi = row[px]
            return tuple(palette[pi * 3 : pi * 3 + 3])

        resp_default = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png"),
            make_env(db=await _activity_db(image_url=""), enc_key=_ENC_KEY),
        )
        assert resp_default.status == 200
        default_bg_px = _extract_rgb_pixel(resp_default.body, 1050, 300)

        jpg_path = _PUBLIC_DIR / "images" / "features" / "study_groups.jpg"
        jpg_bytes = jpg_path.read_bytes()

        bucket = MagicMock()
        bucket.get = AsyncMock(return_value=MockRow(body=jpg_bytes))

        db = await _activity_db(image_url="/media/courses/study.jpg")
        env = make_env(db=db, enc_key=_ENC_KEY)
        env.MY_BUCKET = bucket

        resp_jpg = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png"),
            env,
        )
        assert resp_jpg.status == 200
        assert resp_jpg.headers.get("Content-Type") == "image/png"
        assert resp_jpg.body.startswith(b"\x89PNG\r\n\x1a\n")
        # IHDR color_type at offset 25 is 2 (RGB) when backdrop is composited
        assert resp_jpg.body[25] == 2
        assert resp_jpg.body != resp_default.body
        jpg_bg_px = _extract_rgb_pixel(resp_jpg.body, 1050, 300)
        assert jpg_bg_px != default_bg_px

        # Also test PNG cover image in R2
        ihdr = struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0)
        raw = b"".join(b"\x00" + b"\x40\x80\xc0" * 4 for _ in range(4))
        def _c(t, d):
            return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
        tiny_png = b"\x89PNG\r\n\x1a\n" + _c(b"IHDR", ihdr) + _c(b"IDAT", zlib.compress(raw)) + _c(b"IEND", b"")

        bucket_png = MagicMock()
        bucket_png.get = AsyncMock(return_value=MockRow(body=tiny_png))
        env_png = make_env(db=await _activity_db(image_url="/media/courses/tiny.png"), enc_key=_ENC_KEY)
        env_png.MY_BUCKET = bucket_png

        resp_png = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png"),
            env_png,
        )
        assert resp_png.status == 200
        assert resp_png.body.startswith(b"\x89PNG\r\n\x1a\n")
        assert resp_png.body[25] == 2
        assert resp_png.body != resp_default.body
        assert resp_png.body != resp_jpg.body
        png_bg_px = _extract_rgb_pixel(resp_png.body, 1050, 300)
        # Cover is solid (0x40, 0x80, 0xC0); scrim preserves strong B > G > R channel order
        assert png_bg_px[2] > png_bg_px[1] > png_bg_px[0]
        assert png_bg_px != default_bg_px
        assert png_bg_px != jpg_bg_px

    async def test_png_banner_head_returns_200_headers_only(self):
        db = await _activity_db(image_url="")
        env = make_env(db=db, enc_key=_ENC_KEY)

        req = MockRequest(
            method="HEAD",
            url="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png",
        )
        resp = await worker._dispatch(req, env)
        assert resp.status == 200
        assert resp.headers.get("Content-Type") == "image/png"
        assert resp.body == ""

    async def test_accented_title_uses_png_and_normalizes_glyphs(self):
        worker._STATIC_TEXT_CACHE.clear()
        db_accented = await _activity_db(title="José’s Café", host_name="María")
        db_plain = await _activity_db(title="Jose's Cafe", host_name="Maria")
        env_a = make_env(db=db_accented, enc_key=_ENC_KEY)
        env_p = make_env(db=db_plain, enc_key=_ENC_KEY)
        _wire_real_static_templates(env_a)

        html_resp = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/activity/python-for-beginners"),
            env_a,
        )
        assert html_resp.status == 200
        assert '<meta property="og:image" content="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png?v=' in html_resp.body

        # Re-seed mock DB for PNG render
        db_accented_png = await _activity_db(title="José’s Café", host_name="María")
        resp_a = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png"),
            make_env(db=db_accented_png, enc_key=_ENC_KEY),
        )
        resp_p = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png"),
            env_p,
        )
        assert resp_a.status == 200
        assert resp_a.body == resp_p.body

    async def test_non_latin_title_uses_svg_og_image_and_png_fallback_is_consistent(self):
        worker._STATIC_TEXT_CACHE.clear()
        db_cjk = await _activity_db(title="学习编程", host_name="Alice Chen")
        env_cjk = make_env(db=db_cjk, enc_key=_ENC_KEY)
        _wire_real_static_templates(env_cjk)

        html_resp = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/activity/python-for-beginners"),
            env_cjk,
        )
        assert html_resp.status == 200
        assert '<meta property="og:image" content="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.svg?v=' in html_resp.body
        assert '<meta property="og:image:type" content="image/svg+xml" />' in html_resp.body

        svg_resp = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.svg"),
            make_env(db=await _activity_db(title="学习编程", host_name="Alice Chen"), enc_key=_ENC_KEY),
        )
        assert svg_resp.status == 200
        assert "学习编程" in svg_resp.body

        png_cjk = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png"),
            make_env(db=await _activity_db(title="学习编程", host_name="Alice Chen"), enc_key=_ENC_KEY),
        )
        png_q = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png"),
            make_env(db=await _activity_db(title="????", host_name="Alice Chen"), enc_key=_ENC_KEY),
        )
        assert png_cjk.status == 200
        assert png_cjk.body == png_q.body

        # Non-Latin title with raster R2 cover advertises raster cover for X/OG cards, while SVG cover falls back to SVG banner
        db_cjk_jpg = await _activity_db(title="学习编程", image_url="/media/courses/cover.jpg")
        env_cjk_jpg = make_env(db=db_cjk_jpg, enc_key=_ENC_KEY)
        _wire_real_static_templates(env_cjk_jpg)
        resp_jpg_meta = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/activity/python-for-beginners"),
            env_cjk_jpg,
        )
        assert '<meta property="og:image" content="https://learn.alphaonelabs.com/media/courses/cover.jpg" />' in resp_jpg_meta.body
        assert '<meta name="twitter:image" content="https://learn.alphaonelabs.com/media/courses/cover.jpg" />' in resp_jpg_meta.body
        assert 'og:image:type' not in resp_jpg_meta.body

        db_cjk_svg = await _activity_db(title="学习编程", image_url="/media/courses/cover.svg")
        env_cjk_svg = make_env(db=db_cjk_svg, enc_key=_ENC_KEY)
        _wire_real_static_templates(env_cjk_svg)
        resp_svg_meta = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/activity/python-for-beginners"),
            env_cjk_svg,
        )
        assert '<meta property="og:image" content="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.svg?v=' in resp_svg_meta.body

    async def test_png_decoder_bounds_decompression_and_handles_transparency_and_bad_jpeg(self):
        import struct
        import zlib
        from unittest.mock import MagicMock

        def _chunk(t: bytes, d: bytes) -> bytes:
            return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

        # 1. Bound PNG inflation: 1x1 declared PNG expanding beyond expected scanline length must be rejected
        bomb_idat = zlib.compress(b"\x00" * (256 * 1024))
        bomb_png = (
            b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + _chunk(b"IDAT", bomb_idat)
            + _chunk(b"IEND", b"")
        )
        assert worker._decode_png_rgb(bomb_png) is None

        # 2. Color type 4 (gray+alpha) transparent pixel matches background value 8
        ga_png = (
            b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 4, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(b"\x00\xff\x00"))
            + _chunk(b"IEND", b"")
        )
        assert worker._decode_png_rgb(ga_png) == (1, 1, bytearray([8, 8, 8]))

        # 3. Color type 3 (indexed + tRNS) transparent palette entry composited to 8
        pal_png = (
            b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 1, 8, 3, 0, 0, 0))
            + _chunk(b"PLTE", b"\xff\xff\xff\x64\xc8\x32")
            + _chunk(b"tRNS", b"\x00\xff")
            + _chunk(b"IDAT", zlib.compress(b"\x00\x00\x01"))
            + _chunk(b"IEND", b"")
        )
        assert worker._decode_png_rgb(pal_png) == (2, 1, bytearray([8, 8, 8, 100, 200, 50]))

        # 4. Color type 2 (RGB + tRNS) transparent color key composited to 8
        rgb_trns_png = (
            b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 1, 8, 2, 0, 0, 0))
            + _chunk(b"tRNS", struct.pack(">HHH", 255, 0, 255))
            + _chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\xff\x10\x20\x30"))
            + _chunk(b"IEND", b"")
        )
        assert worker._decode_png_rgb(rgb_trns_png) == (2, 1, bytearray([8, 8, 8, 16, 32, 48]))

        # 5. Malformed JPEG segment returns None cleanly and GET/HEAD keep 200 banner responses
        bad_jpg = b"\xff\xd8\xff\xdb\x00\x03\x10"
        assert worker._decode_activity_image_rgb(bad_jpg) is None
        bucket = MagicMock()
        bucket.get = AsyncMock(return_value=MockRow(body=bad_jpg))
        env = make_env(db=await _activity_db(image_url="/media/courses/bad.jpg"), enc_key=_ENC_KEY)
        env.MY_BUCKET = bucket
        get_resp = await worker._dispatch(
            MockRequest(method="GET", url="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png"),
            env,
        )
        assert get_resp.status == 200
        assert get_resp.body.startswith(b"\x89PNG\r\n\x1a\n")
        head_resp = await worker._dispatch(
            MockRequest(method="HEAD", url="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png"),
            make_env(db=await _activity_db(image_url="/media/courses/bad.jpg"), enc_key=_ENC_KEY),
        )
        assert head_resp.status == 200

        # 6. Oversized 4096x4096 RGBA PNG is rejected by buffer budget before inflation
        oversized_png = (
            b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", 4096, 4096, 8, 6, 0, 0, 0))
            + _chunk(b"IDAT", b"\x78\x9c\x03\x00\x00\x00\x00\x01")
            + _chunk(b"IEND", b"")
        )
        assert worker._decode_png_rgb(oversized_png) is None

        # 7. JPEG with restart marker (0xFFD0) inside scan is rejected cleanly
        rst_jpg = (
            b"\xff\xd8"
            b"\xff\xc0\x00\x0b\x08\x00\x08\x00\x08\x01\x01\x11\x00"
            b"\xff\xc4\x00\x14\x00\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00\x00\xff\xd0\x00\xff\xd9"
        )
        assert worker._decode_jpeg_dc_rgb(rst_jpg) is None

    async def test_png_banner_wraps_overlong_words_within_bounds(self):
        import struct
        import zlib

        req = MockRequest(method="GET", url="https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.png")
        payload = {
            "activity": {
                "id": "act-py-1",
                "slug": "python-for-beginners",
                "title": "W" * 60,
                "description": "W" * 80,
                "type": "course",
                "format": "live",
                "price_cents": 4900,
                "price_currency": "USD",
                "image_url": "",
                "host_name": "Alice Chen",
            }
        }
        png_bytes = worker._build_activity_og_png(req, payload, prebaked_bg=False)
        pos = 8
        w = h = color_type = 0
        idat = bytearray()
        while pos + 8 <= len(png_bytes):
            length = struct.unpack(">I", png_bytes[pos : pos + 4])[0]
            ctype = png_bytes[pos + 4 : pos + 8]
            chunk = png_bytes[pos + 8 : pos + 8 + length]
            pos += 12 + length
            if ctype == b"IHDR":
                w, h, _, color_type, _, _, _ = struct.unpack(">IIBBBBB", chunk[:13])
            elif ctype == b"IDAT":
                idat.extend(chunk)
            elif ctype == b"IEND":
                break
        assert color_type == 3
        raw = zlib.decompress(bytes(idat))
        stride = w + 1
        # Text area x <= 64 + 680 = 744; x >= 760 across title/desc band must remain palette index 0 (bg)
        for py in range(170, 440):
            row = raw[py * stride + 1 : (py + 1) * stride]
            assert all(b == 0 for b in row[760:1000])
        # Title switches to 3 lines of d52 (y=172..328) inside x=64..744
        assert any(
            b != 0
            for py in range(172, 340)
            for b in raw[py * stride + 1 + 64 : py * stride + 1 + 744]
        )

    def test_page_view_skips_og_image_svg_and_png(self):
        env = make_env()
        for ext in ("svg", "png"):
            req = MockRequest(
                method="GET",
                url=f"https://learn.alphaonelabs.com/activity/python-for-beginners/og-image.{ext}",
                headers={"User-Agent": "Mozilla/5.0"},
            )
            assert worker._page_view_path(req, env) is None
