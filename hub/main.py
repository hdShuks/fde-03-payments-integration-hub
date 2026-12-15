from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import services
from .db import Base, SessionLocal, engine, get_db
from .models import AuditLog, Payment, ReconBreak, User
from .security import Principal, create_token, require, verify_password, verify_webhook

log = logging.getLogger("hub")


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(engine)
    yield


app = FastAPI(title="Larkspur Payments Integration Hub (demo)", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def request_context(request: Request, call_next):
    rid = request.headers.get("X-Request-ID", uuid.uuid4().hex)
    start = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Request-ID"] = rid
    log.info("rid=%s %s %s %s %.1fms", rid, request.method, request.url.path, response.status_code, (time.perf_counter() - start) * 1000)
    return response


class PaymentIn(BaseModel):
    account_id: str
    rail: Literal["swift", "stablecoin"]
    amount: float = Field(gt=0, le=50_000_000)
    currency: str = Field(min_length=3, max_length=3)
    beneficiary: str = Field(min_length=2, max_length=140)
    beneficiary_ref: str = Field(min_length=6, max_length=64, description="IBAN/BIC or wallet address")


class Decision(BaseModel):
    approve: bool
    reason: str = Field(min_length=3, max_length=500)


class RailEvent(BaseModel):
    end_to_end_id: str
    status: Literal["accepted", "settled", "rejected"]
    fees_deducted: float = 0.0


@app.get("/health")
def health():
    return {"status": "ok", "connectors": {"swift": services.connectors.swift.breaker.state,
                                          "stablecoin": services.connectors.chain.breaker.state}}


@app.post("/auth/token")
def token(form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = db.get(User, form.username)
    if not user or not verify_password(form.password, user.password_hash):
        raise HTTPException(401, "bad credentials")
    return {"access_token": create_token(user.username, user.role), "token_type": "bearer", "role": user.role}


@app.post("/payments", status_code=201)
def create_payment(body: PaymentIn, idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=8),
                   who: Principal = Depends(require("payments:create")), db: Session = Depends(get_db)):
    data = body.model_dump()
    if (prev := services.idempotent_lookup(db, who.username, idempotency_key, data)) is not None:
        return JSONResponse(prev.response, status_code=prev.status_code, headers={"Idempotent-Replay": "true"})
    p = services.create_payment(db, who, data)
    out = services.payment_out(p)
    code = 202 if p.status.value == "pending_approval" else 201
    services.idempotent_store(db, who.username, idempotency_key, data, out, code)
    db.commit()
    return JSONResponse(out, status_code=code)


@app.get("/payments/{payment_id}")
def get_payment(payment_id: str, who: Principal = Depends(require("payments:read")), db: Session = Depends(get_db)):
    p = db.get(Payment, payment_id)
    if not p:
        raise HTTPException(404, "payment not found")
    return services.payment_out(p)


@app.post("/payments/{payment_id}/decision")
def decide(payment_id: str, body: Decision, who: Principal = Depends(require("payments:approve")), db: Session = Depends(get_db)):
    p = services.approve_payment(db, who, payment_id, body.approve, body.reason)
    db.commit()
    return services.payment_out(p)


@app.post("/webhooks/rail")
async def rail_webhook(request: Request, x_rail_signature: str | None = Header(None), db: Session = Depends(get_db)):
    raw = await request.body()
    if not verify_webhook(raw, x_rail_signature):
        raise HTTPException(401, "bad signature")
    event = RailEvent.model_validate_json(raw)
    p = services.apply_rail_event(db, event.end_to_end_id, event.status, event.fees_deducted)
    db.commit()
    return {"payment_id": p.id, "status": p.status.value}


@app.post("/recon/runs")
def recon_run(who: Principal = Depends(require("recon:run")), db: Session = Depends(get_db)):
    run_id, breaks = services.run_reconciliation(db, who.username)
    db.commit()
    return {"run_id": run_id, "breaks": [{"id": b.id, "type": b.break_type, "payment_id": b.payment_id,
                                           "external_ref": b.external_ref, "detail": b.detail} for b in breaks]}


@app.get("/recon/breaks")
def recon_breaks(run_id: str | None = None, who: Principal = Depends(require("recon:read")), db: Session = Depends(get_db)):
    q = select(ReconBreak)
    if run_id:
        q = q.where(ReconBreak.run_id == run_id)
    return [{"id": b.id, "run_id": b.run_id, "type": b.break_type, "payment_id": b.payment_id, "detail": b.detail} for b in db.scalars(q)]


@app.get("/audit")
def audit_log(entity: str | None = None, who: Principal = Depends(require("audit:read")), db: Session = Depends(get_db)):
    q = select(AuditLog).order_by(AuditLog.id)
    if entity:
        q = q.where(AuditLog.entity == entity)
    return [{"at": a.at.isoformat(), "actor": a.actor, "action": a.action, "entity": a.entity, "detail": a.detail} for a in db.scalars(q)]
