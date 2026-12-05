import uuid
from datetime import timedelta

import jwt
from sqlalchemy import select

from app.core.config import settings
from app.core.security import hash_password
from app.db.base import utcnow
from app.db.models import AuditLog, EmailToken, User

PW = "Str0ng!Passw0rd"
NEW_PW = "An0ther!Passw0rd"


def register(client, email="ada@paysplit.dev", pw=PW, confirm=None):
    return client.post(
        "/auth/register",
        json={"first_name": "Ada", "last_name": "Lovelace", "email": email, "password": pw,
              "confirm_password": confirm if confirm is not None else pw},
    )


def verify(client, outbox, email="ada@paysplit.dev"):
    return client.post("/auth/verify-email", json={"email": email, "code": outbox.last_code(email)})


def login(client, email="ada@paysplit.dev", pw=PW):
    return client.post("/auth/login", json={"email": email, "password": pw})


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def verified_tokens(client, outbox, email="ada@paysplit.dev"):
    assert register(client, email).status_code == 202
    assert verify(client, outbox, email).status_code == 200
    response = login(client, email)
    assert response.status_code == 200
    return response.json()


def error_code(response):
    return response.json()["error"]["code"]


# ---- happy path ------------------------------------------------------------

def test_register_verify_login_refresh_reset_flow(client, outbox):
    assert register(client).status_code == 202
    assert outbox.to("ada@paysplit.dev")[-1].subject == "Verify your PaySplit email"

    assert verify(client, outbox).status_code == 200

    tokens = login(client).json()
    assert tokens["token_type"] == "bearer" and tokens["expires_in"] == 900
    assert outbox.to("ada@paysplit.dev")[-1].subject == "New sign-in to your PaySplit account"

    me = client.get("/me", headers=bearer(tokens["access_token"]))
    assert me.status_code == 200
    assert me.json()["email_verified"] is True
    assert me.json()["onboarding"]["next_step"] == "complete_profile"

    rotated = client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert rotated.status_code == 200
    assert rotated.json()["refresh_token"] != tokens["refresh_token"]

    assert client.post("/auth/password/forgot", json={"email": "ada@paysplit.dev"}).status_code == 202
    reset = client.post(
        "/auth/password/reset",
        json={"email": "ada@paysplit.dev", "code": outbox.last_code("ada@paysplit.dev"),
              "new_password": NEW_PW, "confirm_new_password": NEW_PW},
    )
    assert reset.status_code == 200

    # Reset revokes every session.
    assert client.get("/me", headers=bearer(rotated.json()["access_token"])).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": rotated.json()["refresh_token"]}).status_code == 401
    assert error_code(login(client)) == "INVALID_CREDENTIALS"
    assert login(client, pw=NEW_PW).status_code == 200


def test_email_is_case_insensitive(client, outbox):
    verified_tokens(client, outbox)
    assert login(client, email="ADA@PaySplit.dev").status_code == 200


# ---- registration ----------------------------------------------------------

def test_register_validation(client):
    mismatch = register(client, confirm="Different!Passw0rd")
    assert mismatch.status_code == 422
    assert mismatch.json()["error"]["details"][0] == {"field": "confirm_password", "message": "Passwords do not match"}

    weak = register(client, pw="password", confirm="password")
    assert weak.status_code == 422 and weak.json()["error"]["details"][0]["field"] == "password"

    assert register(client, email="not-an-email").status_code == 422
    rules = client.get("/auth/password-policy").json()["rules"]
    assert len(rules) == 5


def test_duplicate_registration_is_not_revealed(client, outbox, db):
    first = register(client)
    second = register(client, pw="Diff3rent!Passw0rd")
    assert first.status_code == second.status_code == 202
    assert first.json() == second.json()
    assert db.scalar(select(User).where(User.email == "ada@paysplit.dev")) is not None
    assert len(db.scalars(select(User)).all()) == 1
    assert outbox.to("ada@paysplit.dev")[-1].subject == "Verify your PaySplit email"


def test_duplicate_registration_of_verified_account_notifies_owner(client, outbox):
    register(client)
    code = outbox.last_code("ada@paysplit.dev")
    assert client.post("/auth/verify-email", json={"email": "ada@paysplit.dev", "code": code}).status_code < 300
    register(client, pw="Diff3rent!Passw0rd")
    assert outbox.to("ada@paysplit.dev")[-1].subject == "Someone tried to register with your email"


def test_duplicate_registration_of_unverified_account_sends_fresh_code(client, outbox):
    register(client)
    first = outbox.last_code("ada@paysplit.dev")
    register(client, pw="Diff3rent!Passw0rd")
    second = outbox.last_code("ada@paysplit.dev")
    r = client.post("/auth/verify-email", json={"email": "ada@paysplit.dev", "code": second})
    assert r.status_code < 300, (first, second, r.text)


# ---- email verification ----------------------------------------------------

def test_wrong_code_does_not_verify_and_burns_after_max_attempts(client, outbox):
    register(client)
    good = outbox.last_code("ada@paysplit.dev")
    wrong = "000000" if good != "000000" else "111111"
    for _ in range(settings.email_code_max_attempts):
        r = client.post("/auth/verify-email", json={"email": "ada@paysplit.dev", "code": wrong})
        assert error_code(r) == "INVALID_OR_EXPIRED_CODE"
    burnt = client.post("/auth/verify-email", json={"email": "ada@paysplit.dev", "code": good})
    assert burnt.status_code == 400


def test_expired_code_does_not_verify(client, outbox, db):
    register(client)
    token = db.scalar(select(EmailToken))
    token.expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    assert verify(client, outbox).status_code == 400


def test_resend_replaces_old_code_and_is_rate_limited(client, outbox):
    register(client)
    old = outbox.last_code("ada@paysplit.dev")
    for _ in range(3):
        assert client.post("/auth/verify-email/resend", json={"email": "ada@paysplit.dev"}).status_code == 202
    new = outbox.last_code("ada@paysplit.dev")
    limited = client.post("/auth/verify-email/resend", json={"email": "ada@paysplit.dev"})
    assert limited.status_code == 429 and "Retry-After" in limited.headers
    if old != new:
        assert client.post("/auth/verify-email", json={"email": "ada@paysplit.dev", "code": old}).status_code == 400
    assert client.post("/auth/verify-email", json={"email": "ada@paysplit.dev", "code": new}).status_code == 200


def test_unverified_user_can_log_in_but_not_set_up_profile(client):
    register(client)
    tokens = login(client).json()
    headers = bearer(tokens["access_token"])
    assert client.get("/me", headers=headers).json()["onboarding"]["next_step"] == "verify_email"
    r = client.patch("/me/profile", json={"country": "NG", "phone": "+2348012345678"}, headers=headers)
    assert r.status_code == 403 and error_code(r) == "EMAIL_NOT_VERIFIED"


def test_verified_user_can_set_up_profile(client, outbox):
    tokens = verified_tokens(client, outbox)
    r = client.patch("/me/profile", json={"country": "NG", "phone": "+2348012345678"},
                     headers=bearer(tokens["access_token"]))
    assert r.status_code == 200
    assert r.json()["onboarding"] == {"email_verified": True, "profile_complete": True,
                                      "kyc_status": "not_started", "next_step": "verify_identity"}


# ---- login, lockout, tokens ------------------------------------------------

def test_lockout_after_repeated_failures(client, outbox):
    verified_tokens(client, outbox)
    for _ in range(settings.login_max_failures):
        assert error_code(login(client, pw="Wrong!Passw0rd1")) == "INVALID_CREDENTIALS"
    locked = login(client)
    assert locked.status_code == 423 and error_code(locked) == "ACCOUNT_LOCKED"


def test_unknown_email_gets_same_error(client):
    r = login(client, email="nobody@paysplit.dev")
    assert r.status_code == 401 and error_code(r) == "INVALID_CREDENTIALS"


def test_protected_route_rejects_missing_invalid_expired_and_forged_tokens(client, outbox, monkeypatch):
    tokens = verified_tokens(client, outbox)
    assert error_code(client.get("/me")) == "NOT_AUTHENTICATED"
    assert error_code(client.get("/me", headers=bearer("garbage"))) == "INVALID_TOKEN"

    # Forged: another user's id signed with the wrong key.
    claims = jwt.decode(tokens["access_token"], options={"verify_signature": False})
    claims["sub"] = str(uuid.uuid4())
    forged = jwt.encode(claims, "attacker-secret-0123456789abcdef0123", algorithm="HS256")
    assert error_code(client.get("/me", headers=bearer(forged))) == "INVALID_TOKEN"

    monkeypatch.setattr(settings, "access_token_ttl_minutes", -1)
    expired = login(client).json()["access_token"]
    assert error_code(client.get("/me", headers=bearer(expired))) == "TOKEN_EXPIRED"


def test_each_token_only_sees_its_own_user(client, outbox):
    a = verified_tokens(client, outbox, "ada@paysplit.dev")
    b = verified_tokens(client, outbox, "bola@paysplit.dev")
    assert client.get("/me", headers=bearer(a["access_token"])).json()["email"] == "ada@paysplit.dev"
    assert client.get("/me", headers=bearer(b["access_token"])).json()["email"] == "bola@paysplit.dev"


def test_refresh_token_reuse_revokes_the_family(client, outbox):
    tokens = verified_tokens(client, outbox)
    rotated = client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]}).json()

    reused = client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert reused.status_code == 401 and error_code(reused) == "REFRESH_TOKEN_REUSED"
    assert client.post("/auth/refresh", json={"refresh_token": rotated["refresh_token"]}).status_code == 401
    assert client.get("/me", headers=bearer(rotated["access_token"])).status_code == 401


def test_logout_and_logout_all(client, outbox):
    phone = verified_tokens(client, outbox)
    laptop = login(client).json()

    assert client.post("/auth/logout", headers=bearer(phone["access_token"])).status_code == 204
    assert client.get("/me", headers=bearer(phone["access_token"])).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": phone["refresh_token"]}).status_code == 401
    assert client.get("/me", headers=bearer(laptop["access_token"])).status_code == 200

    tablet = login(client).json()
    assert client.post("/auth/logout-all", headers=bearer(laptop["access_token"])).status_code == 204
    assert client.get("/me", headers=bearer(laptop["access_token"])).status_code == 401
    assert client.get("/me", headers=bearer(tablet["access_token"])).status_code == 401


def test_change_password(client, outbox):
    tokens = verified_tokens(client, outbox)
    headers = bearer(tokens["access_token"])
    body = {"current_password": "Wrong!Passw0rd1", "new_password": NEW_PW, "confirm_new_password": NEW_PW}
    assert error_code(client.post("/auth/password/change", json=body, headers=headers)) == "INVALID_CURRENT_PASSWORD"

    body["current_password"] = PW
    changed = client.post("/auth/password/change", json=body, headers=headers)
    assert changed.status_code == 200
    assert client.get("/me", headers=headers).status_code == 401
    assert client.get("/me", headers=bearer(changed.json()["access_token"])).status_code == 200
    assert login(client, pw=NEW_PW).status_code == 200


def test_reset_with_wrong_code_fails(client, outbox):
    verified_tokens(client, outbox)
    client.post("/auth/password/forgot", json={"email": "ada@paysplit.dev"})
    good = outbox.last_code("ada@paysplit.dev")
    wrong = "000000" if good != "000000" else "111111"
    r = client.post("/auth/password/reset", json={"email": "ada@paysplit.dev", "code": wrong,
                                                  "new_password": NEW_PW, "confirm_new_password": NEW_PW})
    assert error_code(r) == "INVALID_OR_EXPIRED_CODE"
    assert client.post("/auth/password/forgot", json={"email": "ghost@paysplit.dev"}).status_code == 202


# ---- admin ----------------------------------------------------------------

def make_admin(db, email="admin@paysplit.dev"):
    db.add(User(first_name="Ops", last_name="Admin", email=email, password_hash=hash_password(PW),
                role="admin", email_verified_at=utcnow()))
    db.commit()


def test_customers_cannot_reach_admin(client, outbox):
    tokens = verified_tokens(client, outbox)
    assert client.get("/admin/me", headers=bearer(tokens["access_token"])).status_code == 401
    r = client.post("/admin/auth/login", json={"email": "ada@paysplit.dev", "password": PW})
    assert r.status_code == 401 and error_code(r) == "INVALID_CREDENTIALS"


def test_admin_login_and_separate_audience(client, db):
    make_admin(db)
    admin = client.post("/admin/auth/login", json={"email": "admin@paysplit.dev", "password": PW})
    assert admin.status_code == 200
    assert client.get("/admin/me", headers=bearer(admin.json()["access_token"])).json()["role"] == "admin"
    # Admin tokens don't work on customer routes, and customer-login tokens don't work on admin routes.
    assert client.get("/me", headers=bearer(admin.json()["access_token"])).status_code == 401
    user_token = login(client, email="admin@paysplit.dev").json()["access_token"]
    assert client.get("/admin/me", headers=bearer(user_token)).status_code == 401
    rotated = client.post("/auth/refresh", json={"refresh_token": admin.json()["refresh_token"]})
    assert client.get("/admin/me", headers=bearer(rotated.json()["access_token"])).status_code == 200


# ---- audit ----------------------------------------------------------------

def test_audit_log_records_auth_events(client, outbox, db):
    tokens = verified_tokens(client, outbox)
    login(client, pw="Wrong!Passw0rd1")
    client.post("/auth/password/change", headers=bearer(tokens["access_token"]),
                json={"current_password": PW, "new_password": NEW_PW, "confirm_new_password": NEW_PW})
    client.post("/auth/password/forgot", json={"email": "ada@paysplit.dev"})
    client.post("/auth/password/reset", json={"email": "ada@paysplit.dev", "code": outbox.last_code("ada@paysplit.dev"),
                                              "new_password": PW, "confirm_new_password": PW})
    actions = set(db.scalars(select(AuditLog.action)).all())
    assert {
        "auth.register", "auth.email.verified", "auth.login.success", "auth.login.failure",
        "auth.password.changed", "auth.password.reset_requested", "auth.password.reset",
    } <= actions
