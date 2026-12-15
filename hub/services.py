from __future__ import annotations

import hashlib
import json
import uuid
from collections import Counter
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .connectors.base import ConnectorError
from .connectors.rail import MockStablecoinLedger, MockSwiftGateway
from .models import (Account, AuditLog, IdempotencyRecord, LedgerEntry, Payment,
                     PaymentStatus, Rail, ReconBreak)
from .security import Principal, mask


class Connectors:
    """Holds the external-system adapters. Swapped for fakes in tests."""

    def __init__(self, swift: MockSwiftGateway | None = None, chain: MockStablecoinLedger | None = None):
        self.swift = swift or MockSwiftGateway()
        self.chain = chain or MockStablecoinLedger()


connectors = Connectors()


def audit(db: Session, actor: str, action: str, entity: str, **detail) -> None:
    db.add(AuditLog(actor=actor, action=action, entity=entity, detail=detail))


# ---------- idempotency ----------

def request_hash(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def idempotent_lookup(db: Session, principal: str, key: str, body: dict) -> IdempotencyRecord | None:
    rec = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.principal == principal, IdempotencyRecord.key == key))
    if rec and rec.request_hash != request_hash(body):
        raise HTTPException(409, "Idempotency-Key reused with a different request body")
    return rec


def idempotent_store(db: Session, principal: str, key: str, body: dict, response: dict, status_code: int) -> None:
    db.add(IdempotencyRecord(principal=principal, key=key, request_hash=request_hash(body), response=response, status_code=status_code))


# ---------- payments ----------

def payment_out(p: Payment) -> dict:
    return {"id": p.id, "account_id": p.account_id, "rail": p.rail.value, "amount": float(p.amount), "currency": p.currency,
            "beneficiary": p.beneficiary, "beneficiary_ref": mask(p.beneficiary_ref), "end_to_end_id": p.end_to_end_id,
            "status": p.status.value, "external_ref": p.external_ref, "created_by": p.created_by, "approved_by": p.approved_by}


def create_payment(db: Session, who: Principal, data: dict) -> Payment:
    account = db.get(Account, data["account_id"])
    if account is None:
        raise HTTPException(404, "account not found")
    if account.currency != data["currency"]:
        raise HTTPException(422, f"account currency is {account.currency}")
    if data["rail"] == Rail.stablecoin and data["currency"] != "USD":
        raise HTTPException(422, "stablecoin rail settles USD only")
    amount = Decimal(str(data["amount"]))
    if account.balance < amount:
        raise HTTPException(422, "insufficient funds")
    needs_approval = float(amount) >= settings.approval_threshold_usd
    p = Payment(account_id=account.id, rail=Rail(data["rail"]), amount=amount, currency=data["currency"],
                beneficiary=data["beneficiary"], beneficiary_ref=data["beneficiary_ref"], created_by=who.username,
                status=PaymentStatus.pending_approval if needs_approval else PaymentStatus.submitted)
    db.add(p)
    db.flush()
    audit(db, who.username, "payment.created", p.id, amount=float(amount), rail=p.rail.value, needs_approval=needs_approval)
    if not needs_approval:
        _execute(db, p, who.username)
    return p


def approve_payment(db: Session, who: Principal, payment_id: str, approve: bool, reason: str) -> Payment:
    p = db.get(Payment, payment_id)
    if p is None:
        raise HTTPException(404, "payment not found")
    if p.status != PaymentStatus.pending_approval:
        raise HTTPException(409, f"payment is {p.status.value}")
    if p.created_by == who.username:
        raise HTTPException(403, "maker-checker: the creator cannot approve their own payment")
    p.approved_by = who.username
    audit(db, who.username, "payment.approved" if approve else "payment.rejected", p.id, reason=reason)
    if approve:
        p.status = PaymentStatus.submitted
        _execute(db, p, who.username)
    else:
        p.status = PaymentStatus.rejected
    return p


def _execute(db: Session, p: Payment, actor: str) -> None:
    account = db.get(Account, p.account_id)
    try:
        if p.rail == Rail.swift:
            p.external_ref = connectors.swift.submit(p.end_to_end_id, float(p.amount), p.currency, p.beneficiary_ref)
        else:
            p.external_ref = connectors.chain.transfer(p.end_to_end_id, float(p.amount), p.beneficiary_ref)
            p.status = PaymentStatus.settled  # on-chain finality is immediate in the pilot
    except ConnectorError as exc:
        p.status = PaymentStatus.failed
        audit(db, actor, "payment.failed", p.id, error=str(exc))
        return
    account.balance = account.balance - p.amount
    db.add(LedgerEntry(payment_id=p.id, account_id=account.id, direction="debit", amount=p.amount, currency=p.currency))
    audit(db, actor, "payment.submitted", p.id, rail=p.rail.value, external_ref=p.external_ref)


def apply_rail_event(db: Session, end_to_end_id: str, status: str, fees: float = 0.0) -> Payment:
    p = db.scalar(select(Payment).where(Payment.end_to_end_id == end_to_end_id))
    if p is None:
        raise HTTPException(404, "unknown end_to_end_id")
    line = connectors.swift.book.get(end_to_end_id)
    if line:
        line.status, line.fees_deducted = status, fees
    if status == "settled":
        p.status = PaymentStatus.settled
    elif status == "rejected" and p.status != PaymentStatus.failed:
        p.status = PaymentStatus.failed
        account = db.get(Account, p.account_id)
        account.balance = account.balance + p.amount  # return funds
        db.add(LedgerEntry(payment_id=p.id, account_id=account.id, direction="credit", amount=p.amount, currency=p.currency))
    audit(db, "rail-webhook", f"rail.{status}", p.id, fees=fees)
    return p


# ---------- reconciliation ----------

def run_reconciliation(db: Session, actor: str) -> tuple[str, list[ReconBreak]]:
    """Three-way match: core ledger (payments table) vs SWIFT statement vs on-chain history."""
    run_id = f"run_{uuid.uuid4().hex[:8]}"
    tol = settings.fx_tolerance_pct / 100
    breaks: list[ReconBreak] = []
    core = {p.end_to_end_id: p for p in db.scalars(select(Payment).where(Payment.status.in_([PaymentStatus.submitted, PaymentStatus.settled])))}

    swift_lines = {l.reference: l for l in connectors.swift.statement()}
    memo_counts = Counter(t.memo for t in connectors.chain.history() if t.reverses is None)
    chain = {}
    for t in connectors.chain.history():
        chain.setdefault(t.memo, t)

    def brk(kind, p=None, ref=None, **detail):
        breaks.append(ReconBreak(run_id=run_id, payment_id=p.id if p else None, external_ref=ref, break_type=kind, detail=detail))

    for e2e, p in core.items():
        if p.rail == Rail.swift:
            line = swift_lines.get(e2e)
            if line is None:
                brk("missing_on_rail", p, e2e)
            else:
                diff = abs(float(p.amount) - (line.amount - line.fees_deducted))
                if diff > float(p.amount) * tol:
                    brk("amount_mismatch", p, e2e, core=float(p.amount), rail=line.amount, fees=line.fees_deducted)
                if line.status == "rejected":
                    brk("status_mismatch", p, e2e, core=p.status.value, rail=line.status)
        else:
            if e2e not in chain:
                brk("missing_on_chain", p, e2e)
            elif memo_counts[e2e] > 1:
                brk("duplicate_onchain", p, e2e, transfers=memo_counts[e2e])
            elif abs(float(p.amount) - chain[e2e].amount) > 0.005:
                brk("amount_mismatch", p, e2e, core=float(p.amount), chain=chain[e2e].amount)

    for ref in set(swift_lines) - set(core):
        brk("missing_in_core", ref=ref, source="swift")
    for memo in set(chain) - set(core):
        brk("missing_in_core", ref=memo, source="chain")

    db.add_all(breaks)
    audit(db, actor, "recon.run", run_id, breaks=len(breaks))
    return run_id, breaks
