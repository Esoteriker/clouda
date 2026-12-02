"""JWT creation/validation and password hashing.

Tokens are HS256 JWTs signed with the *raw bytes* of ``JWT_SECRET`` - exactly what jjwt's
``Keys.hmacShaKeyFor(secret.getBytes())`` does - so tokens issued by the Spring Boot service
remain valid here (and vice versa) as long as both share the same secret.
Passwords are BCrypt hashes, which Spring's ``BCryptPasswordEncoder`` reads and writes as well.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, UTC
from typing import Any

import bcrypt
import jwt

from app.core.errors import InvalidTokenError, TokenExpiredError

ACCESS_EXPIRATION = timedelta(minutes=30)
REFRESH_EXPIRATION = timedelta(days=2)
INVITATION_EXPIRATION = timedelta(minutes=60)

_BCRYPT_ROUNDS = 10  # Spring's BCryptPasswordEncoder default strength
_BCRYPT_MAX_BYTES = 72


class JwtService:
    def __init__(self, secret: str) -> None:
        self._key = secret.encode("utf-8")

    def _encode(self, subject: str, ttl: timedelta, **claims: Any) -> str:
        now = datetime.now(UTC)
        payload: dict[str, Any] = {"sub": subject, "iat": now, "exp": now + ttl, **claims}
        return jwt.encode(payload, self._key, algorithm="HS256")

    def generate_access_token(self, email: str) -> str:
        return self._encode(email, ACCESS_EXPIRATION)

    def generate_refresh_token(self, email: str) -> str:
        return self._encode(email, REFRESH_EXPIRATION)

    def generate_invitation_token(self, email: str) -> str:
        return self._encode(email, INVITATION_EXPIRATION, invitation=True)

    def extract_all_claims(self, token: str) -> dict[str, Any]:
        """Decode and verify ``token``; raises :class:`TokenExpiredError` / :class:`InvalidTokenError`."""
        try:
            return jwt.decode(
                token,
                self._key,
                algorithms=["HS256"],
                # jjwt does not check "iat"; avoid rejecting tokens because of small clock skew.
                options={"require": ["exp", "sub"], "verify_iat": False},
            )
        except jwt.ExpiredSignatureError as exc:
            raise TokenExpiredError("Token expired") from exc
        except jwt.PyJWTError as exc:
            raise InvalidTokenError("Invalid token") from exc
        except Exception as exc:  # pragma: no cover - defensive, mirrors the Spring catch-all
            raise InvalidTokenError("Token validation failed") from exc

    def extract_email(self, token: str) -> str:
        return str(self.extract_all_claims(token)["sub"])

    def validate_token(self, token: str, email: str) -> bool:
        """True when the token is valid and issued for ``email``.

        Like the Spring implementation, an expired/garbled token raises ``InvalidTokenError``.
        """
        try:
            return self.extract_email(token) == email
        except InvalidTokenError:
            raise
        except Exception as exc:
            raise InvalidTokenError("Token validation failed") from exc

    def validate_invitation_token(self, token: str, email: str) -> bool:
        try:
            claims = self.extract_all_claims(token)
        except (TokenExpiredError, InvalidTokenError):
            return False
        return claims.get("invitation") is True and claims.get("sub") == email


# --- passwords -----------------------------------------------------------------------------
def _password_bytes(raw: str) -> bytes:
    # bcrypt only looks at the first 72 bytes; newer bcrypt releases raise instead of truncating.
    return raw.encode("utf-8")[:_BCRYPT_MAX_BYTES]


def hash_password(raw: str) -> str:
    return bcrypt.hashpw(_password_bytes(raw), bcrypt.gensalt(rounds=_BCRYPT_ROUNDS)).decode("ascii")


def verify_password(raw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(_password_bytes(raw), hashed.encode("utf-8"))
    except ValueError:
        return False


async def hash_password_async(raw: str) -> str:
    """BCrypt is CPU bound (~100 ms); keep it off the event loop that also serves SSE streams."""
    return await asyncio.to_thread(hash_password, raw)


async def verify_password_async(raw: str, hashed: str) -> bool:
    return await asyncio.to_thread(verify_password, raw, hashed)
