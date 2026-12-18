import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
import worker
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import open_badges as ob  # noqa: E402

BASE = "https://learn.alphaonelabs.com"

class _SeqDB:
    """Returns queued rows for first(), in order, and records the SQL."""

    def __init__(self, rows):
        self.rows, self.sql = list(rows), []

    def prepare(self, sql):
        self.sql.append(sql)
        outer = self

        class _S:
            def bind(self, *a):
                return self

            async def first(self):
                return outer.rows.pop(0)

        return _S()

def _build(**kw):
    args = dict(
        base_url=BASE,
        token="tok123",
        issuer_name="Alpha One Labs",
        achievement_id=f"{BASE}/achievements/7",
        achievement_name="Intro to Python",
        achievement_description="Learn Python basics",
        criteria_narrative="Completed all lessons.",
        issued_at="2026-11-15T10:00:00Z",
        subject_id="urn:uuid:11111111-1111-1111-1111-111111111111",
    )
    args.update(kw)
    return ob.build_open_badge_credential(**args)


def test_shape():
    credential = _build()
    assert credential["@context"][0] == "https://www.w3.org/ns/credentials/v2"
    assert credential["type"] == ["VerifiableCredential", "OpenBadgeCredential"]
    assert credential["id"] == f"{BASE}/credentials/tok123"
    assert credential["credentialSubject"]["type"] == ["AchievementSubject"]
    assert credential["credentialSubject"]["achievement"]["name"] == "Intro to Python"


def test_name_absent_without_consent():
    credential = _build()
    assert "identifier" not in credential["credentialSubject"]
    assert "Jane" not in json.dumps(credential)


def test_name_present_with_consent():
    credential = _build(learner_name="  Jane   Doe ")
    identifier = credential["credentialSubject"]["identifier"][0]
    assert identifier["identityType"] == "name"
    assert identifier["identityHash"] == "Jane Doe"
    assert identifier["hashed"] is False


def test_no_email_or_user_id_leak():
    credential_json = json.dumps(_build(learner_name="Jane Doe"))
    assert "@" not in credential_json.replace("@context", "")
    assert "user_id" not in credential_json


def test_name_validation():
    assert ob.clean_learner_name("   ") is None
    with pytest.raises(ValueError):
        ob.clean_learner_name("x" * 201)


class _Stmt:
    def __init__(self, db, sql):
        self.db = db
        self.sql = sql
        self.args = ()

    def bind(self, *args):
        self.args = args
        return self

    async def first(self):
        a = self.args

        # Find an existing active credential.
        if "SELECT id FROM credentials" in self.sql:
            for row in self.db.rows:
                if (
                    row["user_id"] == a[0]
                    and row["activity_id"] == a[1]
                    and row["status"] == "active"
                ):
                    return type("R", (), {"id": row["id"]})()
            return None

        # Reclaim an expired, unused status-list slot.
        if "UPDATE status_list_slots SET credential_id=?" in self.sql:
            token = a[0]
            for slot in self.db.slots:
                if (
                    slot["expired"]
                    and not any(
                        row.get("status_list_index") == slot["idx"]
                        for row in self.db.rows
                    )
                ):
                    slot["credential_id"] = token
                    slot["expired"] = False
                    return type("R", (), {"idx": slot["idx"]})()
            return None

        # Allocate the next status-list slot.
        if "INSERT INTO status_list_slots" in self.sql:
            token, capacity = a
            idx = max(
                (slot["idx"] for slot in self.db.slots),
                default=-1,
            ) + 1

            if idx >= capacity:
                return None

            self.db.slots.append({
                "idx": idx,
                "credential_id": token,
                "expired": False,
            })
            return type("R", (), {"idx": idx})()

        raise AssertionError(f"Unexpected SQL in first(): {self.sql}")

    async def run(self):
        a = self.args

        # Release a reservation after a failed issuance.
        if "UPDATE status_list_slots SET reserved_at=" in self.sql:
            idx, token = a
            for slot in self.db.slots:
                if (
                    slot["idx"] == idx
                    and slot["credential_id"] == token
                ):
                    slot["expired"] = True
                    break
            return type(
                "R", (),
                {"meta": {"changes": 1}}
            )()

        # Insert a credential after successful signing.
        if "INSERT INTO credentials" in self.sql:
            (
                credential_id,
                certificate_id,
                user_id,
                activity_id,
                subject_id,
                name_disclosed,
                credential_jws,
                kid,
                issued_at,
                status_list_index,
                check_certificate_id,
                check_user_id,
            ) = a

            if (
                check_certificate_id != certificate_id
                or check_user_id != user_id
                or not self.db.enrollment_exists
            ):
                return type(
                    "R", (),
                    {"meta": {"changes": 0}}
                )()

            self.db.rows.append({
                "id": credential_id,
                "certificate_id": certificate_id,
                "user_id": user_id,
                "activity_id": activity_id,
                "subject_id": subject_id,
                "name_disclosed": name_disclosed,
                "credential_jws": credential_jws,
                "kid": kid,
                "status": "active",
                "issued_at": issued_at,
                "status_list_index": status_list_index,
            })

            return type(
                "R", (),
                {"meta": {"changes": 1}}
            )()

        raise AssertionError(f"Unexpected SQL in run(): {self.sql}")


class FakeDB:
    def __init__(self):
        self.rows = []
        self.slots = []
        self.enrollment_exists = True

    def prepare(self, sql):
        return _Stmt(self, sql)


async def _fake_sign(payload, kid):
    return f"hdr.{payload['id']}.sig"

async def _issue(db, **kw):
    args = dict(
        db=db,
        sign_fn=_fake_sign,
        kid="k1",
        base_url=BASE,
        issuer_name="Alpha One Labs",
        user_id="u1",
        certificate_id="c1",
        activity_id="a7",
        achievement_name="Intro to Python",
        achievement_description="Learn Python basics",
        criteria_narrative="Completed all lessons.",
        learner_name="Jane Doe",
        include_name=False,
        status_list_url=f"{BASE}/api/credentials/status-list/k1",
    )
    args.update(kw)
    return await ob.issue_open_badge(**args)

@pytest.mark.asyncio
async def test_issue_is_idempotent():
    db = FakeDB()
    first = await _issue(db)
    second = await _issue(db)
    assert first == second
    assert len(db.rows) == 1


@pytest.mark.asyncio
async def test_consent_flag_stored():
    db = FakeDB()
    await _issue(db, include_name=True)
    assert db.rows[0]["name_disclosed"] == 1


@pytest.mark.asyncio
async def test_name_not_signed_without_consent():
    seen = {}

    async def capture(payload, kid):
        seen["payload"] = payload
        return "h.p.s"

    db = FakeDB()
    await _issue(db, sign_fn=capture, include_name=False, learner_name="Jane Doe")
    assert "Jane" not in json.dumps(seen["payload"])
    assert db.rows[0]["name_disclosed"] == 0


@pytest.mark.asyncio
async def test_name_signed_with_consent():
    seen = {}

    async def capture(payload, kid):
        seen["payload"] = payload
        return "h.p.s"

    await _issue(FakeDB(), sign_fn=capture, include_name=True, learner_name="Jane Doe")
    assert "Jane Doe" in json.dumps(seen["payload"])


@pytest.mark.asyncio
async def test_sign_failure_propagates_and_stores_nothing():
    async def boom(payload, kid):
        raise RuntimeError("no key")

    db = FakeDB()
    with pytest.raises(RuntimeError):
        await _issue(db, sign_fn=boom)
    assert db.rows == []

import sqlite3
from types import SimpleNamespace

_SCHEMA = """
CREATE TABLE enrollments (id TEXT PRIMARY KEY, user_id TEXT);
CREATE TABLE certificates (id TEXT PRIMARY KEY, enrollment_id TEXT);
CREATE TABLE credentials (
    id TEXT PRIMARY KEY, certificate_id TEXT, user_id TEXT, activity_id TEXT NOT NULL,
    subject_id TEXT NOT NULL, name_disclosed INTEGER NOT NULL DEFAULT 0,
    credential_jws TEXT NOT NULL, kid TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active', issued_at TEXT NOT NULL,status_list_index INTEGER
);
CREATE UNIQUE INDEX uq_active ON credentials (user_id, activity_id)
    WHERE user_id IS NOT NULL AND status = 'active';
CREATE TABLE status_list_slots (
    idx INTEGER PRIMARY KEY,
    credential_id TEXT NOT NULL UNIQUE,
    reserved_at TEXT NOT NULL DEFAULT '1970-01-01 00:00:00'
);
"""


class _SqlStmt:
    def __init__(self, conn, sql):
        self.conn, self.sql, self.args = conn, sql, ()

    def bind(self, *args):
        self.args = args
        return self

    async def first(self):
        row = self.conn.execute(self.sql, self.args).fetchone()
        return SimpleNamespace(**dict(row)) if row else None

    async def run(self):
        cur = self.conn.execute(self.sql, self.args)
        self.conn.commit()
        return SimpleNamespace(meta={"changes": cur.rowcount})


class SqliteD1:
    def __init__(self, with_enrollment=True):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        if with_enrollment:
            self.conn.execute("INSERT INTO enrollments VALUES ('e1', 'u1')")
            self.conn.execute("INSERT INTO certificates VALUES ('c1', 'e1')")
            self.conn.commit()

    def prepare(self, sql):
        return _SqlStmt(self.conn, sql)

    def active_rows(self):
        return self.conn.execute(
            "SELECT id FROM credentials WHERE status='active'"
        ).fetchall()


@pytest.mark.asyncio
async def test_insert_conflict_returns_winner_and_keeps_one_row(monkeypatch):
    db = SqliteD1()
    real = ob._find_active_credential
    calls = {"n": 0}

    async def lookup(d, user_id, activity_id):
        calls["n"] += 1
        # Both initial lookups miss; the recovery lookup (3rd call) is real.
        return None if calls["n"] <= 2 else await real(d, user_id, activity_id)

    monkeypatch.setattr(ob, "_find_active_credential", lookup)
    first = await _issue(db)
    second = await _issue(db)
    assert first == second
    assert len(db.active_rows()) == 1


@pytest.mark.asyncio
async def test_insert_error_propagates_when_no_winner(monkeypatch):
    db = SqliteD1()
    await _issue(db)                      # occupies the unique slot

    async def never_found(*_a):
        return None

    monkeypatch.setattr(ob, "_find_active_credential", never_found)
    with pytest.raises(sqlite3.IntegrityError):
        await _issue(db)


@pytest.mark.asyncio
async def test_insert_skipped_when_enrollment_is_gone():
    db = SqliteD1(with_enrollment=False)   # simulates account deletion mid-signing
    assert await _issue(db) is None
    assert db.active_rows() == []

@pytest.mark.asyncio
async def test_issue_without_status_list_url_has_no_status_entry_or_index():
    db = SqliteD1()
    seen = {}

    async def capture(payload, kid):
        seen["payload"] = payload
        return "h.p.s"

    token = await _issue(
        db,
        sign_fn=capture,
        status_list_url=None,
    )

    assert token is not None

    # The signed credential must not contain credentialStatus.
    assert "credentialStatus" not in seen["payload"]

    # The database must store NULL for status_list_index.
    row = db.conn.execute(
        "SELECT status_list_index FROM credentials WHERE id = ?",
        (token,),
    ).fetchone()

    assert row is not None
    assert row["status_list_index"] is None


def test_status_slot_ddl_is_valid_sql():
    conn = sqlite3.connect(":memory:")

    credentials_sql = next(
        sql for sql in worker._DDL
        if "CREATE TABLE IF NOT EXISTS credentials" in sql
    )
    slots_sql = next(
        sql for sql in worker._DDL
        if "CREATE TABLE IF NOT EXISTS status_list_slots" in sql
    )
    index_sql = next(
        sql for sql in worker._DDL
        if "uq_credentials_status_index" in sql
    )

    conn.execute(credentials_sql)
    conn.execute(slots_sql)
    conn.execute(index_sql)

    cols = [
        row[1]
        for row in conn.execute("PRAGMA table_info(status_list_slots)")
    ]
    assert cols == ["idx", "credential_id", "reserved_at"]


@pytest.mark.asyncio
async def test_allocator_retries_reclaim_before_reporting_full():
    row = SimpleNamespace(idx=7)
    db = _SeqDB([None, None, row])

    assert await ob._allocate_status_index(db, "t") == 7
    assert db.sql == [
        ob._SLOT_RECLAIM_SQL,
        ob._SLOT_NEW_SQL,
        ob._SLOT_RECLAIM_SQL,
    ]


@pytest.mark.asyncio
async def test_allocator_raises_when_all_three_attempts_miss():
    with pytest.raises(ValueError):
        await ob._allocate_status_index(_SeqDB([None, None, None]), "t")

@pytest.mark.asyncio
async def test_signing_failure_releases_the_slot_and_a_retry_reuses_it():
    db = SqliteD1()

    async def boom(payload, kid):
        raise RuntimeError("no key")

    with pytest.raises(RuntimeError):
        await _issue(db, sign_fn=boom)

    assert db.conn.execute("SELECT COUNT(*) FROM credentials").fetchone()[0] == 0
    slot = db.conn.execute("SELECT idx, reserved_at FROM status_list_slots").fetchone()
    assert slot["idx"] == 0 and slot["reserved_at"].startswith("1970")   # released, reusable

    token = await _issue(db)
    row = db.conn.execute(
        "SELECT status_list_index FROM credentials WHERE id=?", (token,)).fetchone()
    assert row["status_list_index"] == 0
    assert db.conn.execute("SELECT COUNT(*) FROM status_list_slots").fetchone()[0] == 1
