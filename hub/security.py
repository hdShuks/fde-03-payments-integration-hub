from __future__ import annotations

import hashlib
import hmac
import os
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer

from .config import settings

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/token")

ROLE_PERMISSIONS = {
    "ops_analyst": {"payments:create", "payments:read", "recon:run", "recon:read"},
    "ops_approver": {"payments:read", "payments:approve", "recon:read"},
    "auditor": {"payments:read", "recon:read", "audit:read"},
    "service": {"payments:create", "payments:read"},
}


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return f"{salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    salt_hex, digest_hex = stored.split("$")
    candidate = hash_password(password, bytes.fromhex(salt_hex)).split("$")[1]
    return hmac.compare_digest(candidate, digest_hex)


def create_token(username: str, role: str) -> str:
    payload = {"sub": username, "role": role, "iat": datetime.now(timezone.utc),
               "exp": datetime.now(timezone.utc) + timedelta(minutes=settings.jwt_ttl_minutes)}
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


class Principal:
    def __init__(self, username: str, role: str):
        self.username, self.role = username, role
        self.permissions = ROLE_PERMISSIONS.get(role, set())


def current_principal(token: str = Depends(oauth2_scheme)) -> Principal:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or expired token", headers={"WWW-Authenticate": "Bearer"})
    return Principal(payload["sub"], payload["role"])


def require(permission: str):
    def dep(p: Principal = Depends(current_principal)) -> Principal:
        if permission not in p.permissions:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"role '{p.role}' lacks '{permission}'")
        return p

    return dep


def sign_webhook(body: bytes, secret: str | None = None) -> str:
    return hmac.new((secret or settings.webhook_secret).encode(), body, hashlib.sha256).hexdigest()


def verify_webhook(body: bytes, signature: str | None) -> bool:
    return bool(signature) and hmac.compare_digest(sign_webhook(body), signature)


def mask(ref: str) -> str:
    return ref if len(ref) <= 6 else f"{ref[:4]}...{ref[-2:]}"
