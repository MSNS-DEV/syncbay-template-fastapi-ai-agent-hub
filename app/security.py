"""Password hashing (argon2id), session JWTs and CSRF tokens."""

from __future__ import annotations

import hmac
import secrets
import time
import uuid
from dataclasses import dataclass

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

ALGORITHM = "HS256"
ISSUER = "syncbay-template-fastapi-ai-agent-hub"

_hasher = PasswordHasher()  # argon2id, RFC 9106 low-memory profile defaults
# Verified against when the e-mail is unknown, so a failed login costs the same either way.
_DUMMY_HASH = _hasher.hash(secrets.token_hex(16))


class TokenError(Exception):
    """The token is malformed, expired or has a bad signature."""


@dataclass(frozen=True, slots=True)
class SessionClaims:
    sub: uuid.UUID
    ver: int  # users.token_version at issue time; logout bumps it, revoking the token
    exp: int


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


def create_session_token(
    *, secret: str, user_id: uuid.UUID, version: int, ttl_seconds: int, now: int | None = None
) -> str:
    issued = int(time.time()) if now is None else now
    payload = {
        "sub": str(user_id),
        "ver": version,
        "iat": issued,
        "exp": issued + ttl_seconds,
        "iss": ISSUER,
    }
    return jwt.encode(payload, secret, algorithm=ALGORITHM)


def decode_session_token(token: str, *, secret: str) -> SessionClaims:
    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=[ALGORITHM],
            issuer=ISSUER,
            options={"require": ["sub", "ver", "exp", "iat", "iss"]},
        )
        return SessionClaims(
            sub=uuid.UUID(str(payload["sub"])), ver=int(payload["ver"]), exp=int(payload["exp"])
        )
    except (jwt.PyJWTError, ValueError, TypeError) as exc:
        raise TokenError(str(exc)) from exc


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_matches(cookie: str | None, header: str | None) -> bool:
    return bool(cookie) and bool(header) and hmac.compare_digest(str(cookie), str(header))
