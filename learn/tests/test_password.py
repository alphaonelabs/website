"""
Tests for password hashing: make_password_hash(), check_password().
"""

import base64
import hashlib

import pytest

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
    async def test_returns_string(self):
        assert isinstance(await worker.make_password_hash("password", "alice"), str)

    async def test_returns_non_empty(self):
        assert await worker.make_password_hash("password", "alice") != ""

    async def test_output_format(self):
        h = await worker.make_password_hash("password", "alice")
        algorithm, iterations, salt, encoded = h.split("$")
        assert algorithm == "pbkdf2_sha256"
        assert int(iterations) == worker._PBKDF2_IT
        assert len(salt) == 32
        int(salt, 16)  # hex, should not raise
        assert len(base64.b64decode(encoded)) == 32

    async def test_unique_salts(self):
        h1 = await worker.make_password_hash("password123", "alice")
        h2 = await worker.make_password_hash("password123", "alice")
        assert h1 != h2
        assert h1.split("$")[2] != h2.split("$")[2]

    async def test_not_legacy_format(self):
        assert worker.is_legacy_password_hash(await worker.make_password_hash("pw", "alice")) is False

    async def test_different_passwords_differ(self):
        h1 = await worker.make_password_hash("password1", "alice")
        h2 = await worker.make_password_hash("password2", "alice")
        assert h1 != h2

    async def test_same_password_different_users_differ(self):
        h1 = await worker.make_password_hash("samepassword", "alice")
        h2 = await worker.make_password_hash("samepassword", "bob")
        assert h1 != h2

    async def test_empty_password_allowed(self):
        h = await worker.make_password_hash("", "alice")
        assert isinstance(h, str) and h != ""

    async def test_unicode_password(self):
        h = await worker.make_password_hash("pässwörd!", "alice")
        assert isinstance(h, str)


class TestVerifyPassword:
    async def test_correct_password_returns_true(self):
        stored = await worker.make_password_hash("mypassword", "alice")
        assert await worker.check_password("mypassword", stored, "alice") is True

    async def test_wrong_password_returns_false(self):
        stored = await worker.make_password_hash("mypassword", "alice")
        assert await worker.check_password("wrongpassword", stored, "alice") is False

    async def test_salt_does_not_depend_on_username(self):
        stored = await worker.make_password_hash("mypassword", "alice")
        # The salt is stored in the hash, so the username is not needed.
        assert await worker.check_password("mypassword", stored, "bob") is True

    async def test_each_unique_hash_verifies(self):
        h1 = await worker.make_password_hash("mypassword", "alice")
        h2 = await worker.make_password_hash("mypassword", "alice")
        assert await worker.check_password("mypassword", h1, "alice") is True
        assert await worker.check_password("mypassword", h2, "alice") is True

    async def test_empty_password_correct(self):
        stored = await worker.make_password_hash("", "alice")
        assert await worker.check_password("", stored, "alice") is True

    async def test_empty_password_incorrect(self):
        stored = await worker.make_password_hash("", "alice")
        assert await worker.check_password("notempty", stored, "alice") is False

    async def test_case_sensitive(self):
        stored = await worker.make_password_hash("Password", "alice")
        assert await worker.check_password("password", stored, "alice") is False

    async def test_empty_or_missing_stored_returns_false(self):
        assert await worker.check_password("mypassword", "", "alice") is False
        assert await worker.check_password("mypassword", None, "alice") is False


class TestVerifyLegacyPassword:
    async def test_correct_password_returns_true(self):
        stored = _legacy_hash("mypassword", "alice")
        assert await worker.check_password("mypassword", stored, "alice") is True

    async def test_wrong_password_returns_false(self):
        stored = _legacy_hash("mypassword", "alice")
        assert await worker.check_password("wrongpassword", stored, "alice") is False

    async def test_wrong_username_returns_false(self):
        stored = _legacy_hash("mypassword", "alice")
        assert await worker.check_password("mypassword", stored, "bob") is False

    def test_detected_as_legacy(self):
        assert worker.is_legacy_password_hash(_legacy_hash("mypassword", "alice")) is True

    def test_empty_is_not_legacy(self):
        assert worker.is_legacy_password_hash("") is False
        assert worker.is_legacy_password_hash(None) is False


class TestVerifyDjangoPassword:
    async def test_sha256_correct_password_returns_true(self):
        stored = _django_hash("mypassword")
        assert await worker.check_password("mypassword", stored, "alice") is True

    async def test_sha256_wrong_password_returns_false(self):
        stored = _django_hash("mypassword")
        assert await worker.check_password("wrongpassword", stored, "alice") is False

    async def test_sha1_correct_password_returns_true(self):
        stored = _django_hash("mypassword", algorithm="pbkdf2_sha1")
        assert await worker.check_password("mypassword", stored, "alice") is True

    async def test_unknown_algorithm_returns_false(self):
        stored = _django_hash("mypassword").replace("pbkdf2_sha256", "argon2", 1)
        assert await worker.check_password("mypassword", stored, "alice") is False

    def test_not_detected_as_legacy(self):
        assert worker.is_legacy_password_hash(_django_hash("mypassword")) is False


class TestPlatformCrypto:
    """The platform's PBKDF2 must give what Python's gives, or nobody could log in."""

    @pytest.mark.parametrize("digest", ["sha256", "sha1"])
    async def test_same_result_as_python(self, digest):
        assert await worker._pbkdf2(digest, b"pw", b"salt", 1000) == hashlib.pbkdf2_hmac(digest, b"pw", b"salt", 1000)

    async def test_more_iterations_than_cloudflare_allows(self):
        # Old Django hashes can have more; the stand-in for the platform refuses them like Cloudflare
        assert await worker._pbkdf2("sha256", b"pw", b"salt", 100_001) == hashlib.pbkdf2_hmac("sha256", b"pw", b"salt", 100_001)

    async def test_falls_back_to_python_when_the_platform_fails(self, monkeypatch):
        async def fail(*_args):
            raise RuntimeError("unavailable")
        monkeypatch.setattr(worker.js.crypto.subtle, "importKey", fail)
        assert await worker._pbkdf2("sha256", b"pw", b"salt", 1000) == hashlib.pbkdf2_hmac("sha256", b"pw", b"salt", 1000)

    def test_old_names_are_gone(self):
        # A call without await would be truthy, so a forgotten one must fail instead of letting people in
        assert not hasattr(worker, "verify_password") and not hasattr(worker, "hash_password")
