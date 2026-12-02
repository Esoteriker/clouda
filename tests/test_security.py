"""Port of the Spring ``JwtUtilTest`` / ``VerficationCodeTest`` plus checks that tokens and password
hashes interoperate with what the Spring Boot service (jjwt + BCryptPasswordEncoder) produces."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import timedelta

import bcrypt
import jwt
import pytest

from app.core.errors import InvalidTokenError, TokenExpiredError
from app.core.security import JwtService, hash_password, verify_password
from app.services.verification import VerificationCodeStore

SECRET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789AB"  # same secret as the Java test (>= 32 chars)
EMAIL = "user@test.com"


@pytest.fixture
def jwt_service() -> JwtService:
    return JwtService(SECRET)


def _expired_token(subject: str = EMAIL) -> str:
    now = int(time.time())
    return jwt.encode({"sub": subject, "iat": now - 3600, "exp": now - 60}, SECRET.encode(), algorithm="HS256")


# --- ported from JwtUtilTest -----------------------------------------------------------------------
def test_access_token_roundtrip(jwt_service):
    assert jwt_service.extract_email(jwt_service.generate_access_token(EMAIL)) == EMAIL


def test_refresh_token_roundtrip(jwt_service):
    assert jwt_service.extract_email(jwt_service.generate_refresh_token(EMAIL)) == EMAIL


def test_validate_token_success(jwt_service):
    assert jwt_service.validate_token(jwt_service.generate_access_token(EMAIL), EMAIL) is True


def test_validate_token_email_mismatch(jwt_service):
    assert jwt_service.validate_token(jwt_service.generate_access_token(EMAIL), "other@test.com") is False


def test_extract_email_expired_token_raises_token_expired(jwt_service):
    with pytest.raises(TokenExpiredError):
        jwt_service.extract_email(_expired_token())


def test_validate_token_expired_raises_invalid_token(jwt_service):
    # same quirk as Spring: validateToken wraps an expired token into InvalidTokenException
    with pytest.raises(InvalidTokenError):
        jwt_service.validate_token(_expired_token(), EMAIL)


def test_extract_email_tampered_token_raises_invalid(jwt_service):
    with pytest.raises(InvalidTokenError):
        jwt_service.extract_email(jwt_service.generate_access_token(EMAIL) + "abc")


def test_token_signed_with_other_secret_is_rejected(jwt_service):
    foreign = JwtService("another-secret-another-secret-another-secret").generate_access_token(EMAIL)
    with pytest.raises(InvalidTokenError):
        jwt_service.extract_email(foreign)


def test_token_lifetimes(jwt_service):
    def lifetime(token: str) -> timedelta:
        claims = jwt.decode(token, options={"verify_signature": False})
        return timedelta(seconds=claims["exp"] - claims["iat"])

    assert lifetime(jwt_service.generate_access_token(EMAIL)) == timedelta(minutes=30)
    assert lifetime(jwt_service.generate_refresh_token(EMAIL)) == timedelta(days=2)
    assert lifetime(jwt_service.generate_invitation_token(EMAIL)) == timedelta(minutes=60)


# --- interoperability with jjwt -----------------------------------------------------------------------
def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def test_accepts_token_built_the_way_jjwt_builds_it(jwt_service):
    """jjwt: header {"alg":"HS256"} (no "typ"), HMAC-SHA256 over the raw secret bytes."""
    now = int(time.time())
    header = _b64(b'{"alg":"HS256"}')
    payload = _b64(json.dumps({"sub": EMAIL, "iat": now, "exp": now + 600}).encode())
    signature = hmac.new(SECRET.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
    assert jwt_service.extract_email(f"{header}.{payload}.{_b64(signature)}") == EMAIL


def test_tokens_use_plain_hmac_sha256_over_raw_secret(jwt_service):
    """What we issue can be verified with a bare HMAC - i.e. jjwt will accept it too."""
    header, payload, signature = jwt_service.generate_access_token(EMAIL).split(".")
    expected = hmac.new(SECRET.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
    assert signature == _b64(expected)


# --- invitation tokens ------------------------------------------------------------------------------------
def test_invitation_token_valid_for_its_email(jwt_service):
    token = jwt_service.generate_invitation_token("new@test.com")
    assert jwt_service.validate_invitation_token(token, "new@test.com") is True
    assert jwt_service.validate_invitation_token(token, "someone-else@test.com") is False


def test_regular_access_token_is_not_an_invitation(jwt_service):
    # Spring threw a NullPointerException here; the sane answer is "no".
    assert jwt_service.validate_invitation_token(jwt_service.generate_access_token(EMAIL), EMAIL) is False


def test_invitation_token_garbage_and_expired(jwt_service):
    assert jwt_service.validate_invitation_token("not-a-jwt", EMAIL) is False
    assert jwt_service.validate_invitation_token(_expired_token(), EMAIL) is False


# --- passwords ------------------------------------------------------------------------------------------------
def test_password_hash_and_verify():
    hashed = hash_password("s3cret!")
    assert hashed.startswith("$2b$10$")
    assert verify_password("s3cret!", hashed) is True
    assert verify_password("wrong", hashed) is False


def test_verifies_hash_produced_by_spring_bcrypt_encoder():
    spring_style = bcrypt.hashpw(b"a-test-password", bcrypt.gensalt(rounds=6, prefix=b"2a")).decode()  # also what pgcrypto makes
    assert spring_style.startswith("$2a$06$")
    assert verify_password("a-test-password", spring_style) is True


def test_long_passwords_do_not_crash():
    long_password = "x" * 200
    assert verify_password(long_password, hash_password(long_password)) is True


def test_garbage_hash_is_just_a_mismatch():
    assert verify_password("pw", "not-a-bcrypt-hash") is False


# --- ported from VerficationCodeTest + the in-memory code store ---------------------------------------------
def test_issued_code_is_six_digits_and_single_use():
    store = VerificationCodeStore()
    code = store.issue(EMAIL, ttl_minutes=5)
    assert len(code) == 6 and code.isdigit() and 100000 <= int(code) <= 999999
    store.verify_and_consume(EMAIL, code)
    with pytest.raises(ValueError, match="Invalid or expired verification code"):
        store.verify_and_consume(EMAIL, code)


def test_wrong_code_is_rejected_but_keeps_the_real_one_alive():
    store = VerificationCodeStore()
    code = store.issue(EMAIL, ttl_minutes=5)
    wrong = "000000" if code != "000000" else "111111"
    with pytest.raises(ValueError, match="Invalid verification code"):
        store.verify_and_consume(EMAIL, wrong)
    store.verify_and_consume(EMAIL, code)


def test_expired_code_is_rejected_and_cleaned_up():
    store = VerificationCodeStore()
    code = store.issue(EMAIL, ttl_minutes=-1)  # already expired
    with pytest.raises(ValueError, match="Invalid or expired"):
        store.verify_and_consume(EMAIL, code)
    store.issue("a@test.com", ttl_minutes=-1)
    store.issue("b@test.com", ttl_minutes=10)
    assert store.cleanup_expired() == 2  # EMAIL's expired code was never consumed, plus a@test.com


def test_new_code_replaces_the_old_one():
    store = VerificationCodeStore()
    first = store.issue(EMAIL, ttl_minutes=5)
    second = store.issue(EMAIL, ttl_minutes=5)
    if first != second:
        with pytest.raises(ValueError):
            store.verify_and_consume(EMAIL, first)
    store.verify_and_consume(EMAIL, second)
