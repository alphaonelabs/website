"""
End-to-end HTTP flow tests routed through `worker.on_fetch`.
"""

import base64
import json
from tests.helpers import load_worker, MockRequest, MockRow, MockDB, make_env, make_stmt, json_request

worker = load_worker()

SECRET = "test-encryption-key"
JWT = "test-jwt-secret"


def _parse(resp):
    return json.loads(resp.body)


def _enc(val: str) -> str:
    """Compute mock-AES ciphertext synchronously (IV = 12 zero bytes, ct = plaintext)."""
    return "v1:" + base64.b64encode(b"\x00" * 12 + val.encode("utf-8")).decode("ascii")


def _token(uid="user-1", username="alice", role="member"):
    return worker.create_token(uid, username, role, JWT)


class TestLearnE2EFlows:
    """Multi-step user journeys exercised via the top-level worker.on_fetch entrypoint."""

    async def test_e2e_login_and_fetch_profile(self):
        pw_hash = worker.hash_password("AlphaOne!2026Secure", "alice")
        login_row = MockRow(
            id="uid-alice",
            password_hash=pw_hash,
            role=_enc("member"),
            name=_enc("Alice"),
            username=_enc("alice"),
            email_verified=1,
            avatar_url=None,
        )
        profile_row = MockRow(
            id="uid-alice",
            username=_enc("alice"),
            name=_enc("Alice"),
            email=_enc("alice@example.com"),
            role=_enc("member"),
            bio=_enc("Learner"),
            expertise=_enc("Python"),
            avatar_url=None,
            discord_username=None,
            slack_username=None,
            github_username=None,
            is_teacher=0,
            is_profile_public=1,
            how_did_you_hear_about_us=None,
            referral_code=_enc("REF123"),
            referral_earnings_cents=0,
            referred_by_user_id="",
            created_at="2026-01-01",
        )
        ensure_row = MockRow(
            referral_code=_enc("REF123"),
            referral_code_hash="hash",
            referral_earnings_cents=0,
            referred_by_user_id="",
        )

        # Step 1: Login via POST /api/login
        login_env = make_env(db=MockDB([make_stmt(first=login_row)]))
        login_req = json_request(
            "/api/login",
            {"username": "alice", "password": "AlphaOne!2026Secure"},
            headers={"CF-Connecting-IP": "127.0.0.1"},
        )
        login_resp = await worker.on_fetch(login_req, login_env)
        assert login_resp.status == 200
        token = _parse(login_resp)["data"]["token"]
        assert token

        # Step 2: Unauthenticated GET /api/profile returns 401
        unauth_resp = await worker.on_fetch(
            MockRequest(method="GET", url="http://localhost/api/profile"),
            make_env(),
        )
        assert unauth_resp.status == 401

        # Step 3: Authenticated GET /api/profile returns decrypted user profile
        profile_env = make_env(
            db=MockDB([
                make_stmt(first=ensure_row),  # _ensure_user_profile lookup
                make_stmt(),                  # _ensure_user_profile update/check
                make_stmt(first=profile_row), # SELECT user profile
            ])
        )
        profile_req = MockRequest(
            method="GET",
            url="http://localhost/api/profile",
            headers={"Authorization": f"Bearer {token}"},
        )
        profile_resp = await worker.on_fetch(profile_req, profile_env)
        assert profile_resp.status == 200
        profile_data = _parse(profile_resp)["profile"]
        assert profile_data["username"] == "alice"
        assert profile_data["bio"] == "Learner"

    async def test_e2e_create_list_and_join_activity(self):
        host_tok = _token(uid="host-1", username="hostalice", role="host")
        student_tok = _token(uid="student-1", username="bob", role="member")

        # Step 1: Host creates an activity via POST /api/activities
        create_env = make_env(db=MockDB([make_stmt(first=None), make_stmt()]))
        create_req = json_request(
            "/api/activities",
            {"title": "E2E Python Lab", "description": "Hands-on lab", "type": "course"},
            headers={"Authorization": f"Bearer {host_tok}"},
        )
        create_resp = await worker.on_fetch(create_req, create_env)
        assert create_resp.status == 200
        created = _parse(create_resp)["data"]
        act_id = created["id"]
        assert created["title"] == "E2E Python Lab"

        # Step 2: Public GET /api/activities lists the activity
        list_row = MockRow(
            id=act_id,
            slug=created["slug"],
            title="E2E Python Lab",
            description=_enc("Hands-on lab"),
            type="course",
            format="self_paced",
            schedule_type="ongoing",
            price_cents=0,
            max_students=0,
            invite_only=0,
            status="published",
            host_id="host-1",
            host_name_enc=_enc("Host Alice"),
            host_username_enc=_enc("hostalice"),
            participant_count=0,
            session_count=0,
            cover_image_url="",
            created_at="2026-01-01",
        )
        list_env = make_env(db=MockDB([make_stmt(all_results=[list_row]), make_stmt(all_results=[])]))
        list_resp = await worker.on_fetch(
            MockRequest(method="GET", url="http://localhost/api/activities"),
            list_env,
        )
        assert list_resp.status == 200
        activities = _parse(list_resp)["activities"]
        assert len(activities) == 1
        assert activities[0]["id"] == act_id

        # Step 3: Student joins the activity via POST /api/join
        join_env = make_env(db=MockDB([make_stmt(first=MockRow(id=act_id)), make_stmt()]))
        join_req = json_request(
            "/api/join",
            {"activity_id": act_id},
            headers={"Authorization": f"Bearer {student_tok}"},
        )
        join_resp = await worker.on_fetch(join_req, join_env)
        assert join_resp.status == 200
        assert _parse(join_resp)["success"] is True

    async def test_e2e_user_cart_add_get_and_clear(self):
        user_tok = _token(uid="uid-cart", username="cartuser", role="member")
        auth_headers = {"Authorization": f"Bearer {user_tok}"}
        act_row = MockRow(
            id="paid-act-1",
            title="Paid Workshop",
            price_cents=2500,
            status="published",
            invite_only=0,
            max_students=0,
        )
        # Step 1: Add item to cart as authenticated user
        add_env = make_env(
            db=MockDB([
                make_stmt(first=act_row),     # activity lookup
                make_stmt(first=None),        # existing enrollment lookup
                make_stmt(first=None),        # existing cart lookup
                make_stmt(),                  # insert cart
                make_stmt(first=None),        # existing cart item lookup
                make_stmt(),                  # insert cart item
                make_stmt(all_results=[]),    # reload cart items
            ])
        )
        add_req = json_request(
            "/api/cart/items",
            {"activity_id": "paid-act-1"},
            headers=auth_headers,
        )
        add_resp = await worker.on_fetch(add_req, add_env)
        assert add_resp.status == 200

        # Step 2: Fetch cart via GET /api/cart
        cart_row = MockRow(id="cart-1")
        cart_item_row = MockRow(
            id="ci-1",
            activity_id="paid-act-1",
            session_id="",
            title="Paid Workshop",
            slug="paid-workshop",
            type="workshop",
            format="live",
            price_cents=2500,
            unit_price_cents=2500,
            quantity=1,
            created_at="2026-01-01",
        )
        get_env = make_env(
            db=MockDB([
                make_stmt(first=cart_row),
                make_stmt(all_results=[cart_item_row]),
            ])
        )
        get_req = MockRequest(
            method="GET",
            url="http://localhost/api/cart",
            headers=auth_headers,
        )
        get_resp = await worker.on_fetch(get_req, get_env)
        assert get_resp.status == 200
        cart_data = _parse(get_resp)
        assert len(cart_data["items"]) == 1
        assert cart_data["items"][0]["activity_id"] == "paid-act-1"

        # Step 3: Clear cart via DELETE /api/cart
        del_env = make_env(db=MockDB([make_stmt(first=cart_row), make_stmt()]))
        del_req = MockRequest(
            method="DELETE",
            url="http://localhost/api/cart",
            headers=auth_headers,
        )
        del_resp = await worker.on_fetch(del_req, del_env)
        assert del_resp.status == 200
        cleared = _parse(del_resp)
        assert cleared["items"] == []
        assert cleared["subtotal_cents"] == 0

    async def test_e2e_cors_preflight_and_referral_redirect(self):
        opt_resp = await worker.on_fetch(
            MockRequest(method="OPTIONS", url="http://localhost/api/activities"),
            make_env(),
        )
        assert opt_resp.status == 204
        assert opt_resp.headers.get("Access-Control-Allow-Origin") == "*"

        ref_resp = await worker.on_fetch(
            MockRequest(method="GET", url="http://localhost/ref/FRIEND50"),
            make_env(),
        )
        assert ref_resp.status == 302
        assert ref_resp.headers.get("Location") == "/login?tab=register&referral_code=FRIEND50"
