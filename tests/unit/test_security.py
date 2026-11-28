import uuid

import jwt
import pytest

from app.security import (
    ALGORITHM,
    TokenError,
    create_session_token,
    csrf_matches,
    decode_session_token,
    hash_password,
    needs_rehash,
    new_csrf_token,
    verify_password,
)

SECRET = "s" * 40


def test_password_hash_roundtrip():
    h = hash_password("correct horse battery")
    assert h.startswith("$argon2id$")
    assert verify_password(h, "correct horse battery")
    assert not verify_password(h, "wrong")
    assert not verify_password(None, "anything")
    assert not verify_password("not-a-hash", "x")
    assert not needs_rehash(h)


def test_session_token_roundtrip():
    uid = uuid.uuid4()
    token = create_session_token(secret=SECRET, user_id=uid, version=3, ttl_seconds=60)
    claims = decode_session_token(token, secret=SECRET)
    assert claims.sub == uid
    assert claims.ver == 3


def test_expired_and_tampered_tokens_fail():
    uid = uuid.uuid4()
    old = create_session_token(secret=SECRET, user_id=uid, version=0, ttl_seconds=60, now=1000)
    with pytest.raises(TokenError):
        decode_session_token(old, secret=SECRET)
    good = create_session_token(secret=SECRET, user_id=uid, version=0, ttl_seconds=60)
    with pytest.raises(TokenError):
        decode_session_token(good, secret="x" * 40)
    with pytest.raises(TokenError):
        decode_session_token(good + "x", secret=SECRET)


def test_token_without_required_claims_or_other_algorithm_fails():
    bad = jwt.encode({"sub": str(uuid.uuid4())}, SECRET, algorithm=ALGORITHM)
    with pytest.raises(TokenError):
        decode_session_token(bad, secret=SECRET)
    none_alg = jwt.encode({"sub": "x", "ver": 0, "exp": 9e9, "iat": 1}, None, algorithm="none")
    with pytest.raises(TokenError):
        decode_session_token(none_alg, secret=SECRET)


def test_csrf():
    token = new_csrf_token()
    assert len(token) >= 40
    assert csrf_matches(token, token)
    assert not csrf_matches(token, token + "x")
    assert not csrf_matches("", "")
    assert not csrf_matches(None, token)
