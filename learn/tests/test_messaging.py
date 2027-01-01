# Unit tests for privacy-first direct messaging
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


class TestMessagingEndpoints:
    def _req(self, method, url, payload=None, token=None):
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if payload is not None:
            return json_request(url, payload, headers=headers, method=method)
        return MockRequest(method=method, url=f"http://localhost{url}", headers=headers)

    async def test_send_request_unauthenticated_returns_401(self):
        env = make_env()
        r = await worker.api_send_message_request(self._req("POST", "/api/messages/request", {"email": "a@b.com"}), env)
        assert r.status == 401

    async def test_send_request_nonexistent_email_returns_neutral_response(self):
        token = _make_token(uid="usr-sender")
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(cnt=0)),  # rate limit check
            make_stmt(first=None),             # target user lookup
        ]))
        r = await worker.api_send_message_request(self._req("POST", "/api/messages/request", {"email": "unknown@example.com"}, token=token), env)
        assert r.status == 200
        data = _parse(r)
        assert "We'll let the other person know" in data["message"]

    async def test_send_request_rate_limited(self):
        token = _make_token(uid="usr-sender")
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(cnt=5)),  # 5 requests already
        ]))
        r = await worker.api_send_message_request(self._req("POST", "/api/messages/request", {"email": "target@example.com"}, token=token), env)
        assert r.status == 429

    async def test_send_request_non_buddy_returns_neutral_without_creating_request(self):
        token = _make_token(uid="usr-sender")
        insert_stmt = make_stmt()
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(cnt=0)),        # rate limit check
            make_stmt(first=MockRow(id="usr-2")),   # target user lookup
            make_stmt(first=None),                  # peer_connections check (not buddies)
            insert_stmt,
        ]))
        r = await worker.api_send_message_request(
            self._req("POST", "/api/messages/request", {"email": "bob@example.com"}, token=token),
            env,
        )
        assert r.status == 200
        assert "We'll let the other person know" in _parse(r)["message"]
        insert_stmt.bind.assert_not_called()

    async def test_send_request_accepted_buddy_creates_request(self):
        token = _make_token(uid="usr-sender")
        insert_stmt = make_stmt()
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(cnt=0)),        # rate limit check
            make_stmt(first=MockRow(id="usr-2")),   # target user lookup
            make_stmt(first=MockRow(id="conn-1")),  # peer_connections check (accepted buddy)
            make_stmt(first=None),                  # existing message_request check
            insert_stmt,                            # INSERT message_requests
            make_stmt(first=MockRow(name="Alice", username="alice")),
            make_stmt(),                            # pref check
            make_stmt(),                            # notification insert
        ]))
        r = await worker.api_send_message_request(
            self._req("POST", "/api/messages/request", {"email": "bob@example.com"}, token=token),
            env,
        )
        assert r.status == 200
        insert_stmt.bind.return_value.run.assert_awaited_once()

    async def test_respond_to_request_accept(self):
        token = _make_token(uid="usr-target")
        req_row = MockRow(id="req-1", from_user_id="usr-sender", activity_id=None)
        upd_stmt = make_stmt()
        upd_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        env = make_env(db=MockDB([
            make_stmt(first=req_row),                # SELECT request
            upd_stmt,                                # UPDATE request status
            make_stmt(first=MockRow(id="conn-1", status="accepted")),  # existing buddy
        ]))
        r = await worker.api_respond_to_message_request(
            self._req("PATCH", "/api/messages/request/req-1", {"action": "accept"}, token=token),
            env, "req-1"
        )
        assert r.status == 200
        data = _parse(r)
        assert data["data"]["status"] == "accepted"

    async def test_respond_to_request_accept_legacy_pending_creates_accepted_buddy(self):
        token = _make_token(uid="usr-target")
        req_row = MockRow(id="req-legacy", from_user_id="usr-sender", activity_id="act-1")
        upd_stmt = make_stmt()
        upd_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 1}))
        buddy_insert_stmt = make_stmt()
        env = make_env(db=MockDB([
            make_stmt(first=req_row),  # SELECT request
            upd_stmt,                  # UPDATE message_requests -> accepted
            make_stmt(first=None),     # no existing peer_connections row
            buddy_insert_stmt,         # INSERT OR IGNORE accepted peer_connections
        ]))
        r = await worker.api_respond_to_message_request(
            self._req("PATCH", "/api/messages/request/req-legacy", {"action": "accept"}, token=token),
            env, "req-legacy"
        )
        assert r.status == 200
        assert _parse(r)["data"]["status"] == "accepted"
        buddy_insert_stmt.bind.return_value.run.assert_awaited_once()
        assert buddy_insert_stmt.bind.call_args[0][1:4] == ("usr-sender", "usr-target", "act-1")

    async def test_respond_to_request_stale_decline_returns_404(self):
        token = _make_token(uid="usr-target")
        req_row = MockRow(id="req-1", from_user_id="usr-sender")
        upd_stmt = make_stmt()
        upd_stmt.bind.return_value.run = AsyncMock(return_value=MockRow(meta={"changes": 0}))
        env = make_env(db=MockDB([
            make_stmt(first=req_row),  # SELECT request (was pending)
            upd_stmt,                  # guarded UPDATE sees 0 changes (already promoted)
        ]))
        r = await worker.api_respond_to_message_request(
            self._req("PATCH", "/api/messages/request/req-1", {"action": "decline"}, token=token),
            env, "req-1"
        )
        assert r.status == 404
        upd_stmt.bind.assert_called_with("declined", "req-1", "usr-target")
        upd_stmt.bind.return_value.run.assert_awaited_once()

    async def test_list_message_requests(self):
        token = _make_token(uid="usr-target")
        rows = [MockRow(id="req-1", from_user_id="usr-sender", created_at="2026-01-01", source="email", activity_id=None)]
        sender_row = MockRow(id="usr-sender", name="Sender Name", username="sender")
        env = make_env(db=MockDB([
            make_stmt(all_results=rows),
            make_stmt(all_results=[sender_row]),
        ]))
        r = await worker.api_list_message_requests(self._req("GET", "/api/messages/requests", token=token), env)
        assert r.status == 200
        data = _parse(r)
        assert len(data["data"]["requests"]) == 1
        assert data["data"]["requests"][0]["id"] == "req-1"
        assert data["data"]["requests"][0]["from_user_name"] == "Sender Name"

    async def test_list_message_threads(self):
        token = _make_token(uid="usr-1")
        threads_rows = [MockRow(id="th-1", from_user_id="usr-1", to_user_id="usr-2", created_at="2026-01-01", source="email", activity_id=None)]
        other_user = MockRow(id="usr-2", name="Bob Martinez", username="bob")
        buddy_row = MockRow(sender_id="usr-1", recipient_id="usr-2")
        env = make_env(db=MockDB([
            make_stmt(all_results=threads_rows),
            make_stmt(all_results=[buddy_row]), # peer_connections query
            make_stmt(all_results=[other_user]),
            make_stmt(first=None),  # unread check
        ]))
        r = await worker.api_list_message_threads(self._req("GET", "/api/messages/threads", token=token), env)
        assert r.status == 200
        data = _parse(r)
        assert len(data["data"]["threads"]) == 1
        assert data["data"]["threads"][0]["other_user_name"] == "Bob Martinez"

    async def test_send_thread_message(self):
        token = _make_token(uid="usr-1")
        thread_row = MockRow(id="th-1", from_user_id="usr-1", to_user_id="usr-2", status="accepted")
        buddy_row = MockRow(id="conn-1")
        env = make_env(db=MockDB([
            make_stmt(first=thread_row),  # SELECT thread
            make_stmt(first=buddy_row),   # SELECT peer_connections check
            make_stmt(),                   # INSERT legacy_records
            make_stmt(first=None),         # SELECT sender display name
            make_stmt(),                   # notification
        ]))
        r = await worker.api_send_thread_message(
            self._req("POST", "/api/messages/threads/th-1/send", {"message": "Hello!"}, token=token),
            env, "th-1"
        )
        assert r.status == 200
        data = _parse(r)
        assert data["data"]["content"] == "Hello!"

    async def test_send_thread_message_blocked_when_not_buddies(self):
        token = _make_token(uid="usr-1")
        thread_row = MockRow(id="th-1", from_user_id="usr-1", to_user_id="usr-2", status="accepted")
        env = make_env(db=MockDB([
            make_stmt(first=thread_row),  # SELECT thread
            make_stmt(first=None),        # SELECT peer_connections check (not buddies)
        ]))
        r = await worker.api_send_thread_message(
            self._req("POST", "/api/messages/threads/th-1/send", {"message": "Hello!"}, token=token),
            env, "th-1"
        )
        assert r.status == 403
        data = _parse(r)
        assert "study buddies" in data["error"]

    async def test_activity_message_blocked_when_not_buddies(self):
        token = _make_token(uid="usr-1")
        act_row = MockRow(id="act-1", host_id="usr-host")
        enroll_row = MockRow(id="enr-1")
        env = make_env(db=MockDB([
            make_stmt(first=act_row),       # act lookup
            make_stmt(first=enroll_row),   # sender enrolled
            make_stmt(first=enroll_row),   # target enrolled
            make_stmt(first=None),         # peer_connections check (not buddies)
        ]))
        r = await worker.api_send_activity_message_request(
            self._req("POST", "/api/activities/act-1/message/usr-2", token=token),
            env, "act-1", "usr-2"
        )
        assert r.status == 403
        data = _parse(r)
        assert "study buddies" in data["error"]

    async def test_list_message_threads_excludes_non_buddies(self):
        token = _make_token(uid="usr-1")
        threads_rows = [
            MockRow(id="th-1", from_user_id="usr-1", to_user_id="usr-2", created_at="2026-01-01", source="email", activity_id=None),
            MockRow(id="th-2", from_user_id="usr-1", to_user_id="usr-3", created_at="2026-01-01", source="email", activity_id=None),
        ]
        buddy_row = MockRow(sender_id="usr-1", recipient_id="usr-2")
        env = make_env(db=MockDB([
            make_stmt(all_results=threads_rows),
            make_stmt(all_results=[buddy_row]),
            make_stmt(all_results=[MockRow(id="usr-2", name="Bob Martinez", username="bob")]),
            make_stmt(first=None),
        ]))
        r = await worker.api_list_message_threads(self._req("GET", "/api/messages/threads", token=token), env)
        assert r.status == 200
        threads = _parse(r)["data"]["threads"]
        assert len(threads) == 1
        assert threads[0]["id"] == "th-1"

    async def test_get_thread_messages_allowed_for_buddies(self):
        token = _make_token(uid="usr-1")
        thread_row = MockRow(id="th-1", from_user_id="usr-1", to_user_id="usr-2")
        env = make_env(db=MockDB([
            make_stmt(first=thread_row),
            make_stmt(first=MockRow(id="conn-1")),  # accepted buddy
            make_stmt(),                             # mark notifications read
            make_stmt(first=MockRow(name="Bob", username="bob")),
            make_stmt(all_results=[]),
        ]))
        r = await worker.api_get_thread_messages(
            self._req("GET", "/api/messages/threads/th-1", token=token),
            env, "th-1",
        )
        assert r.status == 200
        data = _parse(r)["data"]
        assert data["thread"]["id"] == "th-1"
        assert data["thread"]["other_user_name"] == "Bob"

    async def test_get_thread_messages_blocked_when_not_buddies(self):
        token = _make_token(uid="usr-1")
        thread_row = MockRow(id="th-1", from_user_id="usr-1", to_user_id="usr-2")
        env = make_env(db=MockDB([
            make_stmt(first=thread_row),
            make_stmt(first=None),  # not buddies
        ]))
        r = await worker.api_get_thread_messages(
            self._req("GET", "/api/messages/threads/th-1", token=token),
            env, "th-1",
        )
        assert r.status == 403
        assert "study buddies" in _parse(r)["error"]

    async def test_activity_contacts_includes_peer_status(self):
        token = _make_token(uid="usr-1")
        env = make_env(db=MockDB([
            make_stmt(first=MockRow(id="act-1", host_id="usr-1")),                 # activity
            make_stmt(first=None),                                                  # host enrollment lookup
            make_stmt(all_results=[MockRow(user_id="usr-2")]),                     # enrollees
            make_stmt(all_results=[MockRow(id="usr-2", name="Bob", username="bob")]),
            make_stmt(all_results=[MockRow(user_id="usr-2", allow_buddy_requests=1)]),
            make_stmt(all_results=[MockRow(id="conn-1", sender_id="usr-1", recipient_id="usr-2", status="accepted")]),
            make_stmt(first=MockRow(id="th-1", status="accepted")),
        ]))
        r = await worker.api_activity_contacts(
            self._req("GET", "/api/activities/act-1/contacts", token=token),
            env, "act-1",
        )
        assert r.status == 200
        contacts = _parse(r)["data"]["contacts"]
        assert len(contacts) == 1
        assert contacts[0]["allow_buddy_requests"] is True
        assert contacts[0]["peer_status"] == "accepted"
        assert contacts[0]["peer_connection_id"] == "conn-1"
        assert contacts[0]["peer_is_sender"] is True


