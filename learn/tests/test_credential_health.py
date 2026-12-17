import base64
import json

import pytest

pytest.importorskip("cryptography")

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

import credentials  # noqa: E402
import status_list as sl  # noqa: E402
from tests.helpers import MockDB, MockRequest, MockRow, load_worker, make_env, make_stmt  # noqa: E402

worker = load_worker()

ISSUER = "https://learn.example.org"
KID = "k1"


def _keypair():
    key = Ed25519PrivateKey.generate()
    pkcs8 = key.private_bytes(
        serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return pkcs8, pub


PKCS8, PUB = _keypair()
_, OTHER_PUB = _keypair()


def _jwks(pub, kid=KID):
    return json.dumps([{"kty": "OKP", "crv": "Ed25519", "x": credentials.b64url_encode(pub), "kid": kid}])


def _env(db, *, pub=PUB, jwks_kid=KID):
    env = make_env(db=db)
    env.SENTRY_DSN = ""
    env.ADMIN_BASIC_USER = "admin"
    env.ADMIN_BASIC_PASS = "pw"
    env.CREDENTIAL_ISSUER_URL = ISSUER
    env.CREDENTIAL_SIGNING_KID = KID
    env.CREDENTIAL_SIGNING_KEY = base64.b64encode(PKCS8).decode()
    env.CREDENTIAL_PUBLIC_JWKS = _jwks(pub, jwks_kid)
    return env


def _req(auth=True):
    headers = {"Authorization": "Basic " + base64.b64encode(b"admin:pw").decode()} if auth else {}
    return MockRequest(method="GET", url="http://localhost/api/admin/credentials/health", headers=headers)


def _db(rows, used=5):
    return MockDB([make_stmt(all_results=rows), make_stmt(first=MockRow(used=used))])


async def test_requires_admin_basic_auth():
    r = await worker.api_admin_credential_health(_req(auth=False), _env(_db([])))
    assert r.status == 401


async def test_healthy_configuration_reports_ok_and_usage_by_kid():
    rows = [MockRow(kid=KID, total=3, active=2)]
    r = await worker.api_admin_credential_health(_req(), _env(_db(rows, used=3)))
    body = json.loads(r.body)
    assert r.status == 200 and body["ok"] is True and body["warnings"] == []
    assert body["signing_key_matches_published"] is True
    assert body["credentials_by_kid"] == [{"kid": KID, "total": 3, "active": 2, "published": True}]
    assert body["status_list"] == {"used": 3, "capacity": sl.STATUS_LIST_SIZE}


async def test_warns_when_a_used_kid_is_not_published():
    rows = [MockRow(kid=KID, total=1, active=1), MockRow(kid="old", total=4, active=4)]
    body = json.loads((await worker.api_admin_credential_health(_req(), _env(_db(rows)))).body)
    assert body["ok"] is False
    assert any("'old'" in w and "cannot be verified" in w for w in body["warnings"])


async def test_warns_when_signing_key_does_not_match_published_jwk():
    body = json.loads((await worker.api_admin_credential_health(
        _req(), _env(_db([]), pub=OTHER_PUB))).body)
    assert body["signing_key_matches_published"] is False
    assert "signing key does not match the published JWK" in body["warnings"]


async def test_warns_when_signing_kid_is_not_published():
    body = json.loads((await worker.api_admin_credential_health(
        _req(), _env(_db([]), jwks_kid="other"))).body)
    assert body["signing_kid_published"] is False
    assert "signing kid is not in the published JWKS" in body["warnings"]


async def test_warns_when_status_list_is_nearly_full():
    used = int(sl.STATUS_LIST_SIZE * 0.8)
    body = json.loads((await worker.api_admin_credential_health(_req(), _env(_db([], used=used)))).body)
    assert any("80% full" in w for w in body["warnings"])


async def test_response_never_contains_secret_material():
    r = await worker.api_admin_credential_health(_req(), _env(_db([MockRow(kid=KID, total=1, active=1)])))
    assert base64.b64encode(PKCS8).decode() not in r.body
    assert "pw" not in json.loads(r.body).values()


async def test_missing_tables_are_reported_not_fatal():
    stmt = make_stmt()
    stmt.bind.return_value.all.side_effect = Exception("no such table: credentials")
    stmt.all.side_effect = Exception("no such table: credentials")
    env = _env(MockDB([stmt]))
    r = await worker.api_admin_credential_health(_req(), env)
    assert r.status == 200
    assert any("POST /api/init" in w for w in json.loads(r.body)["warnings"])