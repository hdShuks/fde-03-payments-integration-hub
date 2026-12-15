# Payments Integration Hub

> FDE portfolio project 3 of 7. Enterprise integration: a backend that connects APIs, databases and authentication systems, the way an FDE wires a product into a bank's existing estate.

**Client (fictional):** Larkspur Bank, Payment Operations and the Digital Assets team.

**The problem:** payments start in client ERPs, post to the core ledger, go out over correspondent banking (SWIFT) or the new USD stablecoin rail, and come back as statements, webhooks and on-chain events. Each hop is a separate system with its own IDs, so ops cannot see one payment end to end and reconciliation is manual (see Project 1).

**What this hub does:** one API that authenticates callers, enforces roles and maker-checker, moves money idempotently across two rails, ingests signed rail webhooks, keeps an audit trail and runs a three-way reconciliation that produces the break types defined in discovery.

All clients, accounts and data are fictional. The SWIFT gateway and stablecoin ledger are in-process mocks with fault injection.

## Architecture

```mermaid
flowchart LR
    ERP[Client ERP / service account] -->|JWT + Idempotency-Key| API
    Analyst[Ops analyst / approver / auditor] -->|JWT, role-based| API
    subgraph Hub[FastAPI integration hub]
      API[REST API] --> SVC[Payment + recon services]
      SVC --> DB[(Core ledger DB: SQLite or Postgres)]
      SVC --> AUD[(Audit log)]
      SVC --> GW[SWIFT gateway adapter: retry + circuit breaker]
      SVC --> CH[Stablecoin ledger adapter: retry + circuit breaker]
    end
    GW --> SWIFT[(Correspondent bank)]
    CH --> CHAIN[(Permissioned ledger)]
    SWIFT -->|HMAC-signed webhook| API
```

## What it demonstrates

| Concern | How |
|---|---|
| Authentication | OAuth2 password flow issuing short-lived JWTs; PBKDF2 password hashing |
| Authorization | Roles `ops_analyst`, `ops_approver`, `auditor`, `service` mapped to permissions |
| Controls | Maker-checker above a configurable threshold; creator cannot approve |
| Reliability | Idempotency keys, idempotent gateway, retries with backoff, circuit breakers, no debit on failed submit |
| Security | HMAC-signed webhooks, masked beneficiary references, no secrets in code |
| Data | SQLAlchemy 2.0 models for accounts, payments, ledger entries, idempotency, audit, breaks |
| Reconciliation | Core ledger vs SWIFT statement vs on-chain history with fee tolerance |
| Observability | Request IDs on every response, timing logs, circuit state in `/health` |

Design reasoning is in [docs/integration-decisions.md](docs/integration-decisions.md).

## Run it

```bash
pip install -r requirements.txt
python -m hub.seed            # creates fictional accounts and users, prints generated passwords
uvicorn hub.main:app --reload # http://localhost:8000/docs
```

Or with Postgres:

```bash
cp .env.example .env   # fill in JWT_SECRET, RAIL_WEBHOOK_SECRET and add POSTGRES_PASSWORD
docker compose up --build
```

## Try the flow

```bash
TOKEN=$(curl -s -X POST localhost:8000/auth/token -d "username=priya&password=<printed>" | jq -r .access_token)
curl -s -X POST localhost:8000/payments -H "Authorization: Bearer $TOKEN" -H "Idempotency-Key: $(uuidgen)" \
  -H "Content-Type: application/json" \
  -d '{"account_id":"ACC-1001","rail":"swift","amount":25000,"currency":"USD","beneficiary":"Sunrise Agro Exports Pvt Ltd","beneficiary_ref":"INDBANK0001234567"}'
curl -s -X POST localhost:8000/recon/runs -H "Authorization: Bearer $TOKEN"
```

| Endpoint | Permission |
|---|---|
| `POST /auth/token` | public |
| `POST /payments` | `payments:create` |
| `GET /payments/{id}` | `payments:read` |
| `POST /payments/{id}/decision` | `payments:approve` |
| `POST /webhooks/rail` | HMAC signature |
| `POST /recon/runs`, `GET /recon/breaks` | `recon:run`, `recon:read` |
| `GET /audit` | `audit:read` |

## Tests

```bash
pytest -q   # 14 tests: auth, roles, idempotency, maker-checker, outages, webhooks, reconciliation
```

## Part of a 7-project FDE portfolio
Project 1 defined the break taxonomy; this hub produces those breaks from live data. Project 5's agent works the breaks; Project 7 deploys a full-stack app with CI/CD.
