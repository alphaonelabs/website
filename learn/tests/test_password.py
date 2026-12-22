"""
Tests for password hashing: hash_password(), verify_password().
"""

import base64
import hashlib
from tests.helpers import load_worker

worker = load_worker()


def _legacy_hash(password, username):
    """Old Base64-only format: PBKDF2-SHA256 with salt from username + pepper."""
    salt = hashlib.sha256(worker._PEPPER + username.encode("utf-8")).digest()
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, worker._PBKDF2_IT)
    return base64.b64encode(dk).decode("ascii")


def _django_hash(password, salt="djangosalt", iterations=1000, algorithm="pbkdf2_sha256"):
    digest = "sha1" if algorithm == "pbkdf2_sha1" else "sha256"
    dk = hashlib.pbkdf2_hmac(digest, password.encode("utf-8"), salt.encode("utf-8"), iterations)
    return f"{algorithm}${iterations}${salt}${base64.b64encode(dk).decode('ascii')}"


class TestHashPassword:
    def test_returns_string(self):
        assert isinstance(worker.hash_password("password", "alice"), str)

    def test_returns_non_empty(self):
        assert worker.hash_password("password", "alice") != ""

    def test_output_format(self):
        h = worker.hash_password("password", "alice")
        algorithm, iterations, salt, encoded = h.split("$")
        assert algorithm == "pbkdf2_sha256"
        assert int(iterations) == worker._PBKDF2_IT
        assert len(salt) == 32
        int(salt, 16)  # hex, should not raise
        assert len(base64.b64decode(encoded)) == 32

    def test_unique_salts(self):
        h1 = worker.hash_password("password123", "alice")
        h2 = worker.hash_password("password123", "alice")
        assert h1 != h2
        assert h1.split("$")[2] != h2.split("$")[2]

    def test_not_legacy_format(self):
        assert worker.is_legacy_password_hash(worker.hash_password("pw", "alice")) is False

    def test_different_passwords_differ(self):
        h1 = worker.hash_password("password1", "alice")
        h2 = worker.hash_password("password2", "alice")
        assert h1 != h2

    def test_same_password_different_users_differ(self):
        h1 = worker.hash_password("samepassword", "alice")
        h2 = worker.hash_password("samepassword", "bob")
        assert h1 != h2

    def test_empty_password_allowed(self):
        h = worker.hash_password("", "alice")
        assert isinstance(h, str) and h != ""

    def test_unicode_password(self):
        h = worker.hash_password("pässwörd!", "alice")
        assert isinstance(h, str)


class TestVerifyPassword:
    def test_correct_password_returns_true(self):
        stored = worker.hash_password("mypassword", "alice")
        assert worker.verify_password("mypassword", stored, "alice") is True

    def test_wrong_password_returns_false(self):
        stored = worker.hash_password("mypassword", "alice")
        assert worker.verify_password("wrongpassword", stored, "alice") is False

    def test_salt_does_not_depend_on_username(self):
        stored = worker.hash_password("mypassword", "alice")
        # The salt is stored in the hash, so the username is not needed.
        assert worker.verify_password("mypassword", stored, "bob") is True

    def test_each_unique_hash_verifies(self):
        h1 = worker.hash_password("mypassword", "alice")
        h2 = worker.hash_password("mypassword", "alice")
        assert worker.verify_password("mypassword", h1, "alice") is True
        assert worker.verify_password("mypassword", h2, "alice") is True

    def test_empty_password_correct(self):
        stored = worker.hash_password("", "alice")
        assert worker.verify_password("", stored, "alice") is True

    def test_empty_password_incorrect(self):
        stored = worker.hash_password("", "alice")
        assert worker.verify_password("notempty", stored, "alice") is False

    def test_case_sensitive(self):
        stored = worker.hash_password("Password", "alice")
        assert worker.verify_password("password", stored, "alice") is False

    def test_empty_or_missing_stored_returns_false(self):
        assert worker.verify_password("mypassword", "", "alice") is False
        assert worker.verify_password("mypassword", None, "alice") is False


class TestVerifyLegacyPassword:
    def test_correct_password_returns_true(self):
        stored = _legacy_hash("mypassword", "alice")
        assert worker.verify_password("mypassword", stored, "alice") is True

    def test_wrong_password_returns_false(self):
        stored = _legacy_hash("mypassword", "alice")
        assert worker.verify_password("wrongpassword", stored, "alice") is False

    def test_wrong_username_returns_false(self):
        stored = _legacy_hash("mypassword", "alice")
        assert worker.verify_password("mypassword", stored, "bob") is False

    def test_detected_as_legacy(self):
        assert worker.is_legacy_password_hash(_legacy_hash("mypassword", "alice")) is True

    def test_empty_is_not_legacy(self):
        assert worker.is_legacy_password_hash("") is False
        assert worker.is_legacy_password_hash(None) is False


class TestVerifyDjangoPassword:
    def test_sha256_correct_password_returns_true(self):
        stored = _django_hash("mypassword")
        assert worker.verify_password("mypassword", stored, "alice") is True

    def test_sha256_wrong_password_returns_false(self):
        stored = _django_hash("mypassword")
        assert worker.verify_password("wrongpassword", stored, "alice") is False

    def test_sha1_correct_password_returns_true(self):
        stored = _django_hash("mypassword", algorithm="pbkdf2_sha1")
        assert worker.verify_password("mypassword", stored, "alice") is True

    def test_unknown_algorithm_returns_false(self):
        stored = _django_hash("mypassword").replace("pbkdf2_sha256", "argon2", 1)
        assert worker.verify_password("mypassword", stored, "alice") is False

    def test_not_detected_as_legacy(self):
        assert worker.is_legacy_password_hash(_django_hash("mypassword")) is False
