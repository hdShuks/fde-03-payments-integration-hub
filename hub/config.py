from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field


def _secret(name: str) -> str:
    # Never ship a default secret. In dev, generate one per process if unset.
    return os.getenv(name) or secrets.token_urlsafe(32)


@dataclass
class Settings:
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", "sqlite:///./hub.db"))
    jwt_secret: str = field(default_factory=lambda: _secret("JWT_SECRET"))
    jwt_ttl_minutes: int = int(os.getenv("JWT_TTL_MINUTES", "30"))
    webhook_secret: str = field(default_factory=lambda: _secret("RAIL_WEBHOOK_SECRET"))
    approval_threshold_usd: float = float(os.getenv("APPROVAL_THRESHOLD_USD", "100000"))
    fx_tolerance_pct: float = float(os.getenv("RECON_FX_TOLERANCE_PCT", "0.5"))


settings = Settings()
