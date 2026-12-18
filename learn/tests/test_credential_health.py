import base64
import json

import pytest

pytest.importorskip("cryptography")

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

import credentials  # noqa: E402
import status_list as sl  # noqa: E402
from tests.helpers import MockDB, MockRequest, MockRow, load_worker, make_env, make_stmt  # noqa: E402
import sqlite3
from types import SimpleNamespace


HEALTH_SCHEMA = """
CREATE TABLE credentials (
    id TEXT PRIMARY KEY,
    kid TEXT,
    status TEXT,
    status_list_index INTEGER
);

CREATE TABLE status_list_slots (
    idx INTEGER PRIMARY KEY,
    credential_id TEXT,
    reserved_at TEXT
);

INSERT INTO credentials VALUES
    ('1','k1','active',0),
    ('2','k1','active',1),
    ('3','k1','revoked',2),
    ('4','old','active',3);

INSERT INTO status_list_slots VALUES
    (0,'1','x'), (1,'2','x'), (2,'3','x'), (3,'4','x'),
    (4,'z',datetime('now')),
    (5,'y','1970-01-01 00:00:00');
"""
class SqlD1:
    def __init__(self, schema):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(schema)

    def prepare(self, sql):
        return SqlStatement(self.conn, sql)


class SqlStatement:
    def __init__(self, conn, sql):
        self.conn = conn
        self.sql = sql
        self.params = ()

    def bind(self, *params):
        self.params = params
        return self

    async def all(self):
        cursor = self.conn.execute(self.sql, self.params)
        rows = [
            SimpleNamespace(**dict(row))
            for row in cursor.fetchall()
        ]
        return SimpleNamespace(results=rows)

    async def first(self):
        cursor = self.conn.execute(self.sql, self.params)
        row = cursor.fetchone()
        return SimpleNamespace(**dict(row)) if row else None

    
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

async def test_health_accepts_line_wrapped_signing_key():
    env = _env(_db([]))

    key_b64 = env.CREDENTIAL_SIGNING_KEY
    mid = len(key_b64) // 2
    env.CREDENTIAL_SIGNING_KEY = key_b64[:mid] + "\n" + key_b64[mid:]

    r = await worker.api_admin_credential_health(_req(), env)
    body = json.loads(r.body)

    assert r.status == 200
    assert body["signing_key_matches_published"] is True
    assert "CREDENTIAL_SIGNING_KEY is not valid base64" not in body["warnings"]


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

async def test_health_route_is_registered_and_requires_admin_auth():
    env = _env(_db([]))

    anon = MockRequest(
        method="GET",
        url="http://localhost/api/admin/credentials/health",
        headers={},
    )
    assert (await worker._dispatch(anon, env)).status == 401

    wrong = MockRequest(
        method="GET",
        url="http://localhost/api/admin/credentials/health",
        headers={
            "Authorization": "Basic "
            + base64.b64encode(b"admin:nope").decode()
        },
    )
    assert (await worker._dispatch(wrong, env)).status == 401

    good = await worker._dispatch(_req(), env)
    assert good.status == 200
    assert "warnings" in json.loads(good.body)

async def test_health_aggregates_active_and_revoked_per_kid_from_real_sql():
    db = SqlD1(HEALTH_SCHEMA)

    body = json.loads(
        (await worker.api_admin_credential_health(_req(), _env(db))).body
    )

    by = {c["kid"]: c for c in body["credentials_by_kid"]}

    assert by["k1"] == {
        "kid": "k1",
        "total": 3,
        "active": 2,
        "published": True,
    }
    assert by["old"]["published"] is False
    assert body["status_list"]["used"] == 5
    max_idx_row = db.conn.execute(
        "SELECT COALESCE(MAX(idx), -1) + 1 AS used FROM status_list_slots"
    ).fetchone()

    assert max_idx_row["used"] == 6
    assert body["status_list"]["used"] != max_idx_row["used"]