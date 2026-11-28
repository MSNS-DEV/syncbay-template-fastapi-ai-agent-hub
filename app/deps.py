"""Shared FastAPI dependencies: app state, DB session, current user, CSRF, rate limits."""

from __future__ import annotations

import ipaddress
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated

from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.llm import LlmClient
from app.models import User
from app.ratelimit import RateLimiter, RateLimitResult
from app.security import TokenError, csrf_matches, decode_session_token
from app.settings import Settings

if TYPE_CHECKING:
    from app.ingest import IngestionWorker

SESSION_COOKIE = "session"
CSRF_COOKIE = "csrf_token"
CSRF_HEADER = "x-csrf-token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@dataclass(slots=True)
class AppState:
    settings: Settings
    engine: AsyncEngine
    sessions: async_sessionmaker[AsyncSession]
    limiter: RateLimiter
    llm: LlmClient
    worker: IngestionWorker


def get_state(request: Request) -> AppState:
    state: AppState = request.app.state.services
    return state


State = Annotated[AppState, Depends(get_state)]


async def get_session(state: State) -> AsyncIterator[AsyncSession]:
    async with state.sessions() as session:
        yield session


Session = Annotated[AsyncSession, Depends(get_session)]

_bearer = HTTPBearer(auto_error=False, description="`access_token` from /api/auth/login")


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def current_user(
    request: Request,
    state: State,
    db: Session,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    """Bearer token (API clients) or the session cookie (browser, CSRF-checked on writes)."""
    if credentials is not None and credentials.scheme.lower() == "bearer":
        token = credentials.credentials
    else:
        cookie = request.cookies.get(SESSION_COOKIE)
        if not cookie:
            raise _unauthorized()
        if request.method not in SAFE_METHODS and not csrf_matches(
            request.cookies.get(CSRF_COOKIE), request.headers.get(CSRF_HEADER)
        ):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF token missing or invalid")
        token = cookie
    try:
        claims = decode_session_token(token, secret=state.settings.jwt_secret)
    except TokenError:
        raise _unauthorized() from None
    user = await db.get(User, claims.sub)
    if user is None or user.token_version != claims.ver:
        raise _unauthorized()
    return user


CurrentUser = Annotated[User, Depends(current_user)]


def client_ip(request: Request, trusted_hops: int) -> str:
    """The client address, taking `trusted_hops` proxies that append to X-Forwarded-For."""
    peer = request.client.host if request.client else "unknown"
    if trusted_hops <= 0:
        return peer
    header = request.headers.get("x-forwarded-for", "")
    hops = [h.strip() for h in header.split(",") if h.strip()]
    if len(hops) < trusted_hops:
        return peer
    candidate = hops[-trusted_hops]
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        return peer
    return candidate


def enforce(result: RateLimitResult, response: Response | None = None) -> None:
    if response is not None:
        response.headers["X-RateLimit-Limit"] = str(result.limit)
        response.headers["X-RateLimit-Remaining"] = str(result.remaining)
    if not result.allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests, try again later",
            headers={
                "Retry-After": str(result.retry_after),
                "X-RateLimit-Limit": str(result.limit),
                "X-RateLimit-Remaining": "0",
            },
        )


async def limit_auth(request: Request, response: Response, state: State) -> None:
    ip = client_ip(request, state.settings.trusted_proxy_hops)
    enforce(state.limiter.hit("auth", ip, state.settings.rate_limit_auth_per_minute), response)


def require_llm(state: AppState) -> None:
    if not state.llm.configured:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "No LLM is configured: set LLM_API_KEY (and LLM_BASE_URL for providers other than "
            "OpenAI), then restart the app.",
        )
