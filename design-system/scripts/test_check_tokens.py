"""Regression tests for the design-system token check."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import check_tokens


class TokenCheckTests(unittest.TestCase):
    def setUp(self):
        self.css = check_tokens.CSS_PATH.read_text(encoding="utf-8")
        self.tokens = json.loads(check_tokens.TOKENS_PATH.read_text(encoding="utf-8"))

    def check(self, css):
        with tempfile.TemporaryDirectory() as directory:
            css_path = Path(directory) / "brand.css"
            css_path.write_text(css, encoding="utf-8")
            tokens_path = Path(directory) / "tokens.json"
            tokens_path.write_text(json.dumps(self.tokens), encoding="utf-8")
            output = io.StringIO()
            with (
                patch.multiple(check_tokens, CSS_PATH=css_path, TOKENS_PATH=tokens_path),
                contextlib.redirect_stdout(output),
            ):
                result = check_tokens.main()
            return result, output.getvalue()

    def test_current_tokens_are_in_sync(self):
        self.assertEqual(self.check(self.css)[0], 0)

    def test_rejects_a_commented_out_token(self):
        result, output = self.check(
            self.css.replace("--a1-red: #d92d20;", "/* --a1-red: #d92d20; */")
        )
        self.assertEqual(result, 1)
        self.assertIn("Missing CSS token --a1-red", output)

    def test_rejects_a_missing_json_token(self):
        del self.tokens["color"]["red"]
        result, output = self.check(self.css)
        self.assertEqual(result, 1)
        self.assertIn("Missing tokens.json color.red", output)

    def test_rejects_a_reference_cycle(self):
        variables = {"first": "var(--second)", "second": "var(--first) x"}
        resolved = check_tokens.resolve("var(--first)", variables)
        self.assertIn("var(--first)", resolved)

        css = self.css.replace("--a1-red: #d92d20;", "--a1-red: var(--a1-red) x;")
        result, output = self.check(css)
        self.assertEqual(result, 1)
        self.assertIn("CSS --a1-red is not a hex color", output)

    def test_resolves_repeated_acyclic_references(self):
        variables = {"first": "var(--second)", "second": "#abcdef"}
        result = check_tokens.resolve("var(--first) var(--first)", variables)
        self.assertEqual(result, "#abcdef #abcdef")

    def test_detects_drift_in_each_theme_variant(self):
        for selector, value, label in (
            (':root', "--a1-border: var(--a1-gray-300);", "base light"),
            ('[data-a1-theme="light"]', "--a1-border: var(--a1-gray-300);", "selected light"),
            (':root:not([data-a1-theme="light"])', "--a1-border: #383838;", "system dark"),
            ('[data-a1-theme="dark"]', "--a1-border: #383838;", "selected dark"),
        ):
            with self.subTest(theme=label):
                before, block = self.css.split(selector + " {", 1)
                css = before + selector + " {" + block.replace(value, "--a1-border: #123456;", 1)
                result, output = self.check(css)
                self.assertEqual(result, 1)
                self.assertIn(f"Theme mismatch ({label})", output)

    def test_rejects_unmapped_root_colors_and_aliases(self):
        for value in ("#abcdef", "var(--a1-gold)", "rgb(255 255 255)"):
            with self.subTest(value=value):
                css = self.css.replace(":root {", f":root {{\n  --a1-extra: {value};", 1)
                result, output = self.check(css)
                self.assertEqual(result, 1)
                self.assertIn("Unmapped CSS color --a1-extra", output)
