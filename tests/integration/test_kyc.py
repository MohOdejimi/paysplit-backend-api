import base64
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.security import decrypt_pii
from app.db.models import AuditLog, KycVerification, WebhookEvent
from app.providers.ports import VerificationError
from app.providers.smileid import compute_signature
from tests.integration.test_auth import bearer, error_code, verified_tokens

FIXTURES = Path(__file__).parent.parent / "fixtures" / "smileid"
JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"0" * 64).decode()
NIN = "12345678901"
IDENTITY = {"id_type": "NIN", "id_number": NIN, "first_name": "Ada King", "last_name": "Lovelace",
            "date_of_birth": "1992-08-22", "consent": True}


@pytest.fixture
def headers(client, outbox):
    return bearer(verified_tokens(client, outbox)["access_token"])


def set_profile(client, headers, **extra):
    r = client.put("/me/profile", json={"country": "NG", "phone": "0803 123 4567", **extra}, headers=headers)
    assert r.status_code == 200, r.text
    return r


def submit_identity(client, headers, **overrides):
    return client.post("/kyc/identity", json={**IDENTITY, **overrides}, headers=headers)


def submit_liveness(client, headers):
    return client.post("/kyc/liveness", json={"selfie_image": JPEG, "liveness_images": [JPEG, JPEG]},
                       headers=headers)


def start_job(client, headers):
    set_profile(client, headers)
    assert submit_identity(client, headers).status_code == 200
    r = submit_liveness(client, headers)
    assert r.status_code == 202, r.text
    return r


def smile_webhook(client, fixture: str, job_id: str, ts: datetime | None = None, signature: str | None = None):
    body = json.loads((FIXTURES / fixture).read_text())["body"]
    body["partner_params"]["job_id"] = job_id
    stamp = (ts or datetime.now(UTC)).isoformat()
    sig = signature or compute_signature(stamp, "1234", "test-smile-key")
    return client.post("/webhooks/smileid", content=json.dumps(body),
                       headers={"Response-Timestamp": stamp, "Response-Signature": sig})


# ---- profile & onboarding --------------------------------------------------

def test_profile_normalizes_phone_and_sets_salary_day(client, headers):
    me = set_profile(client, headers, expected_salary_day=25).json()
    assert me["phone"] == "+2348031234567" and me["expected_salary_day"] == 25
    # Omitting expected_salary_day keeps the stored value.
    assert set_profile(client, headers).json()["expected_salary_day"] == 25


@pytest.mark.parametrize("body", [
    {"country": "GH", "phone": "08031234567"},
    {"country": "NG", "phone": "12345"},
    {"country": "NG", "phone": "+2346031234567"},
    {"country": "NG", "phone": "08031234567", "expected_salary_day": 0},
    {"country": "NG", "phone": "08031234567", "expected_salary_day": 32},
])
def test_profile_validation(client, headers, body):
    r = client.put("/me/profile", json=body, headers=headers)
    assert r.status_code == 422 and error_code(r) == "VALIDATION_ERROR"


def test_onboarding_checklist(client, headers):
    checklist = client.get("/me/onboarding", headers=headers).json()
    assert checklist["next_step"] == "complete_profile" and checklist["kyc_status"] == "not_started"
    assert [s["key"] for s in checklist["steps"]] == [
        "verify_email", "complete_profile", "verify_identity", "set_salary_day",
        "create_salary_account", "create_wallet", "create_split_rule",
    ]
    set_profile(client, headers, expected_salary_day=28)
    steps = {s["key"]: s["complete"] for s in client.get("/me/onboarding", headers=headers).json()["steps"]}
    assert steps["complete_profile"] and steps["set_salary_day"] and not steps["verify_identity"]


# ---- identity --------------------------------------------------------------

def test_identity_requires_profile(client, headers):
    r = submit_identity(client, headers)
    assert r.status_code == 409 and error_code(r) == "PROFILE_INCOMPLETE"


@pytest.mark.parametrize("overrides", [
    {"id_number": "123"},
    {"id_number": "1234567890a"},
    {"id_type": "BVN", "id_number": "1234567890"},
    {"consent": False},
    {"date_of_birth": "2015-01-01"},
    {"first_name": "Robert'); DROP TABLE"},
])
def test_identity_validation(client, headers, overrides):
    set_profile(client, headers)
    r = submit_identity(client, headers, **overrides)
    assert r.status_code == 422 and error_code(r) == "VALIDATION_ERROR"
    assert NIN not in r.text


@pytest.mark.parametrize(("first", "last"), [("Grace", "Lovelace"), ("Ada", "Hopper"), ("King", "Byron")])
def test_identity_name_must_match_account(client, headers, kyc_provider, first, last):
    set_profile(client, headers)
    r = submit_identity(client, headers, first_name=first, last_name=last)
    assert r.status_code == 422 and error_code(r) == "KYC_NAME_MISMATCH"
    assert client.get("/kyc/status", headers=headers).json()["status"] == "not_started"


def test_bvn_is_not_available_yet(client, headers):
    set_profile(client, headers)
    r = submit_identity(client, headers, id_type="BVN", id_number="22345678901")
    assert r.status_code == 422 and error_code(r) == "ID_TYPE_UNAVAILABLE"


def test_identity_is_stored_protected(client, headers, db, caplog):
    set_profile(client, headers)
    with caplog.at_level(logging.DEBUG):
        r = submit_identity(client, headers)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "in_progress" and body["next_action"] == "submit_liveness"
    assert body["id_number_masked"] == "*******8901" and NIN not in r.text

    row = db.scalar(select(KycVerification))
    assert row.id_last4 == "8901" and NIN not in row.id_number_hash
    assert NIN not in row.id_number_encrypted and decrypt_pii(row.id_number_encrypted) == NIN
    assert NIN not in caplog.text
    assert all(NIN not in json.dumps(a.details) for a in db.scalars(select(AuditLog)))


# ---- liveness & status -----------------------------------------------------

def test_liveness_requires_identity(client, headers):
    r = submit_liveness(client, headers)
    assert r.status_code == 409 and error_code(r) == "KYC_IDENTITY_REQUIRED"


def test_liveness_rejects_non_jpeg(client, headers):
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 32).decode()
    r = client.post("/kyc/liveness", json={"selfie_image": png, "liveness_images": [png]}, headers=headers)
    assert r.status_code == 422


def test_liveness_file_upload(client, headers, kyc_provider):
    set_profile(client, headers)
    submit_identity(client, headers)
    jpeg = base64.b64decode(JPEG.split(",", 1)[1])
    files = {"selfie_image": ("selfie.jpg", jpeg, "image/jpeg"),
             "liveness_image_1": ("1.jpg", jpeg, "image/jpeg"), "liveness_image_2": ("2.jpg", jpeg, "image/jpeg")}
    # Swagger sends empty strings for optional file fields left blank.
    r = client.post("/kyc/liveness/upload", files=files, data={"liveness_image_3": ""}, headers=headers)
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "pending_review"
    assert len(kyc_provider.submissions[0].liveness_images) == 2


def test_liveness_file_upload_rejects_non_jpeg(client, headers):
    set_profile(client, headers)
    submit_identity(client, headers)
    files = {"selfie_image": ("selfie.png", b"\x89PNG\r\n", "image/png"),
             "liveness_image_1": ("1.png", b"\x89PNG\r\n", "image/png")}
    r = client.post("/kyc/liveness/upload", files=files, headers=headers)
    assert r.status_code == 422 and r.json()["error"]["details"][0]["field"] == "selfie_image"


def test_liveness_starts_job_and_wipes_id_number(client, headers, kyc_provider, db):
    r = start_job(client, headers)
    assert r.json()["status"] == "pending_review" and r.json()["next_action"] == "wait"
    sub = kyc_provider.submissions[0]
    assert sub.id_number == NIN and sub.email == "ada@paysplit.dev" and sub.phone == "+2348031234567"
    assert sub.selfie_image.startswith(b"\xff\xd8\xff") and len(sub.liveness_images) == 2
    row = db.scalar(select(KycVerification))
    assert row.provider_job_id == "job-1" and row.id_number_encrypted is None and row.attempts == 1
    assert submit_identity(client, headers).status_code == 409


def test_provider_rejection_asks_user_to_resubmit(client, headers, kyc_provider):
    set_profile(client, headers)
    submit_identity(client, headers)
    kyc_provider.submit_error = VerificationError("bad identity", retryable=False)
    r = submit_liveness(client, headers)
    assert r.status_code == 422 and error_code(r) == "KYC_SUBMISSION_REJECTED"
    status = client.get("/kyc/status", headers=headers).json()
    assert status["status"] == "action_required" and status["next_action"] == "submit_identity"


def test_provider_outage_keeps_identity_for_retry(client, headers, kyc_provider):
    set_profile(client, headers)
    submit_identity(client, headers)
    kyc_provider.submit_error = VerificationError("timeout", retryable=True)
    r = submit_liveness(client, headers)
    assert r.status_code == 503 and error_code(r) == "KYC_PROVIDER_UNAVAILABLE"
    kyc_provider.submit_error = None
    assert submit_liveness(client, headers).status_code == 202


def test_status_polls_provider_as_webhook_fallback(client, headers, kyc_provider, outbox):
    start_job(client, headers)
    assert client.get("/kyc/status", headers=headers).json()["status"] == "pending_review"
    kyc_provider.verdicts["job-1"] = "clear"
    # Polls are throttled; the second call inside the interval does not hit the provider.
    assert client.get("/kyc/status", headers=headers).json()["status"] == "pending_review"
    assert kyc_provider.status_calls == 1


def test_status_poll_applies_verdict(client, headers, kyc_provider, outbox):
    start_job(client, headers)
    kyc_provider.verdicts["job-1"] = "clear"
    status = client.get("/kyc/status", headers=headers).json()
    assert status["status"] == "approved" and status["limits"]["tier"] == 1
    assert outbox.to("ada@paysplit.dev")[-1].subject == "Your identity is verified"


def test_status_before_start(client, headers):
    status = client.get("/kyc/status", headers=headers).json()
    assert status == {**status, "status": "not_started", "next_action": "submit_identity", "attempts_remaining": 3}
    assert status["limits"] == {"tier": 0, "per_transfer_limit_kobo": 0, "daily_limit_kobo": 0}


# ---- Smile ID webhook ------------------------------------------------------

@pytest.mark.parametrize(("fixture", "verdict", "status", "reason", "subject"), [
    ("biometric_kyc_clear_none.json", "clear", "approved", None, "Your identity is verified"),
    ("biometric_kyc_attention_medium_risk.json", "attention", "pending_review", "medium_risk",
     "Your identity check is under review"),
    ("biometric_kyc_block_identifier_not_found.json", "block", "rejected", "identifier_not_found",
     "We couldn't verify your identity"),
    ("biometric_kyc_error_service_unavailable.json", "error", "action_required", "service_unavailable",
     "Action needed on your identity check"),
])
def test_webhook_maps_verdicts(client, headers, kyc_provider, outbox, db, fixture, verdict, status, reason, subject):
    start_job(client, headers)
    kyc_provider.verdicts["job-1"] = verdict
    assert smile_webhook(client, fixture, "job-1").status_code == 200
    row = db.scalar(select(KycVerification))
    assert (row.status, row.provider_result, row.reason) == (status, verdict, reason)
    assert outbox.to("ada@paysplit.dev")[-1].subject == subject


def test_webhook_trusts_provider_status_over_payload(client, headers, kyc_provider, db):
    start_job(client, headers)
    kyc_provider.verdicts["job-1"] = "block"
    assert smile_webhook(client, "biometric_kyc_clear_none.json", "job-1").status_code == 200
    row = db.scalar(select(KycVerification))
    assert row.status == "rejected" and row.reason is None


def test_webhook_is_idempotent(client, headers, kyc_provider, outbox, db):
    start_job(client, headers)
    kyc_provider.verdicts["job-1"] = "clear"
    for _ in range(3):
        assert smile_webhook(client, "biometric_kyc_clear_none.json", "job-1").status_code == 200
    assert kyc_provider.status_calls == 1
    assert len(db.scalars(select(WebhookEvent)).all()) == 1
    assert len([m for m in outbox.to("ada@paysplit.dev") if m.subject == "Your identity is verified"]) == 1


def test_webhook_before_job_finishes_is_retried(client, headers, kyc_provider, db):
    start_job(client, headers)
    assert smile_webhook(client, "biometric_kyc_clear_none.json", "job-1").status_code == 503
    assert db.scalar(select(WebhookEvent)) is None
    kyc_provider.verdicts["job-1"] = "clear"
    assert smile_webhook(client, "biometric_kyc_clear_none.json", "job-1").status_code == 200


def test_webhook_rejects_forged_and_stale(client, headers, kyc_provider, db):
    start_job(client, headers)
    kyc_provider.verdicts["job-1"] = "clear"
    assert smile_webhook(client, "biometric_kyc_clear_none.json", "job-1", signature="forged").status_code == 401
    stale = datetime.now(UTC) - timedelta(hours=1)
    assert smile_webhook(client, "biometric_kyc_clear_none.json", "job-1", ts=stale).status_code == 401
    assert db.scalar(select(KycVerification)).status == "pending_review"


def test_webhook_for_unknown_job_is_acknowledged(client):
    assert smile_webhook(client, "biometric_kyc_clear_none.json", "job-unknown").status_code == 200
