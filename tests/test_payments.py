import uuid

from hub import services

PAY = {"account_id": "ACC-1001", "rail": "swift", "amount": 25000, "currency": "USD",
       "beneficiary": "Sunrise Agro Exports Pvt Ltd", "beneficiary_ref": "INDBANK0001234567"}


def idem():
    return {"Idempotency-Key": uuid.uuid4().hex}


def test_requires_auth(client):
    assert client.post("/payments", json=PAY, headers=idem()).status_code == 401


def test_bad_password(client):
    assert client.post("/auth/token", data={"username": "priya", "password": "nope"}).status_code == 401


def test_auditor_cannot_create(client, as_user):
    r = client.post("/payments", json=PAY, headers={**as_user("elena"), **idem()})
    assert r.status_code == 403


def test_create_small_payment_submits_and_masks_ref(client, as_user):
    r = client.post("/payments", json=PAY, headers={**as_user("priya"), **idem()})
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "submitted" and body["external_ref"].startswith("UETR-")
    assert body["beneficiary_ref"] != PAY["beneficiary_ref"]


def test_idempotent_replay_and_conflict(client, as_user):
    h = {**as_user("priya"), "Idempotency-Key": "key-12345678"}
    a = client.post("/payments", json=PAY, headers=h)
    b = client.post("/payments", json=PAY, headers=h)
    assert a.json()["id"] == b.json()["id"]
    assert b.headers.get("Idempotent-Replay") == "true"
    assert len(services.connectors.swift.book) == 1
    c = client.post("/payments", json={**PAY, "amount": 1}, headers=h)
    assert c.status_code == 409


def test_large_payment_needs_maker_checker(client, as_user):
    r = client.post("/payments", json={**PAY, "amount": 150000}, headers={**as_user("priya"), **idem()})
    assert r.status_code == 202 and r.json()["status"] == "pending_approval"
    pid = r.json()["id"]
    # analyst lacks permission; approver approves
    assert client.post(f"/payments/{pid}/decision", json={"approve": True, "reason": "ok"}, headers=as_user("priya")).status_code == 403
    d = client.post(f"/payments/{pid}/decision", json={"approve": True, "reason": "verified invoice"}, headers=as_user("marcus"))
    assert d.status_code == 200 and d.json()["status"] == "submitted" and d.json()["approved_by"] == "marcus"
    trail = client.get(f"/audit?entity={pid}", headers=as_user("elena")).json()
    assert [a["action"] for a in trail] == ["payment.created", "payment.approved", "payment.submitted"]


def test_validation_errors(client, as_user):
    h = as_user("priya")
    assert client.post("/payments", json={**PAY, "currency": "EUR"}, headers={**h, **idem()}).status_code == 422
    assert client.post("/payments", json={**PAY, "amount": 9_000_000}, headers={**h, **idem()}).status_code == 422
    assert client.post("/payments", json={**PAY, "account_id": "ACC-2001", "currency": "EUR", "rail": "stablecoin"},
                       headers={**h, **idem()}).status_code == 422


def test_stablecoin_payment_settles(client, as_user):
    r = client.post("/payments", json={**PAY, "rail": "stablecoin", "beneficiary_ref": "0xabc123def456"}, headers={**as_user("erp-service"), **idem()})
    assert r.json()["status"] == "settled" and r.json()["external_ref"].startswith("0x")


def test_gateway_outage_marks_failed_and_keeps_balance(client, as_user):
    services.connectors.swift.failure_rate = 1.0
    r = client.post("/payments", json=PAY, headers={**as_user("priya"), **idem()})
    assert r.json()["status"] == "failed"
    from hub.db import SessionLocal
    from hub.models import Account

    db = SessionLocal()
    assert float(db.get(Account, "ACC-1001").balance) == 2_500_000
    db.close()
