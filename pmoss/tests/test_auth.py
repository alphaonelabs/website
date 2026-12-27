import asyncio
import inspect
from types import SimpleNamespace

from auth import get_auth_token
from main import on_fetch


def test_returns_bearer_token():
    request = SimpleNamespace(headers={"Authorization": "Bearer github-token"})
    assert get_auth_token(request) == "github-token"


def test_missing_authorization_header_returns_none():
    request = SimpleNamespace(headers={})
    assert get_auth_token(request) is None


def test_malformed_authorization_header_returns_none():
    request = SimpleNamespace(headers={"Authorization": "Basic github-token"})
    assert get_auth_token(request) is None


def test_lowercase_bearer_scheme_is_rejected():
    request = SimpleNamespace(headers={"Authorization": "bearer github-token"})
    assert get_auth_token(request) is None


def test_bearer_without_token_returns_none():
    request = SimpleNamespace(headers={"Authorization": "Bearer "})
    assert get_auth_token(request) is None


def test_auth_route_awaits_handle_auth():
    request = SimpleNamespace(url="https://example.com/auth", method="GET")
    env = SimpleNamespace(
        GITHUB_CLIENT_ID="client-123",
        GITHUB_REDIRECT_URI="https://example.com/auth/callback",
    )
    response = asyncio.run(on_fetch(request, env))
    assert not inspect.iscoroutine(response)
    assert response.status == 302
    location = response.headers.get("Location")
    assert location.startswith("https://github.com/login/oauth/authorize?")
    assert "client_id=client-123" in location


def test_auth_route_returns_503_when_unconfigured():
    request = SimpleNamespace(url="https://example.com/auth", method="GET")
    env = SimpleNamespace()
    response = asyncio.run(on_fetch(request, env))
    assert not inspect.iscoroutine(response)
    assert response.status == 503
