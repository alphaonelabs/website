import asyncio
from types import SimpleNamespace

from auth import get_auth_token, handle_auth, handle_auth_callback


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


def test_handle_auth_sets_oauth_state_cookie():
    env = SimpleNamespace(
        GITHUB_CLIENT_ID="client-123",
        GITHUB_REDIRECT_URI="https://example.com/callback",
    )
    response = asyncio.run(handle_auth(env))
    assert response.status == 302
    location = response.headers.get("Location")
    cookie = response.headers.get("Set-Cookie")
    assert "state=" in location
    assert "oauth_state=" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=Lax" in cookie


def test_handle_auth_callback_rejects_missing_state():
    env = SimpleNamespace(
        GITHUB_CLIENT_ID="client-123",
        GITHUB_CLIENT_SECRET="secret-123",
    )
    request = SimpleNamespace(
        url="https://example.com/callback?code=abc",
        headers={},
    )
    response = asyncio.run(handle_auth_callback(request, env))
    assert response.status == 403


def test_handle_auth_callback_rejects_mismatched_state():
    env = SimpleNamespace(
        GITHUB_CLIENT_ID="client-123",
        GITHUB_CLIENT_SECRET="secret-123",
    )
    request = SimpleNamespace(
        url="https://example.com/callback?code=abc&state=wrong-state",
        headers={"Cookie": "oauth_state=expected-state"},
    )
    response = asyncio.run(handle_auth_callback(request, env))
    assert response.status == 403