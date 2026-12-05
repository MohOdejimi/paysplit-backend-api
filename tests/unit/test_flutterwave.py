import json
from pathlib import Path

from app.providers.flutterwave import FlwStatus, parse_webhook, to_kobo, verify_webhook

FIXTURES = Path(__file__).parent.parent / "fixtures" / "flutterwave"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


def test_verify_webhook():
    assert verify_webhook("secret", "secret")
    assert not verify_webhook("wrong", "secret")
    assert not verify_webhook(None, "secret")
    assert not verify_webhook("secret", "")


def test_to_kobo_avoids_float_error():
    assert to_kobo(1000) == 100_000
    assert to_kobo(10.75) == 1075
    assert to_kobo("0.29") == 29
    assert to_kobo(None) is None


def test_parse_legacy_transfer_successful():
    event = parse_webhook(load("transfer_successful.json"))
    assert event.kind == "transfer"
    assert event.provider_id == "2261380"
    assert event.reference == "ps_a4c36670fab94680b179_PMCKDU_1"
    assert event.status is FlwStatus.SUCCEEDED
    assert event.amount_kobo == 100_000
    assert event.currency == "NGN"


def test_parse_legacy_transfer_failed():
    event = parse_webhook(load("transfer_failed.json"))
    assert event.kind == "transfer"
    assert event.status is FlwStatus.FAILED
    assert event.message.startswith("DISBURSE FAILED")


def test_parse_v3_shape():
    legacy = load("transfer_successful.json")
    event = parse_webhook({"event": "transfer.completed", "data": legacy["transfer"]})
    assert event.kind == "transfer"
    assert event.status is FlwStatus.SUCCEEDED


def test_parse_charge_completed():
    payload = {
        "event": "charge.completed",
        "data": {"id": 99, "tx_ref": "salary-1", "amount": 450000, "currency": "NGN", "status": "successful"},
    }
    event = parse_webhook(payload)
    assert event.kind == "charge"
    assert event.reference == "salary-1"
    assert event.amount_kobo == 45_000_000
    assert event.status is FlwStatus.SUCCEEDED
