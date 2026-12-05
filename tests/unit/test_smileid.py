from datetime import UTC, datetime, timedelta

from app.core.security import decrypt_pii, encrypt_pii, hash_identifier
from app.domain.kyc import KycStatus, limits_for, names_match
from app.providers.smileid import map_status, timestamp_is_fresh


def test_status_mapping():
    assert map_status("clear") == KycStatus.APPROVED
    assert map_status("attention") == KycStatus.PENDING_REVIEW
    assert map_status("block") == KycStatus.REJECTED
    assert map_status("error") == KycStatus.ACTION_REQUIRED
    assert map_status("processing") == KycStatus.PENDING_REVIEW


def test_timestamp_freshness():
    now = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    assert timestamp_is_fresh("2026-12-05T11:55:00.000Z", 600, now)
    assert not timestamp_is_fresh((now - timedelta(minutes=11)).isoformat(), 600, now)
    assert not timestamp_is_fresh((now + timedelta(minutes=11)).isoformat(), 600, now)
    assert not timestamp_is_fresh("yesterday", 600, now)
    assert not timestamp_is_fresh(None, 600, now)


def test_pii_helpers():
    token = encrypt_pii("12345678901")
    assert "12345678901" not in token and decrypt_pii(token) == "12345678901"
    assert hash_identifier("NIN", "12345678901") == hash_identifier("NIN", "12345678901")
    assert hash_identifier("NIN", "12345678901") != hash_identifier("BVN", "12345678901")


def test_limits_by_tier():
    assert limits_for("approved", 100, 200).daily_limit_kobo == 200
    assert limits_for("pending_review", 100, 200).per_transfer_limit_kobo == 0


def test_names_match():
    assert names_match("Ada", "Lovelace", "Ada King", "Lovelace")
    assert names_match("ada", "  LOVELACE ", "Ada", "Lovelace")
    assert names_match("Chiamaka", "Okafor-Eze", "Chiamaka Ngozi", "Okafor Eze")
    assert names_match("Zoe", "O'Brien", "Zoë", "OBrien")
    assert not names_match("Ada", "Lovelace", "Adaeze", "Lovelace")
    assert not names_match("Ada", "Lovelace", "Ada", "Byron")
    assert not names_match("", "Lovelace", "Ada", "Lovelace")
