"""
Tests for the password-reset and email-verification endpoints:
- api_forgot_password   POST /api/forgot-password
- api_reset_password    POST /api/reset-password
- api_verify_email      GET  /api/verify-email?token=
- api_resend_verification POST /api/resend-verification

They check the security rules in the handlers: the same answer for known and unknown emails
(no account enumeration), a 5-minute cooldown, only the hash of a token is stored, a weak
password is rejected before anything is written, and database errors never leak or send mail.
"""

import json

from tests.helpers import MockDB, MockRequest, MockRow, json_request, load_worker, make_env, make_stmt

worker = load_worker()

KEY = "test-encryption-key"
FORGOT_OK = "If an account with that email exists, a password reset link has been sent."
RESEND_OK = "If an unverified account with that email exists, a new verification link has been sent."


def _parse(resp):
    return json.loads(resp.body)


class RecordingDB(MockDB):
    """MockDB that remembers every statement and its bound arguments."""

    def __init__(self, stmts=None):
        super().__init__(stmts)
        self.prepared = []

    def prepare(self, sql):
        stmt = super().prepare(sql)
        self.prepared.append((" ".join(sql.split()), stmt))
        return stmt

    def sqls(self):
        return [sql for sql, _ in self.prepared]

    def args_of(self, prefix):
        for sql, stmt in self.prepared:
            if sql.startswith(prefix):
                return stmt.bind.call_args.args
        raise AssertionError("no statement starting with " + prefix)

    def ran(self, prefix):
        return any(sql.startswith(prefix) for sql in self.sqls())

    def executed(self, prefix):
        """True if the statement starting with prefix was prepared AND run (not only bound)."""
        for sql, stmt in self.prepared:
            if sql.startswith(prefix):
                stmt.bind.return_value.run.assert_awaited_once()
                return True
        raise AssertionError("no statement starting with " + prefix)


def _failing(exc="db down"):
    """A statement whose first(), run() and all() all raise."""
    stmt = make_stmt()
    for name in ("first", "run", "all"):
        getattr(stmt.bind.return_value, name).side_effect = Exception(exc)
    return stmt


async def _user(**overrides):
    values = dict(
        id="u-1",
        username=await worker.encrypt_aes("alice", KEY),
        email=await worker.encrypt_aes("alice@example.com", KEY),
        email_verified=0,
    )
    values.update(overrides)
    return MockRow(**values)


def _sent_mail(monkeypatch, name):
    sent = []

    async def fake(to_email, username, token, env, req=None):
        sent.append((to_email, username, token))
        return True

    monkeypatch.setattr(worker, name, fake)
    return sent


# ---------------------------------------------------------------------------
# api_forgot_password
# ---------------------------------------------------------------------------

class TestForgotPassword:
    def _req(self, payload):
        return json_request("/api/forgot-password", payload)

    async def test_email_is_required(self):
        for payload in ({}, {"email": ""}, {"email": "   "}):
            r = await worker.api_forgot_password(self._req(payload), make_env())
            assert r.status == 400

    async def test_bad_json_is_a_400(self):
        req = MockRequest(method="POST", url="http://localhost/api/forgot-password", body="not json")
        r = await worker.api_forgot_password(req, make_env())
        assert r.status == 400

    async def test_unknown_email_gets_the_generic_answer_and_no_mail(self, monkeypatch):
        sent = _sent_mail(monkeypatch, "send_password_reset_email")
        db = RecordingDB([make_stmt(first=None)])
        r = await worker.api_forgot_password(self._req({"email": "nobody@example.com"}), make_env(db=db))
        assert r.status == 200
        assert _parse(r)["message"] == FORGOT_OK
        assert sent == []
        assert not db.ran("INSERT")

    async def test_known_and_unknown_emails_look_the_same(self, monkeypatch):
        _sent_mail(monkeypatch, "send_password_reset_email")
        unknown = await worker.api_forgot_password(
            self._req({"email": "nobody@example.com"}), make_env(db=RecordingDB([make_stmt(first=None)])))
        known_db = RecordingDB([make_stmt(first=await _user()), make_stmt(first=None), make_stmt(), make_stmt()])
        known = await worker.api_forgot_password(self._req({"email": "alice@example.com"}), make_env(db=known_db))
        assert known.status == unknown.status == 200
        assert _parse(known) == _parse(unknown)

    async def test_known_user_is_emailed_and_only_the_token_hash_is_stored(self, monkeypatch):
        sent = _sent_mail(monkeypatch, "send_password_reset_email")
        db = RecordingDB([make_stmt(first=await _user()), make_stmt(first=None), make_stmt(), make_stmt()])
        r = await worker.api_forgot_password(self._req({"email": "  alice@example.com  "}), make_env(db=db))
        assert r.status == 200
        assert len(sent) == 1
        to_email, username, token = sent[0]
        assert to_email == "alice@example.com"
        assert username == "alice"
        stored = db.args_of("INSERT INTO password_reset_tokens")
        assert stored[1] == "u-1"
        assert stored[2] == worker.hash_token(token)
        assert token not in stored  # the plain token is only in the email
        assert db.executed("INSERT INTO password_reset_tokens")

    async def test_email_lookup_uses_the_blind_index_not_the_plain_email(self, monkeypatch):
        _sent_mail(monkeypatch, "send_password_reset_email")
        db = RecordingDB([make_stmt(first=None)])
        await worker.api_forgot_password(self._req({"email": "Alice@Example.com"}), make_env(db=db))
        assert db.args_of("SELECT id, username, email FROM users") == (worker.blind_index("Alice@Example.com", KEY),)

    async def test_an_older_reset_token_is_replaced(self, monkeypatch):
        _sent_mail(monkeypatch, "send_password_reset_email")
        db = RecordingDB([make_stmt(first=await _user()), make_stmt(first=None), make_stmt(), make_stmt()])
        await worker.api_forgot_password(self._req({"email": "alice@example.com"}), make_env(db=db))
        assert db.args_of("DELETE FROM password_reset_tokens WHERE user_id") == ("u-1",)
        assert db.executed("DELETE FROM password_reset_tokens WHERE user_id")
        assert db.sqls().index(next(s for s in db.sqls() if s.startswith("DELETE FROM password_reset_tokens"))) < \
            db.sqls().index(next(s for s in db.sqls() if s.startswith("INSERT INTO password_reset_tokens")))

    async def test_a_recent_token_blocks_a_second_mail(self, monkeypatch):
        sent = _sent_mail(monkeypatch, "send_password_reset_email")
        db = RecordingDB([make_stmt(first=await _user()), make_stmt(first=MockRow(id="recent"))])
        r = await worker.api_forgot_password(self._req({"email": "alice@example.com"}), make_env(db=db))
        assert _parse(r)["message"] == FORGOT_OK
        assert sent == []
        assert not db.ran("INSERT") and not db.ran("DELETE")
        assert "-5 minutes" in db.sqls()[1]

    async def test_a_failing_cooldown_check_sends_nothing(self, monkeypatch):
        sent = _sent_mail(monkeypatch, "send_password_reset_email")
        db = RecordingDB([make_stmt(first=await _user()), _failing()])
        r = await worker.api_forgot_password(self._req({"email": "alice@example.com"}), make_env(db=db))
        assert r.status == 200 and _parse(r)["message"] == FORGOT_OK
        assert sent == []

    async def test_a_failing_user_lookup_gives_the_generic_answer(self, monkeypatch):
        sent = _sent_mail(monkeypatch, "send_password_reset_email")
        db = RecordingDB([_failing()])
        r = await worker.api_forgot_password(self._req({"email": "alice@example.com"}), make_env(db=db))
        assert r.status == 200 and _parse(r)["message"] == FORGOT_OK
        assert sent == []

    async def test_a_failing_token_insert_sends_no_mail(self, monkeypatch):
        sent = _sent_mail(monkeypatch, "send_password_reset_email")
        db = RecordingDB([make_stmt(first=await _user()), make_stmt(first=None), make_stmt(), _failing()])
        r = await worker.api_forgot_password(self._req({"email": "alice@example.com"}), make_env(db=db))
        assert r.status == 200 and _parse(r)["message"] == FORGOT_OK
        assert sent == []

    async def test_each_request_makes_a_new_token(self, monkeypatch):
        sent = _sent_mail(monkeypatch, "send_password_reset_email")
        for _ in range(2):
            db = RecordingDB([make_stmt(first=await _user()), make_stmt(first=None), make_stmt(), make_stmt()])
            await worker.api_forgot_password(self._req({"email": "alice@example.com"}), make_env(db=db))
        assert len(sent) == 2 and sent[0][2] != sent[1][2]
        assert len(sent[0][2]) >= 40  # 256 bits, url-safe


# ---------------------------------------------------------------------------
# api_reset_password
# ---------------------------------------------------------------------------

STRONG = "Str0ng!Passw0rd"


class TestResetPassword:
    def _req(self, payload):
        return json_request("/api/reset-password", payload)

    async def test_token_and_new_password_are_required(self):
        r = await worker.api_reset_password(self._req({"new_password": STRONG}), make_env())
        assert r.status == 400 and "token" in _parse(r)["error"].lower()
        r = await worker.api_reset_password(self._req({"token": "abc"}), make_env())
        assert r.status == 400 and "password" in _parse(r)["error"].lower()

    async def test_an_unknown_or_expired_token_is_a_400(self):
        db = RecordingDB([make_stmt(first=None)])
        r = await worker.api_reset_password(self._req({"token": "abc", "new_password": STRONG}), make_env(db=db))
        assert r.status == 400
        assert "invalid or has expired" in _parse(r)["error"]
        assert "expires_at > datetime('now')" in db.sqls()[0]
        assert not db.ran("UPDATE")

    async def test_the_token_is_looked_up_by_its_hash(self):
        db = RecordingDB([make_stmt(first=None)])
        await worker.api_reset_password(self._req({"token": "  abc  ", "new_password": STRONG}), make_env(db=db))
        assert db.args_of("SELECT id, user_id FROM password_reset_tokens") == (worker.hash_token("abc"),)

    async def test_a_lookup_error_is_a_500_without_details(self):
        db = RecordingDB([_failing("secret db detail")])
        r = await worker.api_reset_password(self._req({"token": "abc", "new_password": STRONG}), make_env(db=db))
        assert r.status == 500
        assert "secret db detail" not in r.body

    async def test_a_missing_account_is_a_404(self):
        db = RecordingDB([make_stmt(first=MockRow(id="t-1", user_id="u-1")), make_stmt(first=None)])
        r = await worker.api_reset_password(self._req({"token": "abc", "new_password": STRONG}), make_env(db=db))
        assert r.status == 404
        assert not db.ran("UPDATE")

    async def test_a_weak_password_is_rejected_before_anything_is_written(self):
        weak = ["Sh0rt!x", "alllowercase1!", "ALLUPPERCASE1!", "NoNumbers!!", "NoSymbols123", "x" * 129 + "A1!"]
        for password in weak:
            db = RecordingDB([make_stmt(first=MockRow(id="t-1", user_id="u-1")),
                              make_stmt(first=MockRow(username=await worker.encrypt_aes("alice", KEY)))])
            r = await worker.api_reset_password(self._req({"token": "abc", "new_password": password}), make_env(db=db))
            assert r.status == 400, password
            assert not db.ran("UPDATE") and not db.ran("DELETE"), password

    async def test_a_password_containing_the_username_is_rejected(self):
        db = RecordingDB([make_stmt(first=MockRow(id="t-1", user_id="u-1")),
                          make_stmt(first=MockRow(username=await worker.encrypt_aes("alice", KEY)))])
        r = await worker.api_reset_password(self._req({"token": "abc", "new_password": "Alice!Pass123"}), make_env(db=db))
        assert r.status == 400
        assert "username" in _parse(r)["error"]
        assert not db.ran("UPDATE")

    async def test_success_sets_the_new_hash_verifies_the_email_and_uses_up_the_token(self):
        db = RecordingDB([make_stmt(first=MockRow(id="t-1", user_id="u-1")),
                          make_stmt(first=MockRow(username=await worker.encrypt_aes("alice", KEY))),
                          make_stmt(), make_stmt()])
        r = await worker.api_reset_password(self._req({"token": "abc", "new_password": STRONG}), make_env(db=db))
        assert r.status == 200
        update = db.args_of("UPDATE users SET password_hash=?, email_verified=1 WHERE id=?")
        assert update == (worker.hash_password(STRONG, "alice"), "u-1")
        assert STRONG not in update  # only the hash is written
        assert db.args_of("DELETE FROM password_reset_tokens WHERE id=?") == ("t-1",)
        assert db.executed("UPDATE users SET password_hash=?, email_verified=1 WHERE id=?")
        assert db.executed("DELETE FROM password_reset_tokens WHERE id=?")

    async def test_a_failing_update_is_a_500(self):
        db = RecordingDB([make_stmt(first=MockRow(id="t-1", user_id="u-1")),
                          make_stmt(first=MockRow(username=await worker.encrypt_aes("alice", KEY))),
                          _failing()])
        r = await worker.api_reset_password(self._req({"token": "abc", "new_password": STRONG}), make_env(db=db))
        assert r.status == 500


# ---------------------------------------------------------------------------
# api_verify_email
# ---------------------------------------------------------------------------

class TestVerifyEmail:
    def _req(self, query):
        return MockRequest(method="GET", url="http://localhost/api/verify-email" + query)

    async def test_token_is_required(self):
        r = await worker.api_verify_email(self._req(""), make_env())
        assert r.status == 400

    async def test_an_unknown_or_expired_token_is_a_400(self):
        db = RecordingDB([make_stmt(first=None)])
        r = await worker.api_verify_email(self._req("?token=abc"), make_env(db=db))
        assert r.status == 400
        assert "invalid or has expired" in _parse(r)["error"]
        assert "expires_at > datetime('now')" in db.sqls()[0]
        assert not db.ran("UPDATE")

    async def test_the_token_is_looked_up_by_its_hash(self):
        db = RecordingDB([make_stmt(first=None)])
        await worker.api_verify_email(self._req("?token=abc"), make_env(db=db))
        assert db.args_of("SELECT id, user_id FROM email_verification_tokens") == (worker.hash_token("abc"),)

    async def test_success_marks_the_account_verified_and_uses_up_the_token(self):
        db = RecordingDB([make_stmt(first=MockRow(id="v-1", user_id="u-1")), make_stmt(), make_stmt()])
        r = await worker.api_verify_email(self._req("?token=abc"), make_env(db=db))
        assert r.status == 200
        assert db.args_of("UPDATE users SET email_verified=1 WHERE id=?") == ("u-1",)
        assert db.args_of("DELETE FROM email_verification_tokens WHERE id=?") == ("v-1",)
        assert db.executed("UPDATE users SET email_verified=1 WHERE id=?")
        assert db.executed("DELETE FROM email_verification_tokens WHERE id=?")

    async def test_a_lookup_error_is_a_500_without_details(self):
        db = RecordingDB([_failing("secret db detail")])
        r = await worker.api_verify_email(self._req("?token=abc"), make_env(db=db))
        assert r.status == 500
        assert "secret db detail" not in r.body

    async def test_an_update_error_is_a_500(self):
        db = RecordingDB([make_stmt(first=MockRow(id="v-1", user_id="u-1")), _failing()])
        r = await worker.api_verify_email(self._req("?token=abc"), make_env(db=db))
        assert r.status == 500


# ---------------------------------------------------------------------------
# api_resend_verification
# ---------------------------------------------------------------------------

class TestResendVerification:
    def _req(self, payload):
        return json_request("/api/resend-verification", payload)

    async def test_email_is_required(self):
        r = await worker.api_resend_verification(self._req({}), make_env())
        assert r.status == 400

    async def test_unknown_email_gets_the_generic_answer_and_no_mail(self, monkeypatch):
        sent = _sent_mail(monkeypatch, "send_verification_email")
        db = RecordingDB([make_stmt(first=None)])
        r = await worker.api_resend_verification(self._req({"email": "nobody@example.com"}), make_env(db=db))
        assert r.status == 200 and _parse(r)["message"] == RESEND_OK
        assert sent == []

    async def test_an_already_verified_account_looks_the_same_and_gets_no_mail(self, monkeypatch):
        sent = _sent_mail(monkeypatch, "send_verification_email")
        db = RecordingDB([make_stmt(first=await _user(email_verified=1))])
        r = await worker.api_resend_verification(self._req({"email": "alice@example.com"}), make_env(db=db))
        assert r.status == 200 and _parse(r)["message"] == RESEND_OK
        assert sent == []
        assert not db.ran("INSERT")

    async def test_an_unverified_account_gets_a_new_link_and_only_the_hash_is_stored(self, monkeypatch):
        sent = _sent_mail(monkeypatch, "send_verification_email")
        db = RecordingDB([make_stmt(first=await _user()), make_stmt(first=None), make_stmt(), make_stmt()])
        r = await worker.api_resend_verification(self._req({"email": "alice@example.com"}), make_env(db=db))
        assert r.status == 200 and _parse(r)["message"] == RESEND_OK
        assert len(sent) == 1
        to_email, username, token = sent[0]
        assert (to_email, username) == ("alice@example.com", "alice")
        stored = db.args_of("INSERT INTO email_verification_tokens")
        assert stored[1] == "u-1" and stored[2] == worker.hash_token(token)
        assert token not in stored
        assert db.args_of("DELETE FROM email_verification_tokens WHERE user_id") == ("u-1",)
        assert db.executed("INSERT INTO email_verification_tokens")
        assert db.executed("DELETE FROM email_verification_tokens WHERE user_id")

    async def test_a_recent_token_blocks_a_second_mail(self, monkeypatch):
        sent = _sent_mail(monkeypatch, "send_verification_email")
        db = RecordingDB([make_stmt(first=await _user()), make_stmt(first=MockRow(id="recent"))])
        r = await worker.api_resend_verification(self._req({"email": "alice@example.com"}), make_env(db=db))
        assert _parse(r)["message"] == RESEND_OK
        assert sent == []
        assert not db.ran("INSERT") and not db.ran("DELETE")

    async def test_database_errors_send_no_mail(self, monkeypatch):
        sent = _sent_mail(monkeypatch, "send_verification_email")
        cases = [
            [_failing()],
            [make_stmt(first=await _user()), _failing()],
            [make_stmt(first=await _user()), make_stmt(first=None), make_stmt(), _failing()],
        ]
        for stmts in cases:
            r = await worker.api_resend_verification(self._req({"email": "alice@example.com"}),
                                                     make_env(db=RecordingDB(stmts)))
            assert r.status == 200 and _parse(r)["message"] == RESEND_OK
        assert sent == []
