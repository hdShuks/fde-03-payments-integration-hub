"""Mock correspondent-banking (SWIFT-style) payment gateway.

In production this adapter would call the bank's payment gateway or an ISO 20022
messaging API. Here it keeps an in-memory book so the demo runs offline, and it can
inject failures (RAIL_FAILURE_RATE) to exercise retries and the circuit breaker.
"""
from __future__ import annotations

import os
import random
import uuid
from dataclasses import dataclass, field

from .base import CircuitBreaker, ConnectorError, with_retry


@dataclass
class RailStatementLine:
    reference: str        # end-to-end id echoed back by the correspondent
    amount: float
    currency: str
    status: str           # accepted | settled | rejected
    fees_deducted: float = 0.0


@dataclass
class MockSwiftGateway:
    failure_rate: float = field(default_factory=lambda: float(os.getenv("RAIL_FAILURE_RATE", "0")))
    seed: int | None = None
    book: dict[str, RailStatementLine] = field(default_factory=dict)

    def __post_init__(self):
        self._rng = random.Random(self.seed)
        self.breaker = CircuitBreaker("swift-gateway")

    def _send(self, end_to_end_id: str, amount: float, currency: str, beneficiary_ref: str) -> str:
        if self._rng.random() < self.failure_rate:
            raise ConnectorError("gateway timeout")
        if end_to_end_id in self.book:  # gateway is idempotent on end-to-end id
            return f"UETR-{end_to_end_id}"
        self.book[end_to_end_id] = RailStatementLine(end_to_end_id, amount, currency, "accepted")
        return f"UETR-{end_to_end_id}"

    def submit(self, end_to_end_id: str, amount: float, currency: str, beneficiary_ref: str) -> str:
        return with_retry(lambda: self.breaker.call(lambda: self._send(end_to_end_id, amount, currency, beneficiary_ref)))

    def statement(self) -> list[RailStatementLine]:
        """End-of-day statement (camt.053-like) as plain objects."""
        return list(self.book.values())


@dataclass
class OnChainTransfer:
    tx_hash: str
    memo: str              # end-to-end id written into the transfer memo
    amount: float
    token: str
    reverses: str | None = None


@dataclass
class MockStablecoinLedger:
    """Mock permissioned ledger for a USD stablecoin / tokenized deposit pilot."""

    transfers: list[OnChainTransfer] = field(default_factory=list)

    def __post_init__(self):
        self.breaker = CircuitBreaker("stablecoin-ledger")

    def transfer(self, end_to_end_id: str, amount: float, wallet: str) -> str:
        def _do():
            tx = OnChainTransfer(tx_hash="0x" + uuid.uuid4().hex, memo=end_to_end_id, amount=amount, token="USDL")
            self.transfers.append(tx)
            return tx.tx_hash

        return with_retry(lambda: self.breaker.call(_do))

    def history(self) -> list[OnChainTransfer]:
        return list(self.transfers)
