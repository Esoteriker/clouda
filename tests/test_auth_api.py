from __future__ import annotations

import json
import re
import time

import jwt

from app.core.security import JwtService
from tests.conftest import JWT_SECRET, ROOT_EMAIL, ROOT_PASSWORD, Ctx, api, cookie_attrs, find_cookie

ENVELOPE_KEYS = {"code", "message", "timestamp"}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def expired_token(subject: str = ROOT_EMAIL) -> str:
    now = int(time.time())
    return jwt.encode({"sub": subject, "iat": now - 7200, "exp": now - 60}, JWT_SECRET.encode(), algorithm="HS256")


# ---------------------------------------------------------------------------------------- login / cookies
async def test_login_response_matches_what_the_frontend_reads(ctx: Ctx):
    body = (await ctx.login()).json()
    assert set(body) == {"id", "email", "name", "role", "cpuCredit", "profile"}  # "name", not "username"
    assert body["email"] == ROOT_EMAIL
    assert body["role"] == "ADMIN"
    assert body["cpuCredit"] == 100
    assert body["profile"] is None
    assert body["id"] == "00000000-0000-0000-0000-000000000000"


async def test_login_sets_http_only_cookies_like_spring(ctx: Ctx):
    response = await ctx.login()

    access = cookie_attrs(find_cookie(response, "access_token"))
    assert {"httponly", "secure"} <= set(access)
    assert access["samesite"].lower() == "none"
    assert access["max-age"] == str(30 * 60)
    assert access["path"] == "/"

    refresh = cookie_attrs(find_cookie(response, "refresh_token"))
    assert {"httponly", "secure"} <= set(refresh)
    assert refresh["samesite"].lower() == "none"
    assert refresh["max-age"] == str(2 * 24 * 60 * 60)
    assert refresh["path"] == "/backend/api/auth/refresh-token"  # only sent to the refresh endpoint


async def test_tokens_are_not_part_of_the_response_body(ctx: Ctx):
    body = (await ctx.login()).json()
    assert "accessToken" not in body and "refreshToken" not in body


async def test_login_failures_use_the_error_envelope(ctx: Ctx):
    wrong_password = await ctx.client.post(api("/api/auth/login"), json={"email": ROOT_EMAIL, "password": "nope"})
    assert wrong_password.status_code == 401
    assert set(wrong_password.json()) == ENVELOPE_KEYS
    assert wrong_password.json()["code"] == 401
    assert wrong_password.json()["message"] == "Invalid password"

    unknown = await ctx.client.post(api("/api/auth/login"), json={"email": "ghost@x.com", "password": "pw"})
    assert unknown.status_code == 404
    assert unknown.json()["message"] == "User not found"


async def test_malformed_body_is_a_400_with_message(ctx: Ctx):
    response = await ctx.client.post(api("/api/auth/login"), json={"email": ROOT_EMAIL})
    assert response.status_code == 400
    assert set(response.json()) == ENVELOPE_KEYS
    assert "password" in response.json()["message"]


# ---------------------------------------------------------------------------------------- authentication
async def test_protected_endpoints_require_a_token(ctx: Ctx):
    anon = await ctx.new_client()
    for method, path in [
        ("GET", "/api/projects/some-id"),
        ("GET", "/api/jobs/some-id"),
        ("POST", "/api/auth/logout"),
        ("POST", "/api/auth/invite"),
        ("POST", "/api/jobs/openJob/xtalk"),
        ("GET", "/api/jobs/jobInfo/xtalk?jobId=x"),
        ("GET", "/api/jobs/output/svg/preview?jobId=x"),
        ("PUT", "/api/auth/update"),
        ("PUT", "/api/auth/change-password"),
        ("GET", "/api/auth/users"),
        ("GET", "/api/auth/some-id/profile"),
    ]:
        response = await anon.request(method, api(path))
        assert response.status_code == 401, (method, path)
        assert response.json()["code"] == 401


async def test_public_endpoints_need_no_token(ctx: Ctx):
    anon = await ctx.new_client()
    # (these answer on their merits - 404 / 400 - instead of asking for a login)
    assert (await anon.post(api("/api/auth/forgot-password"), json={"email": "ghost@x.com"})).status_code == 404
    verify = await anon.post(api("/api/auth/verify-reset-code"), json={"identifier": "ghost@x.com", "code": "000000"})
    assert verify.status_code == 400
    register = await anon.post(
        api("/api/auth/register"), params={"token": "x"}, json={"username": "u", "email": "e@x.com", "password": "p"}
    )
    assert register.status_code == 400
    assert (await anon.post(api("/api/auth/login"), json={"email": "ghost@x.com", "password": "p"})).status_code == 404
    assert (await anon.get(api("/health"))).status_code == 200


async def test_bearer_header_authenticates(ctx: Ctx):
    token = JwtService(JWT_SECRET).generate_access_token(ROOT_EMAIL)
    anon = await ctx.new_client()
    response = await anon.get(api("/api/auth/users"), headers=bearer(token))
    assert response.status_code == 200


async def test_cookie_authenticates(admin: Ctx):
    assert (await admin.client.get(api("/api/auth/users"))).status_code == 200


async def test_expired_token_is_401_token_expired(ctx: Ctx):
    anon = await ctx.new_client()
    response = await anon.get(api("/api/auth/users"), headers=bearer(expired_token()))
    assert response.status_code == 401
    assert response.json()["message"] == "Token expired"


async def test_invalid_token_is_403_invalid_token(ctx: Ctx):
    anon = await ctx.new_client()
    response = await anon.get(api("/api/auth/users"), headers=bearer("garbage.token.value"))
    assert response.status_code == 403
    assert response.json()["message"] == "Invalid token"


async def test_token_of_unknown_user_is_rejected(ctx: Ctx):
    token = JwtService(JWT_SECRET).generate_access_token("ghost@x.com")
    anon = await ctx.new_client()
    assert (await anon.get(api("/api/auth/users"), headers=bearer(token))).status_code == 401


async def test_invitation_token_cannot_be_used_as_access_token(ctx: Ctx):
    token = JwtService(JWT_SECRET).generate_invitation_token(ROOT_EMAIL)
    anon = await ctx.new_client()
    response = await anon.get(api("/api/auth/users"), headers=bearer(token))
    assert response.status_code == 403
    assert "Invitation token" in response.json()["message"]


async def test_stale_cookie_does_not_break_public_endpoints(ctx: Ctx):
    """Token checks only happen where authentication is required (Spring would fail the login here)."""
    anon = await ctx.new_client()
    response = await anon.post(
        api("/api/auth/login"),
        json={"email": ROOT_EMAIL, "password": ROOT_PASSWORD},
        headers={"Cookie": f"access_token={expired_token()}"},
    )
    assert response.status_code == 200


# ---------------------------------------------------------------------------------------- refresh / logout
async def test_refresh_issues_a_new_access_cookie(ctx: Ctx):
    await ctx.login()
    response = await ctx.client.post(api("/api/auth/refresh-token"))
    assert response.status_code == 200
    assert response.json() == {"message": "Token refreshed successfully"}
    assert cookie_attrs(find_cookie(response, "access_token"))["max-age"] == str(30 * 60)


async def test_refresh_without_cookie_is_401(ctx: Ctx):
    anon = await ctx.new_client()
    assert (await anon.post(api("/api/auth/refresh-token"))).status_code == 401


async def test_refresh_with_garbage_cookie_is_403(ctx: Ctx):
    anon = await ctx.new_client()
    response = await anon.post(api("/api/auth/refresh-token"), headers={"Cookie": "refresh_token=garbage"})
    assert response.status_code == 403
    assert response.json() == {"message": "Invalid or expired refresh token"}


async def test_refresh_with_expired_cookie_is_401(ctx: Ctx):
    anon = await ctx.new_client()
    response = await anon.post(api("/api/auth/refresh-token"), headers={"Cookie": f"refresh_token={expired_token()}"})
    assert response.status_code == 401
    assert response.json()["message"] == "Token expired"


async def test_logout_expires_both_cookies(admin: Ctx):
    response = await admin.client.post(api("/api/auth/logout"))
    assert response.status_code == 200
    assert response.json() == {"message": "Logout successful"}
    assert cookie_attrs(find_cookie(response, "access_token"))["max-age"] == "0"
    refresh = cookie_attrs(find_cookie(response, "refresh_token"))
    assert refresh["max-age"] == "0" and refresh["path"] == "/backend/api/auth/refresh-token"
    # the browser (cookie jar) has dropped the session
    assert (await admin.client.get(api("/api/auth/users"))).status_code == 401


# ---------------------------------------------------------------------------------------- invitation / register
async def _invite_token(ctx: Ctx, email: str, host: str = ROOT_EMAIL) -> str:
    response = await ctx.client.post(api("/api/auth/invite"), json={"email": email, "hostMail": host})
    assert response.status_code == 200, response.text
    await ctx.settle()
    [mail] = ctx.mailbox.to(email)
    match = re.search(r"invitationToken=([\w.\-]+)", ctx.mailbox.html_of(mail))
    assert match, ctx.mailbox.html_of(mail)
    return match.group(1)


async def test_invite_then_register_flow(admin: Ctx):
    token = await _invite_token(admin, "new@x.com")
    [mail] = admin.mailbox.to("new@x.com")
    assert mail["Subject"] == "Complete Registration"
    plain = mail.get_body(preferencelist=("plain",)).get_content()
    assert plain.startswith("Please visit: https://frontend.test?invitationToken=")

    newcomer = await admin.new_client()
    response = await newcomer.post(
        api("/api/auth/register"),
        params={"token": token},
        json={"username": "Newbie", "email": "new@x.com", "password": "pw-123456"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["role"] == "GUEST" and body["name"] == "Newbie" and body["cpuCredit"] == 0
    assert json.loads(body["profile"]) == {"autoSave": 10}  # the profile travels as a JSON *string*
    assert find_cookie(response, "access_token") and find_cookie(response, "refresh_token")
    # the new session works immediately
    assert (await newcomer.get(api(f"/api/auth/{body['id']}/profile"))).json() == {"autoSave": 10}


async def test_register_rejects_token_for_another_email(admin: Ctx):
    token = await _invite_token(admin, "new@x.com")
    response = await admin.client.post(
        api("/api/auth/register"), params={"token": token},
        json={"username": "Mallory", "email": "other@x.com", "password": "pw"},
    )
    assert response.status_code == 400
    assert response.json() == {"error": "Invalid or mismatched token"}


async def test_register_rejects_a_normal_access_token(admin: Ctx):
    token = JwtService(JWT_SECRET).generate_access_token("new@x.com")
    response = await admin.client.post(
        api("/api/auth/register"), params={"token": token},
        json={"username": "X", "email": "new@x.com", "password": "pw"},
    )
    assert response.status_code == 400


async def test_register_requires_the_token_parameter(ctx: Ctx):
    response = await ctx.client.post(
        api("/api/auth/register"), json={"username": "X", "email": "new@x.com", "password": "pw"}
    )
    assert response.status_code == 400


async def test_register_existing_email_conflicts(admin: Ctx):
    await admin.create_user("taken@x.com")
    token = JwtService(JWT_SECRET).generate_invitation_token("taken@x.com")
    response = await admin.client.post(
        api("/api/auth/register"), params={"token": token},
        json={"username": "Dup", "email": "taken@x.com", "password": "pw"},
    )
    assert response.status_code == 409
    assert response.json()["message"] == "Email already exists."


async def test_invite_rules(admin: Ctx):
    await admin.create_user("guest@x.com")
    # only administrators may invite
    forbidden = await admin.client.post(api("/api/auth/invite"), json={"email": "a@x.com", "hostMail": "guest@x.com"})
    assert forbidden.status_code == 403 and forbidden.json()["message"] == "Insufficient user privileges"
    # unknown host
    assert (await admin.client.post(api("/api/auth/invite"), json={"email": "a@x.com", "hostMail": "ghost@x.com"})).status_code == 404
    # invitee already registered
    conflict = await admin.client.post(api("/api/auth/invite"), json={"email": "guest@x.com", "hostMail": ROOT_EMAIL})
    assert conflict.status_code == 409
    await admin.settle()
    assert admin.mailbox.messages == []  # nothing was sent in any of the failing cases


async def test_invite_requires_a_logged_in_administrator(admin: Ctx):
    """Inviting needs a logged-in administrator: naming an admin as ``hostMail`` is not enough."""
    body = {"email": "new@x.com", "hostMail": ROOT_EMAIL}

    anonymous = await admin.new_client()
    assert (await anonymous.post(api("/api/auth/invite"), json=body)).status_code == 401  # naming the admin is not enough

    await admin.create_user("guest@x.com", password="pw-123456")
    guest, _ = await _login_as(admin, "guest@x.com", "pw-123456")
    for host in (ROOT_EMAIL, "guest@x.com"):  # neither borrowing an admin's address nor using their own helps
        response = await guest.post(api("/api/auth/invite"), json={"email": "new@x.com", "hostMail": host})
        assert response.status_code == 403 and response.json()["message"] == "Access Denied"
    await admin.settle()
    assert admin.mailbox.messages == []  # no invitation went out

    # an administrator can, and the host is still verified as before
    assert (await admin.client.post(api("/api/auth/invite"), json=body)).status_code == 200
    await admin.settle()
    assert len(admin.mailbox.to("new@x.com")) == 1
    not_an_admin = await admin.client.post(api("/api/auth/invite"), json={"email": "x@x.com", "hostMail": "guest@x.com"})
    assert not_an_admin.status_code == 403 and not_an_admin.json()["message"] == "Insufficient user privileges"


# ---------------------------------------------------------------------------------------- password flows
async def test_password_reset_flow(ctx: Ctx):
    await ctx.create_user("u@x.com", password="old-pass")
    assert (await ctx.client.post(api("/api/auth/forgot-password"), json={"email": "u@x.com"})).json() == {
        "message": "Reset password code sent to your email"
    }
    await ctx.settle()
    [mail] = ctx.mailbox.to("u@x.com")
    assert mail["Subject"] == "Password Reset Code"
    code = re.search(r"code is: (\d{6})", mail.get_body(preferencelist=("plain",)).get_content()).group(1)
    assert code in ctx.mailbox.html_of(mail)
    assert "3 minutes" in ctx.mailbox.html_of(mail)  # reflects the configured expiry

    wrong = "000000" if code != "000000" else "111111"
    bad = await ctx.client.post(api("/api/auth/verify-reset-code"), json={"identifier": "u@x.com", "code": wrong})
    assert bad.status_code == 400 and bad.json() == {"error": "Invalid verification code"}

    good = await ctx.client.post(api("/api/auth/verify-reset-code"), json={"identifier": "u@x.com", "code": code})
    assert good.status_code == 200 and good.json()["message"] == "Verification successful"
    token = good.json()["token"]

    # the frontend now sets the new password with that token as a bearer token
    anon = await ctx.new_client()
    updated = await anon.put(api("/api/auth/update"), json={"email": "u@x.com", "password": "new-pass"}, headers=bearer(token))
    assert updated.status_code == 200 and updated.json() == {"message": "User updated successfully"}
    assert (await anon.post(api("/api/auth/login"), json={"email": "u@x.com", "password": "old-pass"})).status_code == 401
    assert (await anon.post(api("/api/auth/login"), json={"email": "u@x.com", "password": "new-pass"})).status_code == 200

    # a code can be used only once
    again = await ctx.client.post(api("/api/auth/verify-reset-code"), json={"identifier": "u@x.com", "code": code})
    assert again.status_code == 400 and again.json() == {"error": "Invalid or expired verification code"}


async def test_forgot_password_for_unknown_user_is_404(ctx: Ctx):
    response = await ctx.client.post(api("/api/auth/forgot-password"), json={"email": "ghost@x.com"})
    assert response.status_code == 404


async def test_change_password(admin: Ctx):
    wrong = await admin.client.put(
        api("/api/auth/change-password"),
        json={"email": ROOT_EMAIL, "oldPassword": "not-it", "newPassword": "brand-new"},
    )
    assert wrong.status_code == 400 and wrong.json()["message"] == "Old password is incorrect"

    ok = await admin.client.put(
        api("/api/auth/change-password"),
        json={"email": ROOT_EMAIL, "oldPassword": ROOT_PASSWORD, "newPassword": "brand-new"},
    )
    assert ok.status_code == 200 and ok.json() == {"message": "Password updated successfully"}
    fresh = await admin.new_client()
    assert (await fresh.post(api("/api/auth/login"), json={"email": ROOT_EMAIL, "password": "brand-new"})).status_code == 200


async def test_update_user(admin: Ctx):
    assert (await admin.client.put(api("/api/auth/update"), json={"username": "x"})).status_code == 400
    assert (await admin.client.put(api("/api/auth/update"), json={"email": "ghost@x.com"})).status_code == 404

    ok = await admin.client.put(api("/api/auth/update"), json={"email": ROOT_EMAIL, "username": "Root user"})
    assert ok.status_code == 200
    assert (await admin.login()).json()["name"] == "Root user"


async def _login_as(ctx: Ctx, email: str, password: str):
    """A fresh browser logged in as ``email``; returns ``(client, login_response)``."""
    client = await ctx.new_client()
    response = await client.post(api("/api/auth/login"), json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return client, response


async def test_a_user_can_update_only_their_own_account(admin: Ctx):
    """Changing an account (password, name) is for its owner and for administrators."""
    await admin.create_user("alice@x.com", "alice-pw", username="Alice")
    await admin.create_user("bob@x.com", "bob-pw", username="Bob")
    alice, _ = await _login_as(admin, "alice@x.com", "alice-pw")

    own = await alice.put(
        api("/api/auth/update"), json={"email": "alice@x.com", "username": "Alice C.", "password": "alice-new"}
    )
    assert own.status_code == 200
    _, relogin = await _login_as(admin, "alice@x.com", "alice-new")  # the new password works
    assert relogin.json()["name"] == "Alice C."

    takeover = await alice.put(
        api("/api/auth/update"), json={"email": "bob@x.com", "username": "pwned", "password": "pwned-pw"}
    )
    assert takeover.status_code == 403 and takeover.json()["message"] == "Access Denied"
    _, bobs_login = await _login_as(admin, "bob@x.com", "bob-pw")  # still the old password ...
    assert bobs_login.json()["name"] == "Bob"  # ... and the old name
    bob_client = await admin.new_client()
    pwned = await bob_client.post(api("/api/auth/login"), json={"email": "bob@x.com", "password": "pwned-pw"})
    assert pwned.status_code == 401

    # for a non-admin an unknown account looks exactly like somebody else's: no probing for registered emails
    ghost = await alice.put(api("/api/auth/update"), json={"email": "ghost@x.com", "password": "x"})
    assert ghost.status_code == 403 and ghost.json()["message"] == "Access Denied"


async def test_an_administrator_can_update_any_account(admin: Ctx):
    await admin.create_user("alice@x.com", "alice-pw", username="Alice")
    done = await admin.client.put(
        api("/api/auth/update"), json={"email": "alice@x.com", "username": "Alice (reset)", "password": "set-by-admin"}
    )
    assert done.status_code == 200
    _, relogin = await _login_as(admin, "alice@x.com", "set-by-admin")
    assert relogin.json()["name"] == "Alice (reset)"
    # an administrator learns that an account does not exist (that is what the user list shows anyway)
    ghost = await admin.client.put(api("/api/auth/update"), json={"email": "ghost@x.com", "password": "x"})
    assert ghost.status_code == 404


async def test_a_reset_token_only_works_for_the_account_being_reset(ctx: Ctx):
    """The frontend sets the new password with the token from verify-reset-code (see test_password_reset_flow)."""
    await ctx.create_user("alice@x.com", "alice-pw")
    await ctx.create_user("bob@x.com", "bob-pw")
    alices_token = JwtService(JWT_SECRET).generate_access_token("alice@x.com")  # what verify-reset-code hands out
    anon = await ctx.new_client()

    other = await anon.put(
        api("/api/auth/update"), json={"email": "bob@x.com", "password": "pwned"}, headers=bearer(alices_token)
    )
    assert other.status_code == 403
    await _login_as(ctx, "bob@x.com", "bob-pw")  # Bob's password is unchanged

    own = await anon.put(
        api("/api/auth/update"), json={"email": "alice@x.com", "password": "alice-new"}, headers=bearer(alices_token)
    )
    assert own.status_code == 200
    await _login_as(ctx, "alice@x.com", "alice-new")


# ---------------------------------------------------------------------------------------- admin endpoints
async def test_user_list_paging_sorting_and_filters(admin: Ctx):
    for name in ["alice", "bob", "carol", "dave", "erin", "frank"]:
        await admin.create_user(f"{name}@x.com", username=name.title())

    everything = await admin.client.get(api("/api/auth/users"), params={"page": 1, "size": 100})
    assert everything.status_code == 200
    assert len(everything.json()) == 7  # six guests + root
    assert set(everything.json()[0]) == {"id", "email", "username", "role", "cpuCredit"}

    page2 = await admin.client.get(
        api("/api/auth/users"), params={"page": 2, "size": 3, "sortBy": "email", "sortDirection": "ASC"}
    )
    assert [u["email"] for u in page2.json()] == ["dave@x.com", "erin@x.com", "frank@x.com"]

    descending = await admin.client.get(
        api("/api/auth/users"), params={"page": 1, "size": 2, "sortBy": "email", "sortDirection": "DESC"}
    )
    assert [u["email"] for u in descending.json()] == ["root@example.com", "frank@x.com"]

    assert len((await admin.client.get(api("/api/auth/users"), params={"role": "ADMIN"})).json()) == 1
    assert len((await admin.client.get(api("/api/auth/users"), params={"role": "guest"})).json()) == 6
    assert [u["email"] for u in (await admin.client.get(api("/api/auth/users"), params={"search": "CAR"})).json()] == ["carol@x.com"]
    assert [u["role"] for u in (await admin.client.get(api("/api/auth/users"), params={"minCpuCredit": 50})).json()] == ["ADMIN"]
    assert len((await admin.client.get(api("/api/auth/users"), params={"maxCpuCredit": 10})).json()) == 6

    bad_sort = await admin.client.get(api("/api/auth/users"), params={"sortBy": "password", "sortDirection": "ASC"})
    assert bad_sort.status_code == 400


async def test_user_list_defaults_do_not_fail_without_page(admin: Ctx):
    # Spring turned a missing "page" into index -1 and answered 403; here it simply means page 1.
    assert (await admin.client.get(api("/api/auth/users"))).status_code == 200
    assert (await admin.client.get(api("/api/auth/users"), params={"page": 0})).status_code == 200


async def test_admin_endpoints_are_forbidden_for_guests(ctx: Ctx):
    guest_id = await ctx.create_user("guest@x.com", password="pw-123456")
    guest = await ctx.new_client()
    assert (await guest.post(api("/api/auth/login"), json={"email": "guest@x.com", "password": "pw-123456"})).status_code == 200

    for method, path, body in [
        ("GET", "/api/auth/users", None),
        ("PUT", f"/api/auth/users/{guest_id}/credit", {"cpuCredit": 999}),
        ("PUT", f"/api/auth/users/{guest_id}/role", {"role": "ADMIN"}),
    ]:
        response = await guest.request(method, api(path), json=body)
        assert response.status_code == 403, (method, path)
        assert response.json()["message"] == "Access Denied"


async def test_admin_can_change_credit_and_role(admin: Ctx):
    user_id = await admin.create_user("guest@x.com")

    assert (await admin.client.put(api(f"/api/auth/users/{user_id}/credit"), json={"cpuCredit": 42})).json() == {
        "message": "CPU credit updated"
    }
    assert (await admin.client.put(api(f"/api/auth/users/{user_id}/role"), json={"role": "ADMIN"})).json() == {
        "message": "Role updated"
    }
    [guest] = (await admin.client.get(api("/api/auth/users"), params={"search": "guest@"})).json()
    assert guest["cpuCredit"] == 42 and guest["role"] == "ADMIN"

    # role changes apply immediately: the promoted user may now call admin endpoints
    promoted = await admin.new_client()
    await promoted.post(api("/api/auth/login"), json={"email": "guest@x.com", "password": "pw-123456"})
    assert (await promoted.get(api("/api/auth/users"))).status_code == 200


async def test_credit_and_role_validation_messages(admin: Ctx):
    user_id = await admin.create_user("guest@x.com")

    negative = await admin.client.put(api(f"/api/auth/users/{user_id}/credit"), json={"cpuCredit": -1})
    assert negative.status_code == 400 and negative.json()["message"] == "cpu credit must be at least 0"
    missing = await admin.client.put(api(f"/api/auth/users/{user_id}/credit"), json={})
    assert missing.status_code == 400 and missing.json()["message"] == "cpu credit can't be null"

    no_role = await admin.client.put(api(f"/api/auth/users/{user_id}/role"), json={"role": None})
    assert no_role.status_code == 400 and no_role.json()["message"] == "role can't be null"
    bad_role = await admin.client.put(api(f"/api/auth/users/{user_id}/role"), json={"role": "SUPERUSER"})
    assert bad_role.status_code == 400

    assert (await admin.client.put(api("/api/auth/users/ghost/credit"), json={"cpuCredit": 1})).status_code == 404
    assert (await admin.client.put(api("/api/auth/users/ghost/role"), json={"role": "GUEST"})).status_code == 404


# ---------------------------------------------------------------------------------------- profile
async def test_profile_is_merged_and_exposed_in_both_shapes(admin: Ctx):
    root_id = "00000000-0000-0000-0000-000000000000"
    assert (await admin.client.get(api(f"/api/auth/{root_id}/profile"))).json() == {}

    first = await admin.client.put(api(f"/api/auth/{root_id}/update-profile"), json={"autoSaveTime": 50})
    assert first.status_code == 200 and first.content == b""
    await admin.client.put(api(f"/api/auth/{root_id}/update-profile"), json={"theme": "dark", "autoSaveTime": 7})

    assert (await admin.client.get(api(f"/api/auth/{root_id}/profile"))).json() == {"autoSaveTime": 7, "theme": "dark"}
    # login returns the same profile as a JSON string
    assert json.loads((await admin.login()).json()["profile"]) == {"autoSaveTime": 7, "theme": "dark"}

    assert (await admin.client.get(api("/api/auth/ghost/profile"))).status_code == 404
    assert (await admin.client.put(api("/api/auth/ghost/update-profile"), json={"a": 1})).status_code == 404
