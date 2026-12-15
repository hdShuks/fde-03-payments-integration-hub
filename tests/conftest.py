import os

os.environ["DATABASE_URL"] = "sqlite://"
os.environ.setdefault("APPROVAL_THRESHOLD_USD", "100000")

import pytest
from fastapi.testclient import TestClient

from hub import services
from hub.connectors.rail import MockStablecoinLedger, MockSwiftGateway
from hub.db import Base, SessionLocal, engine
from hub.main import app
from hub.seed import seed

PASSWORDS = {"priya": "pw-priya-test", "marcus": "pw-marcus-test", "elena": "pw-elena-test", "erp-service": "pw-svc-test"}


@pytest.fixture
def client():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    db = SessionLocal()
    seed(db, PASSWORDS)
    db.close()
    services.connectors.swift = MockSwiftGateway(seed=1)
    services.connectors.chain = MockStablecoinLedger()
    with TestClient(app) as c:
        yield c


def auth(client, user):
    r = client.post("/auth/token", data={"username": user, "password": PASSWORDS[user]})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def as_user(client):
    return lambda user: auth(client, user)
