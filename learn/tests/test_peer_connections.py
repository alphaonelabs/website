import json
from unittest.mock import AsyncMock
import pytest
from src import worker
from tests.helpers import MockDB, MockRequest, MockRow, json_request, make_env, make_stmt

JWT = "test-jwt-secret"


def _make_token(uid="usr-1", username="alice", role="member"):
    return worker.create_token(uid, username, role, JWT)


def _parse(resp):
    return json.loads(resp.body)


class TestPeerConnections:
    def _req(self, method, url, payload=None, token=None):
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if payload is not None:
            return json_request(url, payload, headers=headers, method=method)
        return MockRequest(method=method, url=f"http://localhost{url}", headers=headers)

    async def test_send_request_unauthenticated(self):
        env = make_env()
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"recipient_id": "usr-2", "activity_id": "act-1"}),
            env,
        )
        assert r.status == 401

    async def test_send_request_missing_fields(self):
        token = _make_token(uid="usr-1")
        env = make_env()
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"recipient_id": ""}, token=token),
            env,
        )
        assert r.status == 400
        assert "required" in _parse(r)["error"]

    async def test_send_request_to_self(self):
        token = _make_token(uid="usr-1")
        env = make_env()
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"recipient_id": "usr-1", "activity_id": "act-1"}, token=token),
            env,
        )
        assert r.status == 400
        assert "yourself" in _parse(r)["error"]

    async def test_send_request_activity_not_found(self):
        token = _make_token(uid="usr-1")
        env = make_env(db=MockDB([
            make_stmt(first=None),
        ]))
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"recipient_id": "usr-2", "activity_id": "act-bad"}, token=token),
            env,
        )
        assert r.status == 404

    async def test_send_request_sender_not_enrolled(self):
        token = _make_token(uid="usr-1")
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1")),
            make_stmt(first=None),
            make_stmt(first=None),
        ]))
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"recipient_id": "usr-2", "activity_id": "act-1"}, token=token),
            env,
        )
        assert r.status == 403
        assert "enrolled" in _parse(r)["error"].lower()

    async def test_send_request_recipient_not_enrolled(self):
        token = _make_token(uid="usr-1")
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1")),
            make_stmt(first=MockRow(id="enr-1")),
            make_stmt(first=None),
            make_stmt(first=None),
            make_stmt(first=None),
        ]))
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"recipient_id": "usr-2", "activity_id": "act-1"}, token=token),
            env,
        )
        assert r.status == 403
        assert "not part of" in _parse(r)["error"].lower()

    async def test_send_request_recipient_disallows_buddy_requests(self):
        token = _make_token(uid="usr-1")
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1")),
            make_stmt(first=MockRow(id="enr-1")),
            make_stmt(first=None),
            make_stmt(first=MockRow(id="enr-2")),
            make_stmt(first=None),
            make_stmt(first=MockRow(allow_buddy_requests=0)),
        ]))
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"recipient_id": "usr-2", "activity_id": "act-1"}, token=token),
            env,
        )
        assert r.status == 403
        assert "not accepting buddy requests" in _parse(r)["error"].lower()

    async def test_send_request_success(self):
        token = _make_token(uid="usr-1")
        attempt_stmt = make_stmt()
        attempt_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1")),
            make_stmt(first=MockRow(id="enr-1")),
            make_stmt(first=None),
            make_stmt(first=MockRow(id="enr-2")),
            make_stmt(first=None),
            make_stmt(first=MockRow(allow_buddy_requests=1)),
            make_stmt(first=None),
            attempt_stmt,
            make_stmt(),
            make_stmt(first=MockRow(name="Alice", username="alice")),
            make_stmt(),
            make_stmt(),
        ]))
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"recipient_id": "usr-2", "activity_id": "act-1"}, token=token),
            env,
        )
        assert r.status == 200
        data = _parse(r)
        assert data["data"]["status"] == "pending"
        assert data["data"]["id"]
        assert attempt_stmt.bind.call_args[0][1] == "usr-1"
        attempt_stmt.bind.return_value.run.assert_awaited_once()

    async def test_send_request_reopen_declined_updates_participants_and_records_attempt(self):
        token = _make_token(uid="usr-2")
        reopen_stmt = make_stmt()
        attempt_stmt = make_stmt()
        attempt_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1")),
            make_stmt(first=MockRow(id="enr-2")),
            make_stmt(first=None),
            make_stmt(first=MockRow(id="enr-1")),
            make_stmt(first=None),
            make_stmt(first=MockRow(allow_buddy_requests=1)),
            make_stmt(first=MockRow(id="conn-1", status="declined")),
            attempt_stmt,
            reopen_stmt,
            make_stmt(first=MockRow(name="Bob", username="bob")),
            make_stmt(),
            make_stmt(),
        ]))
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"recipient_id": "usr-1", "activity_id": "act-1"}, token=token),
            env,
        )
        assert r.status == 200
        assert _parse(r)["data"]["status"] == "pending"
        assert reopen_stmt.bind.call_args[0] == ("usr-2", "usr-1", "act-1", "conn-1")
        assert attempt_stmt.bind.call_args[0][1] == "usr-2"
        attempt_stmt.bind.return_value.run.assert_awaited_once()

    async def test_send_request_already_connected(self):
        token = _make_token(uid="usr-1")
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1")),
            make_stmt(first=MockRow(id="enr-1")),
            make_stmt(first=None),
            make_stmt(first=MockRow(id="enr-2")),
            make_stmt(first=None),
            make_stmt(first=MockRow(allow_buddy_requests=1)),
            make_stmt(first=MockRow(id="conn-1", status="accepted")),
        ]))
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"recipient_id": "usr-2", "activity_id": "act-1"}, token=token),
            env,
        )
        assert r.status == 409

    async def test_send_request_rate_limited(self):
        token = _make_token(uid="usr-1")
        attempt_stmt = make_stmt()
        attempt_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 0}))
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1")),
            make_stmt(first=MockRow(id="enr-1")),
            make_stmt(first=None),
            make_stmt(first=MockRow(id="enr-2")),
            make_stmt(first=None),
            make_stmt(first=MockRow(allow_buddy_requests=1)),
            make_stmt(first=None),
            attempt_stmt,
        ]))
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"recipient_id": "usr-2", "activity_id": "act-1"}, token=token),
            env,
        )
        assert r.status == 429

    async def test_respond_unauthenticated(self):
        env = make_env()
        r = await worker.api_respond_peer_request(
            self._req("PATCH", "/api/peers/conn-1/respond", {"action": "accept"}),
            env, "conn-1",
        )
        assert r.status == 401

    async def test_respond_invalid_action(self):
        token = _make_token(uid="usr-2")
        env = make_env()
        r = await worker.api_respond_peer_request(
            self._req("PATCH", "/api/peers/conn-1/respond", {"action": "block"}, token=token),
            env, "conn-1",
        )
        assert r.status == 400

    async def test_respond_not_found(self):
        token = _make_token(uid="usr-2")
        env = make_env(db=MockDB([
            make_stmt(first=None),
        ]))
        r = await worker.api_respond_peer_request(
            self._req("PATCH", "/api/peers/conn-1/respond", {"action": "accept"}, token=token),
            env, "conn-1",
        )
        assert r.status == 404

    async def test_respond_accept(self):
        token = _make_token(uid="usr-2")
        upd_stmt = make_stmt()
        upd_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="conn-1", sender_id="usr-1", status="pending")),
            make_stmt(first=None),  # existing message_requests check
            make_stmt(),            # atomic insert message_requests
            upd_stmt,               # guarded UPDATE peer_connections
            make_stmt(first=MockRow(name="Bob", username="bob")),
            make_stmt(),
            make_stmt(),
        ]))
        r = await worker.api_respond_peer_request(
            self._req("PATCH", "/api/peers/conn-1/respond", {"action": "accept"}, token=token),
            env, "conn-1",
        )
        assert r.status == 200
        data = _parse(r)
        assert data["data"]["status"] == "accepted"

    async def test_respond_decline(self):
        token = _make_token(uid="usr-2")
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="conn-1", sender_id="usr-1")),
            make_stmt(),
        ]))
        r = await worker.api_respond_peer_request(
            self._req("PATCH", "/api/peers/conn-1/respond", {"action": "decline"}, token=token),
            env, "conn-1",
        )
        assert r.status == 200
        data = _parse(r)
        assert data["data"]["status"] == "declined"

    async def test_list_unauthenticated(self):
        env = make_env()
        r = await worker.api_list_peer_connections(
            self._req("GET", "/api/peers"), env,
        )
        assert r.status == 401

    async def test_list_empty(self):
        token = _make_token(uid="usr-1")
        env = make_env(db=MockDB([
            make_stmt(all_results=[]),
            make_stmt(all_results=[]),
        ]))
        r = await worker.api_list_peer_connections(
            self._req("GET", "/api/peers", token=token), env,
        )
        assert r.status == 200
        data = _parse(r)
        assert data["data"]["connections"] == []
        assert data["data"]["pending"] == []

    async def test_list_with_connections(self):
        token = _make_token(uid="usr-1")
        conn_row = MockRow(id="conn-1", sender_id="usr-1", recipient_id="usr-2", activity_id="act-1", created_at="2026-01-01")
        env = make_env(db=MockDB([
            make_stmt(all_results=[conn_row]),
            make_stmt(first=MockRow(name="Bob", username="bob")),
            make_stmt(first=MockRow(title="Python 101")),
            make_stmt(all_results=[]),
        ]))
        r = await worker.api_list_peer_connections(
            self._req("GET", "/api/peers", token=token), env,
        )
        assert r.status == 200
        data = _parse(r)
        assert len(data["data"]["connections"]) == 1
        assert data["data"]["connections"][0]["display_name"] == "Bob"
        assert data["data"]["connections"][0]["activity_title"] == "Python 101"

    async def test_status_unauthenticated(self):
        env = make_env()
        r = await worker.api_peer_connection_status(
            self._req("GET", "/api/peers/status/usr-2"), env, "usr-2",
        )
        assert r.status == 401

    async def test_status_none(self):
        token = _make_token(uid="usr-1")
        env = make_env(db=MockDB([
            make_stmt(first=None),
            make_stmt(first=MockRow(ok=1)),
            make_stmt(first=MockRow(allow_buddy_requests=0)),
        ]))
        r = await worker.api_peer_connection_status(
            self._req("GET", "/api/peers/status/usr-2", token=token), env, "usr-2",
        )
        assert r.status == 200
        data = _parse(r)
        assert data["data"]["status"] == "none"
        assert data["data"]["allow_buddy_requests"] is False

    async def test_status_denied_without_shared_activity_or_connection(self):
        token = _make_token(uid="usr-1")
        pref_stmt = make_stmt(first=MockRow(allow_buddy_requests=1))
        env = make_env(db=MockDB([
            make_stmt(first=None),
            make_stmt(first=None),
            pref_stmt,
        ]))
        r = await worker.api_peer_connection_status(
            self._req("GET", "/api/peers/status/usr-stranger", token=token), env, "usr-stranger",
        )
        assert r.status == 403
        pref_stmt.bind.assert_not_called()

    async def test_status_connected(self):
        token = _make_token(uid="usr-1")
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="conn-1", status="accepted", sender_id="usr-1", recipient_id="usr-2")),
            make_stmt(first=MockRow(allow_buddy_requests=1)),
        ]))
        r = await worker.api_peer_connection_status(
            self._req("GET", "/api/peers/status/usr-2", token=token), env, "usr-2",
        )
        assert r.status == 200
        data = _parse(r)
        assert data["data"]["status"] == "accepted"
        assert data["data"]["is_sender"] is True
        assert data["data"]["allow_buddy_requests"] is True

    async def test_delete_connection_unauthenticated(self):
        env = make_env()
        r = await worker.api_delete_peer_connection(
            self._req("DELETE", "/api/peers/conn-1"), env, "conn-1"
        )
        assert r.status == 401

    async def test_delete_connection_not_found(self):
        token = _make_token(uid="usr-1")
        env = make_env(db=MockDB([
            make_stmt(first=None),
        ]))
        r = await worker.api_delete_peer_connection(
            self._req("DELETE", "/api/peers/conn-1", token=token), env, "conn-1"
        )
        assert r.status == 404

    async def test_delete_connection_success(self):
        token = _make_token(uid="usr-1")
        del_conn_stmt = make_stmt()
        del_pending_mr_stmt = make_stmt()
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="conn-1", sender_id="usr-1", recipient_id="usr-2")),
            del_conn_stmt,
            del_pending_mr_stmt,
        ]))
        r = await worker.api_delete_peer_connection(
            self._req("DELETE", "/api/peers/conn-1", token=token), env, "conn-1"
        )
        assert r.status == 200
        data = _parse(r)
        assert data["data"]["deleted"] is True
        del_conn_stmt.bind.assert_called_once_with("conn-1")
        del_pending_mr_stmt.bind.assert_called_once_with("usr-1", "usr-2", "usr-2", "usr-1")
        del_pending_mr_stmt.bind.return_value.run.assert_awaited_once()

    async def test_send_peer_request_by_email_success(self):
        token = _make_token(uid="usr-1")
        target_user = MockRow(id="usr-2")
        target_prof = MockRow(allow_email_buddy_requests=1)
        sender_row = MockRow(name="Alice", username="alice")
        attempt_stmt = make_stmt()
        attempt_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        insert_stmt = make_stmt()
        env = make_env(db=MockDB([
            attempt_stmt,                       # atomic rate-limit check & attempt insert
            make_stmt(first=target_user),       # lookup target user
            make_stmt(first=target_prof),       # lookup target profile
            make_stmt(first=None),              # check existing connection
            insert_stmt,                        # insert peer connection
            make_stmt(first=sender_row),        # resolve sender display name
            make_stmt(),                        # create notification
            make_stmt(),                        # notification insert
        ]))
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"email": "bob@example.com"}, token=token),
            env,
        )
        assert r.status == 200
        data = _parse(r)
        assert data["message"] == "We will send a request if that user exists"
        assert data.get("data") is None
        assert attempt_stmt.bind.call_args[0][1] == "usr-1"
        attempt_stmt.bind.return_value.run.assert_awaited_once()
        insert_args = insert_stmt.bind.call_args[0]
        assert insert_args[1] == "usr-1"
        assert insert_args[2] == "usr-2"
        insert_stmt.bind.return_value.run.assert_awaited_once()

    async def test_send_peer_request_by_email_target_toggle_off(self):
        token = _make_token(uid="usr-1")
        target_user = MockRow(id="usr-2")
        target_prof = MockRow(allow_email_buddy_requests=0) # toggle off!
        attempt_stmt = make_stmt()
        attempt_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        env = make_env(db=MockDB([
            attempt_stmt,                       # atomic rate limit & attempt insert
            make_stmt(first=target_user),       # lookup target user
            make_stmt(first=target_prof),       # lookup target profile
        ]))
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"email": "bob@example.com"}, token=token),
            env,
        )
        assert r.status == 200
        data = _parse(r)
        # Does not confirm whether sent or user exists:
        assert data["message"] == "We will send a request if that user exists"

    async def test_send_peer_request_by_email_nonexistent_user(self):
        token = _make_token(uid="usr-1")
        attempt_stmt = make_stmt()
        attempt_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        env = make_env(db=MockDB([
            attempt_stmt,                       # atomic rate limit & attempt insert
            make_stmt(first=None),              # user lookup returns none
        ]))
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"email": "unknown@example.com"}, token=token),
            env,
        )
        assert r.status == 200
        data = _parse(r)
        assert data["message"] == "We will send a request if that user exists"

    async def test_send_peer_request_by_email_self(self):
        token = _make_token(uid="usr-1")
        attempt_stmt = make_stmt()
        attempt_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        env = make_env(db=MockDB([
            attempt_stmt,                       # atomic rate limit & attempt insert
            make_stmt(first=MockRow(id="usr-1")), # lookup returns self
        ]))
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"email": "myself@example.com"}, token=token),
            env,
        )
        assert r.status == 200
        data = _parse(r)
        assert data["message"] == "We will send a request if that user exists"

    async def test_send_peer_request_by_email_rate_limited(self):
        token = _make_token(uid="usr-1")
        attempt_stmt = make_stmt()
        attempt_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 0}))
        env = make_env(db=MockDB([
            attempt_stmt,                        # atomic rate limit exceeded
        ]))
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"email": "target@example.com"}, token=token),
            env,
        )
        assert r.status == 429
        assert "Rate limit" in _parse(r)["error"]

    async def test_profile_patch_allow_email_buddy_requests(self):
        token = _make_token(uid="usr-1")
        env = make_env(db=MockDB([
            make_stmt(), # ensure user profile
            make_stmt(), # upsert user_peer_preferences
        ]))
        r = await worker.api_profile(
            self._req("PATCH", "/api/profile", {"allow_email_buddy_requests": True}, token=token),
            env,
        )
        assert r.status == 200
        data = _parse(r)
        assert data["data"]["allow_email_buddy_requests"] is True

    async def test_send_request_host_can_connect_without_enrollment(self):
        token = _make_token(uid="usr-host")
        attempt_stmt = make_stmt()
        attempt_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        insert_stmt = make_stmt()
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1")),                 # activity
            make_stmt(first=None),                                # sender not in enrollments
            make_stmt(first=MockRow(id="act-1")),                 # sender is host
            make_stmt(first=MockRow(id="enr-2")),                 # recipient enrolled
            make_stmt(first=None),                                # recipient host check
            make_stmt(first=MockRow(allow_buddy_requests=1)),
            make_stmt(first=None),                                # existing check
            attempt_stmt,                                         # atomic rate limit
            insert_stmt,
            make_stmt(first=MockRow(name="Host", username="host")),
            make_stmt(),
            make_stmt(),
        ]))
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"recipient_id": "usr-2", "activity_id": "act-1"}, token=token),
            env,
        )
        assert r.status == 200
        assert _parse(r)["data"]["status"] == "pending"
        insert_stmt.bind.return_value.run.assert_awaited_once()

    async def test_send_request_unique_constraint_race_returns_409(self):
        token = _make_token(uid="usr-1")
        attempt_stmt = make_stmt()
        attempt_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        insert_stmt = make_stmt()
        insert_stmt.bind.return_value.run.side_effect = Exception("UNIQUE constraint failed: peer_connections")
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1")),
            make_stmt(first=MockRow(id="enr-1")),
            make_stmt(first=None),
            make_stmt(first=MockRow(id="enr-2")),
            make_stmt(first=None),
            make_stmt(first=MockRow(allow_buddy_requests=1)),
            make_stmt(first=None),
            attempt_stmt,
            insert_stmt,
        ]))
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"recipient_id": "usr-2", "activity_id": "act-1"}, token=token),
            env,
        )
        assert r.status == 409

    async def test_send_peer_request_by_email_reopens_declined_clears_activity(self):
        token = _make_token(uid="usr-1")
        attempt_stmt = make_stmt()
        attempt_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        reopen_stmt = make_stmt()
        prepared_sql = []
        db = MockDB([
            attempt_stmt,
            make_stmt(first=MockRow(id="usr-2")),
            make_stmt(first=MockRow(allow_email_buddy_requests=1)),
            make_stmt(first=MockRow(id="conn-1", status="declined")),
            reopen_stmt,
            make_stmt(first=MockRow(name="Alice", username="alice")),
            make_stmt(),
            make_stmt(),
        ])
        orig_prepare = db.prepare

        def _track(sql):
            prepared_sql.append(sql)
            return orig_prepare(sql)

        db.prepare = _track
        env = make_env(db=db)
        r = await worker.api_send_peer_request(
            self._req("POST", "/api/peers/request", {"email": "bob@example.com"}, token=token),
            env,
        )
        assert r.status == 200
        assert _parse(r)["message"] == "We will send a request if that user exists"
        assert any("activity_id=NULL" in q for q in prepared_sql)
        reopen_stmt.bind.assert_called_with("usr-1", "usr-2", "conn-1")

    async def test_list_pending_and_direct_connection_no_write(self):
        token = _make_token(uid="usr-1")
        conn_row = MockRow(id="conn-1", sender_id="usr-1", recipient_id="usr-2", activity_id=None, created_at="2026-01-01")
        pend_row = MockRow(id="conn-2", sender_id="usr-3", activity_id=None, created_at="2026-01-02")
        prepared_sql = []
        db = MockDB([
            make_stmt(all_results=[conn_row]),
            make_stmt(first=MockRow(name="Bob", username="bob")),
            make_stmt(first=None),  # no message_requests thread yet
            make_stmt(all_results=[pend_row]),
            make_stmt(first=MockRow(name="Charlie", username="charlie")),
        ])
        orig_prepare = db.prepare

        def _track(sql):
            prepared_sql.append(sql)
            return orig_prepare(sql)

        db.prepare = _track
        env = make_env(db=db)
        r = await worker.api_list_peer_connections(self._req("GET", "/api/peers", token=token), env)
        assert r.status == 200
        data = _parse(r)["data"]
        assert len(data["connections"]) == 1
        assert data["connections"][0]["activity_title"] == "Direct Connection"
        assert data["connections"][0]["thread_id"] is None
        assert len(data["pending"]) == 1
        assert data["pending"][0]["sender_name"] == "Charlie"
        assert not any("INSERT" in q.upper() for q in prepared_sql)

    async def test_respond_accept_creates_message_thread(self):
        token = _make_token(uid="usr-2")
        thread_insert_stmt = make_stmt()
        upd_stmt = make_stmt()
        upd_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="conn-1", sender_id="usr-1", activity_id="act-1", status="pending")),
            upd_stmt,               # guarded UPDATE peer_connections FIRST
            make_stmt(first=None),  # no existing message thread
            thread_insert_stmt,     # conditional INSERT message_requests
            make_stmt(first=MockRow(name="Bob", username="bob")),
            make_stmt(),  # pref check
            make_stmt(),  # notif insert
        ]))
        r = await worker.api_respond_peer_request(
            self._req("PATCH", "/api/peers/conn-1/respond", {"action": "accept"}, token=token),
            env, "conn-1",
        )
        assert r.status == 200
        thread_insert_stmt.bind.return_value.run.assert_awaited_once()

    async def test_respond_accept_promotes_existing_pending_message_request(self):
        token = _make_token(uid="usr-2")
        promote_stmt = make_stmt()
        promote_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        upd_stmt = make_stmt()
        upd_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="conn-1", sender_id="usr-1", activity_id="act-1", status="pending")),
            upd_stmt,
            make_stmt(first=MockRow(id="mr-pending", status="pending")),
            promote_stmt,
            make_stmt(first=MockRow(name="Bob", username="bob")),
            make_stmt(),
            make_stmt(),
        ]))
        r = await worker.api_respond_peer_request(
            self._req("PATCH", "/api/peers/conn-1/respond", {"action": "accept"}, token=token),
            env, "conn-1",
        )
        assert r.status == 200
        promote_stmt.bind.assert_called_with("mr-pending")
        promote_stmt.bind.return_value.run.assert_awaited_once()

    async def test_respond_accept_recovers_when_pending_promotion_changes_zero_rows(self):
        token = _make_token(uid="usr-2")
        promote_stmt = make_stmt()
        promote_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 0}))
        fallback_insert_stmt = make_stmt()
        fallback_insert_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        upd_stmt = make_stmt()
        upd_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="conn-1", sender_id="usr-1", activity_id="act-1", status="pending")),
            upd_stmt,
            make_stmt(first=MockRow(id="mr-pending", status="pending")),
            promote_stmt,
            fallback_insert_stmt,
            make_stmt(first=MockRow(name="Bob", username="bob")),
            make_stmt(),
            make_stmt(),
        ]))
        r = await worker.api_respond_peer_request(
            self._req("PATCH", "/api/peers/conn-1/respond", {"action": "accept"}, token=token),
            env, "conn-1",
        )
        assert r.status == 200
        promote_stmt.bind.return_value.run.assert_awaited_once()
        fallback_insert_stmt.bind.return_value.run.assert_awaited_once()

    async def test_respond_accept_rolls_back_connection_when_thread_postcondition_unmet(self):
        token = _make_token(uid="usr-2")
        upd_stmt = make_stmt()
        upd_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        promote_stmt = make_stmt()
        promote_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 0}))
        fallback_insert_stmt = make_stmt()
        fallback_insert_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 0}))
        rollback_stmt = make_stmt()
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="conn-1", sender_id="usr-1", activity_id="act-1", status="pending")),
            upd_stmt,
            make_stmt(first=MockRow(id="mr-pending", status="pending")),
            promote_stmt,
            fallback_insert_stmt,
            make_stmt(first=None),  # postcondition verification finds no accepted thread
            rollback_stmt,          # reverts peer_connections back to pending
        ]))
        r = await worker.api_respond_peer_request(
            self._req("PATCH", "/api/peers/conn-1/respond", {"action": "accept"}, token=token),
            env, "conn-1",
        )
        assert r.status == 500
        rollback_stmt.bind.assert_called_once_with("conn-1", "usr-2")
        rollback_stmt.bind.return_value.run.assert_awaited_once()

    async def test_respond_concurrent_zero_changes_returns_404_no_thread_or_notif(self):
        token = _make_token(uid="usr-2")
        upd_stmt = make_stmt()
        upd_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 0}))
        thread_lookup_stmt = make_stmt()
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="conn-1", sender_id="usr-1", activity_id="act-1", status="pending")),
            upd_stmt,
            thread_lookup_stmt,
        ]))
        r = await worker.api_respond_peer_request(
            self._req("PATCH", "/api/peers/conn-1/respond", {"action": "accept"}, token=token),
            env, "conn-1",
        )
        assert r.status == 404
        thread_lookup_stmt.bind.assert_not_called()

    async def test_respond_accept_repairs_missing_thread_when_already_accepted(self):
        token = _make_token(uid="usr-2")
        repair_insert = make_stmt()
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="conn-1", sender_id="usr-1", activity_id="act-1", status="accepted")),
            make_stmt(first=None),  # no accepted thread yet
            make_stmt(first=None),  # no pending/accepted thread
            repair_insert,
        ]))
        r = await worker.api_respond_peer_request(
            self._req("PATCH", "/api/peers/conn-1/respond", {"action": "accept"}, token=token),
            env, "conn-1",
        )
        assert r.status == 200
        repair_insert.bind.return_value.run.assert_awaited_once()

    async def test_init_db_backfills_accepted_message_requests(self):
        executed_sql = []

        class _RecordingDB:
            def prepare(self, sql):
                executed_sql.append(sql)
                return make_stmt()

        await worker.init_db(make_env(db=_RecordingDB()))
        assert any(
            "INSERT OR IGNORE INTO peer_connections" in sql
            and "FROM message_requests" in sql
            and "status = 'accepted'" in sql
            for sql in executed_sql
        )

    async def test_dispatch_peer_routes(self):
        token = _make_token(uid="usr-1")
        env = make_env(db=MockDB([
            make_stmt(all_results=[]),
            make_stmt(all_results=[]),
        ]))
        r = await worker._dispatch(self._req("GET", "/api/peers", token=token), env)
        assert r.status == 200
        assert _parse(r)["data"] == {"connections": [], "pending": []}

        env_status = make_env(db=MockDB([
            make_stmt(first=None),
            make_stmt(first=MockRow(ok=1)),
            make_stmt(first=MockRow(allow_buddy_requests=1)),
        ]))
        r_status = await worker._dispatch(self._req("GET", "/api/peers/status/usr-2", token=token), env_status)
        assert r_status.status == 200
        assert _parse(r_status)["data"]["allow_buddy_requests"] is True

