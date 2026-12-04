import os
import sys
import time
import uuid

import httpx
from dotenv import load_dotenv

load_dotenv()
KEY = os.environ["FLW_SECRET_KEY"]
if "TEST" not in KEY:
    sys.exit("Use your TEST secret key (FLWSECK_TEST-...)")

client = httpx.Client(
    base_url="https://api.flutterwave.com/v3",
    headers={"Authorization": f"Bearer {KEY}"},
    timeout=30,
)


def call(method, path, **kw):
    r = client.request(method, path, **kw)
    try:
        body = r.json()
    except ValueError:
        body = {"status": "error", "message": r.text[:300]}
    print(f"\n{method} {path} -> {r.status_code}: {body.get('message')}")
    if body.get("status") != "success":
        print(body)
    return body


# 1. Static (permanent) virtual account = salary collection account
va = call("POST", "/virtual-account-numbers", json={
    "email": "spike.user@example.com",
    "is_permanent": True,
    "bvn": "22222222222",
    "tx_ref": f"paysplit-va-{uuid.uuid4().hex[:10]}",
    "firstname": "Spike",
    "lastname": "User",
    "phonenumber": "08100000000",
    "narration": "PaySplit Spike User",
})
if va.get("status") == "success":
    d = va["data"]
    print("STATIC VA OK ->", d.get("bank_name"), d.get("account_number"))
else:
    # Fallback check: dynamic (temporary) VA
    call("POST", "/virtual-account-numbers", json={
        "email": "spike.user@example.com",
        "amount": 600000,
        "currency": "NGN",
        "tx_ref": f"paysplit-dva-{uuid.uuid4().hex[:10]}",
        "narration": "PaySplit Spike User",
    })

# 2. Transfers to a Flutterwave test account; reference suffix controls the mocked outcome
#    _PMCKDU_1       -> success after 1 minute
#    _PMCK_ST_FDU_1  -> failure after 1 minute
ids = {}
for label, suffix in [("SUCCESS", "_PMCKDU_1"), ("FAIL", "_PMCK_ST_FDU_1")]:
    ref = f"ps_{uuid.uuid4().hex[:20]}{suffix}"
    tr = call("POST", "/transfers", json={
        "account_bank": "044",
        "account_number": "0690000031",
        "amount": 1000,
        "currency": "NGN",
        "narration": f"PaySplit spike {label}",
        "reference": ref,
    })
    print(f"{label} reference:", ref)
    if tr.get("status") == "success":
        ids[label] = tr["data"]["id"]

if ids:
    print("\nWaiting 90s for mocked transfers to settle...")
    time.sleep(90)
    for label, tid in ids.items():
        res = call("GET", f"/transfers/{tid}")
        print(label, "->", res.get("data", {}).get("status"))
