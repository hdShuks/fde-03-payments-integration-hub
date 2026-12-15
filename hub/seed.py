"""Seed fictional demo data. Passwords come from env vars or are generated and printed once."""
from __future__ import annotations

import os
import secrets

from .db import Base, SessionLocal, engine
from .models import Account, User
from .security import hash_password

ACCOUNTS = [
    ("ACC-1001", "Harbor Lane Foods Inc.", "USD", 2_500_000),
    ("ACC-1002", "Northgate Components LLC", "USD", 900_000),
    ("ACC-2001", "Atlas Textiles GmbH", "EUR", 1_200_000),
]
USERS = [("priya", "ops_analyst"), ("marcus", "ops_approver"), ("elena", "auditor"), ("erp-service", "service")]


def seed(session=None, passwords: dict[str, str] | None = None) -> dict[str, str]:
    Base.metadata.create_all(engine if session is None else session.get_bind())
    db = session or SessionLocal()
    passwords = passwords or {}
    created = {}
    for acc_id, name, ccy, bal in ACCOUNTS:
        if not db.get(Account, acc_id):
            db.add(Account(id=acc_id, client_name=name, currency=ccy, balance=bal))
    for username, role in USERS:
        if not db.get(User, username):
            pw = passwords.get(username) or os.getenv(f"SEED_PASSWORD_{username.upper().replace('-', '_')}") or secrets.token_urlsafe(12)
            db.add(User(username=username, password_hash=hash_password(pw), role=role))
            created[username] = pw
    db.commit()
    return created


if __name__ == "__main__":
    for user, pw in seed().items():
        print(f"{user}: {pw}")
