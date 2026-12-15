import json
import uuid

from hub import services
from hub.connectors.base import CircuitBreaker, ConnectorError
from hub.connectors.rail import OnChainTransfer, RailStatementLine
from hub.security import sign_webhook

PAY = {"account_id": "ACC-1001", "rail": "swift", "amount": 10000, "currency": "USD",
       "beneficiary": "Atlas Textiles GmbH", "beneficiary_ref": "DE89370400440532013000"}


def _pay(client, h, **kw):
    return client.post("/payments", json={**PAY, **kw}, headers={**h, "Idempotency-Key": uuid.uuid4().hex}).json()


def test_webhook_signature_required(client):
    body = json.dumps({"end_to_end_id": "x", "status": "settled"}).encode()
    assert client.post("/webhooks/rail", content=body, headers={"X-Rail-Signature": "bad"}).status_code == 401


def test_webhook_settles_and_rejection_refunds(client, as_user):
    h = as_user("priya")
    p1, p2 = _pay(client, h), _pay(client, h)
    for p, status in [(p1, "settled"), (p2, "rejected")]:
        body = json.dumps({"end_to_end_id": p["end_to_end_id"], "status": status}).encode()
        r = client.post("/webhooks/rail", content=body, headers={"X-Rail-Signature": sign_webhook(body)})
        assert r.status_code == 200
    assert client.get(f"/payments/{p1['id']}", headers=h).json()["status"] == "settled"
    assert client.get(f"/payments/{p2['id']}", headers=h).json()["status"] == "failed"


def test_reconciliation_finds_each_break_type(client, as_user):
    h = as_user("priya")
    ok = _pay(client, h)
    fee = _pay(client, h)
    gone = _pay(client, h)
    coin = _pay(client, h, rail="stablecoin", beneficiary_ref="0xwallet0001")
    services.connectors.swift.book[fee["end_to_end_id"]].fees_deducted = 250.0  # 2.5% fee > 0.5% tolerance
    del services.connectors.swift.book[gone["end_to_end_id"]]
    services.connectors.swift.book["e2e_orphan"] = RailStatementLine("e2e_orphan", 500.0, "USD", "settled")
    services.connectors.chain.transfers.append(OnChainTransfer("0xdup", coin["end_to_end_id"], 10000, "USDL"))

    r = client.post("/recon/runs", headers=h).json()
    kinds = {(b["type"], b["payment_id"] or b["external_ref"]) for b in r["breaks"]}
    assert ("amount_mismatch", fee["id"]) in kinds
    assert ("missing_on_rail", gone["id"]) in kinds
    assert ("missing_in_core", "e2e_orphan") in kinds
    assert ("duplicate_onchain", coin["id"]) in kinds
    assert not any(pid == ok["id"] for _, pid in kinds)
    assert len(client.get(f"/recon/breaks?run_id={r['run_id']}", headers=as_user("marcus")).json()) == len(r["breaks"])


def test_circuit_breaker_opens():
    cb = CircuitBreaker("x", failure_threshold=2, reset_after_s=60)

    def boom():
        raise ConnectorError("down")

    for _ in range(2):
        try:
            cb.call(boom)
        except ConnectorError:
            pass
    assert cb.state == "open"


def test_health(client):
    assert client.get("/health").json()["connectors"]["swift"] == "closed"
