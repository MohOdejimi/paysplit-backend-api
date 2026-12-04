import io
import os
import sys
import uuid
from datetime import datetime, timezone

import usesmileid
from dotenv import load_dotenv
from PIL import Image, ImageDraw

load_dotenv()
PARTNER_ID = os.environ["SMILE_ID_PARTNER_ID"]
API_KEY = os.environ["SMILE_ID_API_KEY"]
CALLBACK_URL = os.environ.get("SMILE_ID_CALLBACK_URL") or None
SELFIE_PATH = os.environ.get("SMILE_ID_SELFIE") or None
ID_TYPE = os.environ.get("SMILE_ID_ID_TYPE", "NATIONAL_ID")  # NIN; BVN_MFA is the other NG option
# Sandbox accepts any number matching the format (NATIONAL_ID: 10 digits, BVN_MFA: 11).
ID_NUMBER = {"NATIONAL_ID": "1234567890", "BVN_MFA": "12345678901"}.get(ID_TYPE, "12345678901")
DOB = "1992-08-22"

# Sandbox outcome is chosen by last name + given names + email.
IDENTITIES = {
    "clear": ("Clearwater", "Amina Fatou", "amina.clearwater@example.com"),
    "attention": ("Fewflags", "Thandiwe Nomsa", "thandiwe.fewflags@example.com"),
    "block": ("Ghostwell", "Fatima Bello", "fatima.ghostwell@example.com"),
    "error": ("Downsworth", "Ngozi Ifeoma", "ngozi.downsworth@example.com"),
}


def placeholder_face(offset: int = 0) -> bytes:
    img = Image.new("RGB", (480, 640), (200, 180, 160))
    d = ImageDraw.Draw(img)
    x = 140 + offset * 4
    d.ellipse((x, 160, x + 200, 420), fill=(225, 190, 160), outline=(80, 60, 50), width=4)
    d.ellipse((x + 45, 250, x + 75, 270), fill=(40, 30, 30))
    d.ellipse((x + 125, 250, x + 155, 270), fill=(40, 30, 30))
    d.arc((x + 60, 320, x + 140, 370), 20, 160, fill=(120, 40, 40), width=5)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def main() -> None:
    args = [a.lower() for a in sys.argv[1:]] or ["clear"]
    outcomes = list(IDENTITIES) if args == ["all"] else args
    unknown = set(outcomes) - set(IDENTITIES)
    if unknown:
        sys.exit(f"Unknown outcome(s) {unknown}; choose from {list(IDENTITIES)} or 'all'")

    smile = usesmileid.Client(partner_id=PARTNER_ID, api_key=API_KEY, environment="sandbox")

    banks = smile.services.bank_codes(country="NG")
    print(f"CONNECTIVITY OK -> {len(banks.bank_codes)} NG bank codes")
    status = smile.services.id_status(country="NG", id_type="NIN")
    print(f"CREDENTIALS OK  -> NIN authority status: {status.last_known_status}")
    print(f"CALLBACK URL    -> {CALLBACK_URL or '(portal default)'}\n")

    consent = usesmileid.Consent.granted(
        granted_at=datetime.now(timezone.utc),
        notice_language="EN",
        notice_privacy_policy_url="https://example.com/privacy",
    )
    selfie = SELFIE_PATH or placeholder_face()
    liveness = [placeholder_face(i) for i in range(1, 7)]

    jobs = []
    for outcome in outcomes:
        last, given, email = IDENTITIES[outcome]
        try:
            accepted = smile.biometric_kyc.verify(
                consent=consent,
                country="NG",
                id_type=ID_TYPE,
                id_number=ID_NUMBER,
                user_details={"given_names": given, "last_name": last, "email": email, "dob": DOB},
                selfie_image=selfie,
                liveness_images=liveness,
                callback_url=CALLBACK_URL,
                partner_params={"reference": f"spike-{outcome}-{uuid.uuid4().hex[:8]}"},
            )
        except Exception as exc:
            print(f"{outcome.upper():9} SUBMIT FAILED -> {type(exc).__name__}: {exc}")
            continue
        print(f"{outcome.upper():9} ACCEPTED -> job_id={accepted.job_id} user_id={accepted.user_id}")
        jobs.append((outcome, accepted.job_id))

    print("\nPolling for results (the webhook is the source of truth; this is a cross-check)...")
    for outcome, job_id in jobs:
        try:
            result = smile.verifications.wait_until_complete(job_id, interval=3.0, timeout=120.0)
            print(f"{outcome.upper():9} {result.status} -> {result.message}")
        except Exception as exc:
            print(f"{outcome.upper():9} POLL FAILED -> {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
