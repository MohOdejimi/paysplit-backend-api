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


def test_parse_charge_completed():
    event = parse_webhook({"event": "charge.completed", "data": {
        "id": 285959875, "tx_ref": "psva_abc", "flw_ref": "FLW-1", "amount": 600000, "currency": "NGN",
        "status": "successful", "customer": {"email": "ada@paysplit.dev"}}})
    assert event.kind == "charge" and event.provider_id == "285959875"
    assert event.tx_ref == "psva_abc" and event.flw_ref == "FLW-1" and event.customer_email == "ada@paysplit.dev"
    assert event.status == FlwStatus.SUCCEEDED and event.amount_kobo == 60_000_000


def _provider(handler):
    import httpx

    from app.providers.flutterwave import FlutterwavePaymentProvider
    return FlutterwavePaymentProvider("FLWSECK_TEST-x", "https://flw.test/v3", transport=httpx.MockTransport(handler))


def _request(**overrides):
    from app.providers.ports import VirtualAccountRequest
    return VirtualAccountRequest(**{"reference": "psva_1", "email": "ada@paysplit.dev", "first_name": "Ada",
                                    "last_name": "Lovelace", "phone": "+2348031234567", "nin": "12345678901",
                                    "currency": "NGN", **overrides})


def test_adapter_provisions_static_account_with_nin():
    import httpx
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"], seen["body"] = request.url.path, json.loads(request.content)
        seen["auth"] = request.headers["Authorization"]
        return httpx.Response(200, json={"status": "success", "data": {
            "account_number": "0067100155", "bank_name": "Mock Bank", "order_ref": "URF_1"}})

    account = _provider(handler).provision_virtual_account(_request())
    assert seen["path"] == "/v3/virtual-account-numbers" and seen["auth"] == "Bearer FLWSECK_TEST-x"
    assert seen["body"]["is_permanent"] is True and seen["body"]["nin"] == "12345678901"
    assert seen["body"]["phonenumber"] == "08031234567" and "bvn" not in seen["body"]
    assert (account.account_number, account.order_ref, account.account_name) == ("0067100155", "URF_1",
                                                                                 "Ada Lovelace")


def test_adapter_error_classification():
    import httpx
    import pytest

    from app.providers.ports import PaymentError

    for status, body, retryable in [(400, {"status": "error", "message": "BVN or NIN is required"}, False),
                                    (502, {}, True), (429, {}, True)]:
        provider = _provider(lambda r, s=status, b=body: httpx.Response(s, json=b))
        with pytest.raises(PaymentError) as err:
            provider.provision_virtual_account(_request())
        assert err.value.retryable is retryable

    def boom(request):
        raise httpx.ConnectTimeout("slow")
    with pytest.raises(PaymentError) as err:
        _provider(boom).verify_transaction("123")
    assert err.value.retryable


def test_adapter_verify_transaction():
    import httpx
    import pytest

    from app.providers.ports import PaymentError

    def handler(request):
        assert request.url.path == "/v3/transactions/285959875/verify"
        return httpx.Response(200, json={"status": "success", "data": {
            "id": 285959875, "tx_ref": "psva_1", "flw_ref": "FLW-1", "amount": 1500.5, "currency": "NGN",
            "status": "successful", "customer": {"email": "a@b.co"}, "meta": {"originatorname": "ACME LTD"}}})

    charge = _provider(handler).verify_transaction("285959875")
    assert (charge.amount, charge.status, charge.payer_name) == (150050, "succeeded", "ACME LTD")
    with pytest.raises(PaymentError):
        _provider(handler).verify_transaction("../../transfers")


def test_test_mode_swaps_short_sandbox_nin():
    import httpx

    from app.providers.flutterwave import SANDBOX_NIN, FlutterwavePaymentProvider
    sent = []

    def handler(request):
        sent.append(json.loads(request.content)["nin"])
        return httpx.Response(200, json={"status": "success", "data": {"account_number": "1"}})

    _provider(handler).provision_virtual_account(_request(nin="1234567890"))
    live = FlutterwavePaymentProvider("FLWSECK-live", "https://flw.test/v3", transport=httpx.MockTransport(handler))
    live.provision_virtual_account(_request(nin="1234567890"))
    assert sent == [SANDBOX_NIN, "1234567890"]


def test_adapter_banks_and_resolve():
    import httpx
    import pytest

    from app.providers.ports import PaymentError

    def handler(request):
        if request.url.path == "/v3/banks/NG":
            return httpx.Response(200, json={"status": "success", "data": [
                {"id": 1, "code": "058", "name": "GTBank "}, {"id": 2, "code": "044", "name": "Access Bank"},
                {"id": 3, "code": "044", "name": "Access Bank"}, {"id": 4, "code": None, "name": "Broken"}]})
        body = json.loads(request.content)
        if body["account_number"] == "0690000032":
            return httpx.Response(200, json={"status": "success", "data": {
                "account_number": "0690000032", "account_name": "Pastor Bright"}})
        return httpx.Response(400, json={"status": "error", "message": "Sorry, account could not be validated"})

    provider = _provider(handler)
    assert [(b.code, b.name) for b in provider.list_banks()] == [("044", "Access Bank"), ("058", "GTBank")]
    resolved = provider.resolve_account("044", "0690000032")
    assert resolved.account_name == "Pastor Bright" and not resolved.simulated
    with pytest.raises(PaymentError) as err:
        provider.resolve_account("044", "1111111111")
    assert not err.value.retryable


def test_sandbox_resolve_outage_falls_back_only_in_test_mode():
    import httpx
    import pytest

    from app.providers.flutterwave import FlutterwavePaymentProvider
    from app.providers.ports import PaymentError

    def down(request):
        return httpx.Response(503, json={"status": "error", "message": "An error occurred. Please contact support"})

    resolved = _provider(down).resolve_account("044", "0690000032")
    assert resolved.simulated and resolved.account_name == "Sandbox Account 0032"
    live = FlutterwavePaymentProvider("FLWSECK-live", "https://flw.test/v3", transport=httpx.MockTransport(down))
    with pytest.raises(PaymentError):
        live.resolve_account("044", "0690000032")


def _transfer_request():
    from app.providers.ports import TransferRequest
    return TransferRequest(reference="ps_abc_PMCKDU_1", amount=5_000_000, currency="NGN", bank_code="044",
                           account_number="0690000040", account_name="Alexis Sanchez", narration="PaySplit: Pastor")


def _flw_transfer(status="NEW", **overrides):
    return {"id": 2262049, "reference": "ps_abc_PMCKDU_1", "amount": 50000, "currency": "NGN", "status": status,
            "complete_message": "", **overrides}


def test_transfer_status_mapping():
    from app.providers.flutterwave import transfer_status
    assert [transfer_status(s) for s in ("NEW", "PENDING", "SUCCESSFUL", "FAILED", "REVERSED", None)] == [
        "pending", "pending", "succeeded", "failed", "reversed", "pending"]


def test_adapter_initiates_transfer_in_major_units():
    import httpx

    def handler(request):
        assert request.method == "POST" and request.url.path == "/v3/transfers"
        body = json.loads(request.content)
        assert body["amount"] == 50000 and body["reference"] == "ps_abc_PMCKDU_1" and body["account_bank"] == "044"
        return httpx.Response(200, json={"status": "success", "data": _flw_transfer()})

    t = _provider(handler).initiate_transfer(_transfer_request())
    assert (t.transfer_id, t.status, t.raw_status, t.amount) == ("2262049", "pending", "NEW", 5_000_000)


def test_duplicate_reference_returns_the_existing_transfer():
    import httpx

    def handler(request):
        if request.method == "POST":
            return httpx.Response(400, json={"status": "error", "message": "Payout with this ref already exists"})
        assert request.url.params["reference"] == "ps_abc_PMCKDU_1"
        return httpx.Response(200, json={"status": "success", "data": [_flw_transfer("SUCCESSFUL")]})

    t = _provider(handler).initiate_transfer(_transfer_request())
    assert (t.transfer_id, t.status) == ("2262049", "succeeded")


def test_get_and_find_transfer():
    import httpx
    import pytest

    from app.providers.ports import PaymentError

    def handler(request):
        if request.url.path == "/v3/transfers/2262049":
            return httpx.Response(200, json={"status": "success", "data": _flw_transfer("FAILED")})
        if request.url.path == "/v3/transfers":
            return httpx.Response(200, json={"status": "success", "data": []})
        return httpx.Response(404, json={"status": "error", "message": "Transfer not found"})

    provider = _provider(handler)
    assert provider.get_transfer("2262049").status == "failed"
    assert provider.find_transfer("ps_missing") is None
    with pytest.raises(PaymentError) as exc:
        provider.get_transfer("1")
    assert exc.value.status_code == 404 and not exc.value.retryable
