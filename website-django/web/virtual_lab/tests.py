import json
from unittest.mock import MagicMock, patch

import requests
from django.test import TestCase
from django.urls import reverse

from web.virtual_lab.views import build_virtual_lab_subjects


class VirtualLabViewsTests(TestCase):
    """Tests for virtual_lab pages, navigation metadata, and code evaluation."""

    def test_build_virtual_lab_subjects_structure(self):
        subjects = build_virtual_lab_subjects()
        keys = [s["key"] for s in subjects]
        self.assertEqual(keys, ["physics", "chemistry"])
        for subject in subjects:
            self.assertGreaterEqual(len(subject["labs"]), 5)

    def test_virtual_lab_pages_render_successfully(self):
        url_names = [
            "virtual_lab:virtual_lab_home",
            "virtual_lab:physics_home",
            "virtual_lab:physics_pendulum",
            "virtual_lab:physics_projectile",
            "virtual_lab:physics_inclined",
            "virtual_lab:physics_mass_spring",
            "virtual_lab:physics_electrical_circuit",
            "virtual_lab:chemistry_home",
            "virtual_lab:titration",
            "virtual_lab:reaction_rate",
            "virtual_lab:solubility",
            "virtual_lab:precipitation",
            "virtual_lab:ph_indicator",
            "virtual_lab:code_editor",
        ]
        for url_name in url_names:
            with self.subTest(url_name=url_name):
                response = self.client.get(reverse(url_name))
                self.assertEqual(response.status_code, 200)

    def test_evaluate_code_get_returns_405(self):
        response = self.client.get(reverse("virtual_lab:evaluate_code"))
        self.assertEqual(response.status_code, 405)

    @patch("web.virtual_lab.views.requests.post")
    def test_evaluate_code_success(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "language": "python",
            "version": "3.12.0",
            "run": {"stdout": "hello world\n", "stderr": ""},
        }
        mock_post.return_value = mock_resp

        response = self.client.post(
            reverse("virtual_lab:evaluate_code"),
            data=json.dumps({"code": "print('hello world')", "language": "python", "stdin": ""}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"stdout": "hello world\n", "stderr": ""})
        mock_post.assert_called_once()

    @patch("web.virtual_lab.views.requests.post", side_effect=requests.RequestException("timeout"))
    def test_evaluate_code_upstream_error_returns_502(self, _mock_post):
        response = self.client.post(
            reverse("virtual_lab:evaluate_code"),
            data=json.dumps({"code": "print(1)", "language": "python"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 502)
        self.assertIn("unavailable", response.json()["stderr"].lower())
