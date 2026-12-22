import json

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from python_avatars import Avatar as PyAvatar, AvatarStyle

from web.models import Avatar, Profile


class AvatarRenderingTests(TestCase):
    """Tests for python_avatars SVG rendering and Avatar model persistence."""

    def test_python_avatars_renders_valid_svg(self):
        avatar = PyAvatar(style=AvatarStyle.CIRCLE, background_color="#FFFFFF")
        svg = avatar.render()
        self.assertIn("<svg", svg)
        self.assertIn("</svg>", svg)

    def test_avatar_model_save_generates_svg(self):
        avatar = Avatar.objects.create(
            style="circle",
            background_color="#FFFFFF",
            top="short_flat",
            eyebrows="default",
            eyes="default",
            nose="default",
            mouth="default",
            facial_hair="none",
            skin_color="light",
            hair_color="#000000",
            accessory="none",
            clothing="hoodie",
            clothing_color="#0000FF",
        )
        self.assertTrue(avatar.svg)
        self.assertIn("<svg", avatar.svg)


class AvatarViewTests(TestCase):
    """Tests for avatar customization, preview, and profile picture endpoints."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="avataruser", email="avatar@example.com", password="password123"
        )
        self.profile, _ = Profile.objects.get_or_create(user=self.user)

    def test_customize_avatar_requires_login(self):
        response = self.client.get(reverse("customize_avatar"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url)

    def test_customize_avatar_get_creates_default_custom_avatar(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("customize_avatar"))
        self.assertEqual(response.status_code, 200)
        self.profile.refresh_from_db()
        self.assertIsNotNone(self.profile.custom_avatar)
        self.assertIn("<svg", self.profile.custom_avatar.svg)

    def test_preview_avatar_post_returns_svg_json(self):
        self.client.force_login(self.user)
        payload = {"style": "CIRCLE", "background_color": "#112233"}
        response = self.client.post(
            reverse("preview_avatar"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["success"])
        self.assertIn("<svg", data["avatar_svg"])

    def test_preview_avatar_get_returns_405(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("preview_avatar"))
        self.assertEqual(response.status_code, 405)
        self.assertFalse(response.json()["success"])

    def test_set_avatar_as_profile_pic_without_custom_avatar_redirects(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("set_avatar_as_profile_pic"))
        self.assertEqual(response.status_code, 302)
