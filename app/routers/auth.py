"""Register, log in, log out (revokes every session of the user), current user."""

from __future__ import annotations

import asyncio
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.deps import CSRF_COOKIE, SESSION_COOKIE, AppState, CurrentUser, Session, State, limit_auth
from app.models import User
from app.schemas import AuthOut, LoginIn, RegisterIn, UserOut
from app.security import (
    create_session_token,
    hash_password,
    needs_rehash,
    new_csrf_token,
    verify_password,
)
from app.seed import add_getting_started

log = logging.getLogger("app.auth")
router = APIRouter(prefix="/api/auth", tags=["auth"])


def _issue(state: AppState, response: Response, user: User) -> AuthOut:
    s = state.settings
    ttl = s.session_ttl_hours * 3600
    token = create_session_token(
        secret=s.jwt_secret, user_id=user.id, version=user.token_version, ttl_seconds=ttl
    )
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=ttl,
        path="/",
        httponly=True,
        secure=s.cookie_secure,
        samesite="lax",
    )
    # Double-submit CSRF token: readable by the UI, echoed in the X-CSRF-Token header.
    response.set_cookie(
        CSRF_COOKIE,
        new_csrf_token(),
        max_age=ttl,
        path="/",
        httponly=False,
        secure=s.cookie_secure,
        samesite="lax",
    )
    response.headers["Cache-Control"] = "no-store"
    return AuthOut(access_token=token, expires_in=ttl, user=UserOut.model_validate(user))


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    response_model=AuthOut,
    dependencies=[Depends(limit_auth)],
)
async def register(data: RegisterIn, response: Response, state: State, db: Session) -> AuthOut:
    if not state.settings.allow_registration:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Registration is closed on this hub")
    user = User(
        id=uuid.uuid4(),
        email=data.email,
        display_name=data.display_name or data.email.split("@", 1)[0][:80],
        password_hash=await asyncio.to_thread(hash_password, data.password),
        token_version=0,
    )
    db.add(user)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email exists") from None
    seeded = None
    if state.settings.seed_demo_data and state.llm.configured:
        seeded = add_getting_started(db, user.id)
    await db.commit()
    await db.refresh(user)
    if seeded is not None:
        state.worker.enqueue(seeded)
    log.info("user registered", extra={"user_id": str(user.id)})
    return _issue(state, response, user)


@router.post("/login", response_model=AuthOut, dependencies=[Depends(limit_auth)])
async def login(data: LoginIn, response: Response, state: State, db: Session) -> AuthOut:
    user = await db.scalar(select(User).where(User.email == data.email))
    stored_hash = user.password_hash if user else None
    if not await asyncio.to_thread(verify_password, stored_hash, data.password) or user is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if needs_rehash(user.password_hash):
        user.password_hash = await asyncio.to_thread(hash_password, data.password)
        await db.commit()
    return _issue(state, response, user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(user: CurrentUser, state: State, db: Session) -> Response:
    await db.execute(
        update(User).where(User.id == user.id).values(token_version=User.token_version + 1)
    )
    await db.commit()
    out = Response(status_code=status.HTTP_204_NO_CONTENT)
    secure = state.settings.cookie_secure
    out.delete_cookie(SESSION_COOKIE, path="/", secure=secure, httponly=True, samesite="lax")
    out.delete_cookie(CSRF_COOKIE, path="/", secure=secure, samesite="lax")
    return out


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser) -> UserOut:
    return UserOut.model_validate(user)
