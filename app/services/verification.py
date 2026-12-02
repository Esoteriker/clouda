"""One-time password-reset codes, kept in memory (port of the ``verificationCodes`` map in ``AuthServiceImpl``).

Per process, like the Spring version: with several instances the code would have to live in Redis/the DB.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True)
class VerificationCode:
    code: str
    expiration_time: datetime


class VerificationCodeStore:
    def __init__(self) -> None:
        self._codes: dict[str, VerificationCode] = {}

    def issue(self, identifier: str, ttl_minutes: int) -> str:
        """Create a fresh 6-digit code for ``identifier`` (replacing any previous one)."""
        code = str(100000 + secrets.randbelow(900000))
        self._codes[identifier] = VerificationCode(code, datetime.now() + timedelta(minutes=ttl_minutes))
        return code

    def verify_and_consume(self, identifier: str, code: str) -> None:
        """Raise ``ValueError`` (with the user-facing message) unless ``code`` is the live code for ``identifier``."""
        stored = self._codes.get(identifier)
        if stored is None or stored.expiration_time < datetime.now():
            raise ValueError("Invalid or expired verification code")
        if not secrets.compare_digest(stored.code.encode(), code.encode()):
            raise ValueError("Invalid verification code")
        del self._codes[identifier]

    def cleanup_expired(self) -> int:
        now = datetime.now()
        expired = [key for key, value in self._codes.items() if value.expiration_time < now]
        for key in expired:
            del self._codes[key]
        return len(expired)
