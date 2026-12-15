# Integration decisions (ADR-style notes)

## ADR-1: Idempotency keys on every money-moving write
Payment systems retry. ERPs retry. Networks drop responses. Every `POST /payments` requires an `Idempotency-Key`; a replay returns the original response and a key reused with a different body returns 409. The gateway adapter is also idempotent on the end-to-end id, so a retry inside the hub cannot double-send.

## ADR-2: Maker-checker above a threshold
Payments at or above `APPROVAL_THRESHOLD_USD` stop at `pending_approval`. An `ops_approver` who is not the creator must decide, with a reason. Every step is in the audit log.

## ADR-3: Adapters with retries and circuit breakers
External systems (correspondent gateway, stablecoin ledger) sit behind adapters. Transient failures retry with exponential backoff; repeated failures open a circuit so the hub fails fast and `/health` shows the state. A failed submission never debits the account.

## ADR-4: Signed webhooks
Rail status callbacks must carry an HMAC-SHA256 signature over the raw body. Unsigned or mis-signed calls get 401. A rejection returns funds with a compensating credit entry rather than editing history.

## ADR-5: Three-way reconciliation as a first-class API
`POST /recon/runs` matches the core ledger against the SWIFT statement and the on-chain history, applying a fee/FX tolerance. Break types match the taxonomy from the discovery project: `amount_mismatch`, `missing_on_rail`, `missing_on_chain`, `missing_in_core`, `duplicate_onchain`, `status_mismatch`.

## ADR-6: No secrets in code
JWT and webhook secrets come from the environment. If unset in local dev, a random secret is generated per process, so tokens do not survive a restart, which is the safe failure. Seed passwords are generated and printed once unless provided through env vars.

## What production would add
- OAuth2/OIDC against the bank's identity provider instead of local users
- mTLS to the gateway and ledger node; secrets in a vault
- Outbox pattern for events; Alembic migrations; Postgres row-level locking on balances
- ISO 20022 pacs.008 / camt.053 parsing in the gateway adapter
