import asyncio
import hashlib
import hmac
from types import SimpleNamespace

import webhook


class _FakeEncoder:
    def encode(self, value):
        return value.encode("utf-8")


class _FakeSubtle:
    async def importKey(self, _fmt, key_data, _alg, _extractable, _usages):
        return key_data

    async def sign(self, _alg, key, data):
        return hmac.new(key, data, hashlib.sha256).digest()


class _FakeCrypto:
    def __init__(self):
        self.subtle = _FakeSubtle()

    class TextEncoder:
        @staticmethod
        def new():
            return _FakeEncoder()

    class Uint8Array:
        @staticmethod
        def new(raw):
            return raw


class _FakeRequest:
    def __init__(self, body, headers):
        self._body = body
        self.headers = headers

    async def text(self):
        return self._body


def _sign(secret, body):
    digest = hmac.new(secret.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def test_verify_webhook_signature_missing_secret_returns_false(monkeypatch):
    monkeypatch.setattr(webhook, "crypto", _FakeCrypto())
    request = _FakeRequest("{}", {"X-Hub-Signature-256": "sha256=deadbeef"})
    env = SimpleNamespace()
    assert asyncio.run(webhook.verify_webhook_signature(request, env)) is False


def test_verify_webhook_signature_invalid_signature_returns_false(monkeypatch):
    monkeypatch.setattr(webhook, "crypto", _FakeCrypto())
    body = '{"action":"opened"}'
    request = _FakeRequest(body, {"X-Hub-Signature-256": "sha256=invalid"})
    env = SimpleNamespace(GITHUB_WEBHOOK_SECRET="top-secret")
    assert asyncio.run(webhook.verify_webhook_signature(request, env)) is False


def test_verify_webhook_signature_valid_signature_returns_true(monkeypatch):
    monkeypatch.setattr(webhook, "crypto", _FakeCrypto())
    body = '{"action":"opened"}'
    secret = "top-secret"
    request = _FakeRequest(body, {"X-Hub-Signature-256": _sign(secret, body)})
    env = SimpleNamespace(GITHUB_WEBHOOK_SECRET=secret)
    assert asyncio.run(webhook.verify_webhook_signature(request, env)) is True
