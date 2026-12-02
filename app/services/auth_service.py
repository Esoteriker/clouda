"""Authentication, registration and user administration (port of ``AuthServiceImpl``)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError, UnauthorizedError
from app.core.principal import CurrentUser
from app.core.security import JwtService, hash_password_async, verify_password_async
from app.models.enums import UserRole
from app.models.user import User
from app.repositories import users
from app.schemas.user import (
    ChangePasswordRequest,
    CpuCreditChangeRequest,
    ForgotPasswordRequest,
    InviteRequest,
    LoginRequest,
    RegisterRequest,
    RoleChangeRequest,
    UpdateRequest,
    UserFilter,
    UserInfo,
    UserListItem,
    VerifyResetCodeRequest,
)
from app.services.email_service import EmailService, EmailType
from app.services.verification import VerificationCodeStore

logger = logging.getLogger(__name__)

DEFAULT_PROFILE: dict[str, Any] = {"autoSave": 10}


@dataclass(frozen=True)
class LoginResult:
    access_token: str
    refresh_token: str
    user: UserInfo


def profile_to_text(profile: Any) -> str | None:
    """The API exposes the profile as a JSON *string* (it is a jsonb object in the database)."""
    if profile is None:
        return None
    if isinstance(profile, str):  # tolerate rows written as a JSON string value
        return profile
    return json.dumps(profile, ensure_ascii=False)


def profile_to_dict(profile: Any) -> dict[str, Any]:
    if isinstance(profile, dict):
        return dict(profile)
    if isinstance(profile, str) and profile.strip():
        try:
            parsed = json.loads(profile)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def user_info(user: User) -> UserInfo:
    return UserInfo(
        id=user.id,
        email=user.email,
        name=user.username,
        role=user.role,
        cpu_credit=user.cpu_credit,
        profile=profile_to_text(user.profile),
    )


class AuthService:
    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        jwt: JwtService,
        email: EmailService,
        codes: VerificationCodeStore,
    ) -> None:
        self._settings = settings
        self._sf = session_factory
        self._jwt = jwt
        self._email = email
        self._codes = codes

    # -- request authentication ---------------------------------------------------------------
    async def authenticate(self, token: str) -> CurrentUser:
        """Resolve an access token to the user it belongs to (role is read fresh from the database)."""
        claims = self._jwt.extract_all_claims(token)  # TokenExpiredError (401) / InvalidTokenError (403)
        if claims.get("invitation") is True:
            raise ForbiddenError("Invitation token cannot access this endpoint")
        email = str(claims["sub"])
        async with self._sf() as session:
            user = await users.get_by_email(session, email)
        if user is None:
            raise UnauthorizedError("User not found")
        return CurrentUser(id=user.id, email=user.email, username=user.username, role=user.role)

    def validate_invitation_token(self, token: str, email: str) -> bool:
        return self._jwt.validate_invitation_token(token, email)

    # -- register / login ---------------------------------------------------------------------
    def _tokens_for(self, user: User) -> LoginResult:
        return LoginResult(
            access_token=self._jwt.generate_access_token(user.email),
            refresh_token=self._jwt.generate_refresh_token(user.email),
            user=user_info(user),
        )

    async def register(self, request: RegisterRequest) -> LoginResult:
        password_hash = await hash_password_async(request.password)
        async with self._sf() as session:
            if await users.exists_by_email(session, request.email):
                raise ConflictError("Email already exists.")
            user = User(
                username=request.username,
                email=request.email,
                password=password_hash,
                role=UserRole.GUEST,  # default role, an admin can promote the user later
                cpu_credit=0,
                profile=dict(DEFAULT_PROFILE),
            )
            session.add(user)
            try:
                await session.commit()
            except IntegrityError as exc:  # lost a race against a concurrent registration
                await session.rollback()
                raise ConflictError("Email already exists.") from exc
        return self._tokens_for(user)

    async def login(self, request: LoginRequest) -> LoginResult:
        async with self._sf() as session:
            user = await users.get_by_email(session, request.email)
        if user is None:
            raise NotFoundError("User not found")
        if not await verify_password_async(request.password, user.password):
            raise UnauthorizedError("Invalid password")
        logger.info("User logged in: %s", user.email)
        return self._tokens_for(user)

    async def refresh_token(self, refresh_token: str) -> str:
        """Exchange a refresh token for a new access token.

        Raises ``TokenExpiredError`` (401) or ``InvalidTokenError`` (403).
        """
        email = self._jwt.extract_email(refresh_token)
        return self._jwt.generate_access_token(email)

    # -- account changes ----------------------------------------------------------------------
    async def update(self, request: UpdateRequest, caller: CurrentUser) -> None:
        """Change an account's password and/or username.

        Only the account's owner or an administrator may do that. The password-reset flow is the owner case:
        the token the frontend gets from ``verify-reset-code`` is issued for the account being reset.
        """
        if request.email is None:
            raise BadRequestError("Email is required for update")
        if caller.role != UserRole.ADMIN and caller.email != request.email:
            # decided before the lookup, so this cannot be used to find out which accounts exist
            raise ForbiddenError("Access Denied")
        new_hash = await hash_password_async(request.password) if request.password is not None else None
        async with self._sf() as session:
            user = await users.get_by_email(session, request.email)
            if user is None:
                raise NotFoundError("User not found")
            if new_hash is not None:
                user.password = new_hash
            if request.username is not None:
                user.username = request.username
            await session.commit()

    async def change_password(self, request: ChangePasswordRequest) -> None:
        async with self._sf() as session:
            user = await users.get_by_email(session, request.email)
            if user is None:
                raise NotFoundError("User not found")
            if not await verify_password_async(request.old_password, user.password):
                raise BadRequestError("Old password is incorrect")
            user.password = await hash_password_async(request.new_password)
            await session.commit()

    # -- password reset -----------------------------------------------------------------------
    async def send_reset_password_code(self, request: ForgotPasswordRequest) -> None:
        async with self._sf() as session:
            user = await users.get_by_email(session, request.email)
        if user is None:
            raise NotFoundError("User not found")
        minutes = self._settings.reset_code_expiration_minutes
        code = self._codes.issue(user.email, minutes)
        self._email.send_email_in_background(
            EmailType.PASSWORD_RESET,
            user.email,
            {"verificationCode": code, "expirationMinutes": minutes},
        )

    def verify_reset_password_code(self, request: VerifyResetCodeRequest) -> str:
        """Check the emailed code; returns a short-lived token the frontend uses to set the new password.

        Raises ``ValueError`` with the user-facing reason when the code is wrong or expired.
        """
        self._codes.verify_and_consume(request.identifier, request.code)
        return self._jwt.generate_access_token(request.identifier)

    # -- invitations --------------------------------------------------------------------------
    async def send_invitation_email(self, request: InviteRequest) -> None:
        # The endpoint already requires a logged-in administrator; ``host_mail`` is still verified as before.
        async with self._sf() as session:
            host = await users.get_by_email(session, request.host_mail)
            if host is None:
                raise NotFoundError("Host user not found")
            if host.role != UserRole.ADMIN:
                raise ForbiddenError("Insufficient user privileges")
            if await users.exists_by_email(session, request.email):
                raise ConflictError("User with same email already exists")

        token = self._jwt.generate_invitation_token(request.email)
        link = f"{self._settings.frontend_url}?invitationToken={token}"
        self._email.send_email_in_background(EmailType.REGISTRATION, request.email, {"actionUrl": link})

    # -- administration -----------------------------------------------------------------------
    async def get_all_users(self, filter: UserFilter) -> list[UserListItem]:
        async with self._sf() as session:
            rows = (await session.scalars(users.list_query(filter))).all()
        return [
            UserListItem(
                id=u.id, email=u.email, username=u.username, role=u.role.value, cpu_credit=u.cpu_credit
            )
            for u in rows
        ]

    async def update_cpu_credit(self, user_id: str, request: CpuCreditChangeRequest) -> None:
        async with self._sf() as session:
            user = await self._require_user(session, user_id)
            user.cpu_credit = request.cpu_credit  # type: ignore[assignment]  (validated non-null)
            await session.commit()

    async def update_role(self, user_id: str, request: RoleChangeRequest) -> None:
        async with self._sf() as session:
            user = await self._require_user(session, user_id)
            user.role = request.role  # type: ignore[assignment]  (validated non-null)
            await session.commit()

    # -- profile (private: the owner and administrators only) ---------------------------------
    async def update_profile(self, user_id: str, new_data: dict[str, Any], caller: CurrentUser) -> None:
        async with self._sf() as session:
            user = await self._require_user(session, user_id, caller)
            user.profile = {**profile_to_dict(user.profile), **new_data}  # shallow merge, new keys win
            await session.commit()

    async def get_profile(self, user_id: str, caller: CurrentUser) -> dict[str, Any]:
        async with self._sf() as session:
            user = await self._require_user(session, user_id, caller)
        return profile_to_dict(user.profile)

    async def get_user_info(self, user_id: str) -> UserInfo:
        async with self._sf() as session:
            user = await self._require_user(session, user_id)
        return user_info(user)

    @staticmethod
    async def _require_user(session: AsyncSession, user_id: str, caller: CurrentUser | None = None) -> User:
        """Load a user. With a ``caller`` (the profile endpoints) somebody else's account is answered exactly like
        one that does not exist."""
        user = await users.get(session, user_id)
        if user is None or (caller is not None and not caller.can_access(user_id)):
            raise NotFoundError(f"User not found with id: {user_id}")
        return user
