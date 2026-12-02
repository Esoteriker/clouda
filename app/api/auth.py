"""``/api/auth`` - registration, login, tokens, password reset, user administration and profiles."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Cookie, Depends, Query, Response
from fastapi.responses import JSONResponse

from app.api.deps import ACCESS_COOKIE, REFRESH_COOKIE, CurrentUserDep, ServicesDep, get_current_user, require_admin
from app.core.config import Settings
from app.core.errors import InvalidTokenError, JsonError, error_body
from app.core.security import ACCESS_EXPIRATION, REFRESH_EXPIRATION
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
from app.services.auth_service import LoginResult

router = APIRouter(tags=["auth"])

Authenticated = Depends(get_current_user)
AdminOnly = Depends(require_admin)


# -- cookies ---------------------------------------------------------------------------------------
def refresh_cookie_path(settings: Settings) -> str:
    """The refresh cookie is only sent to the refresh endpoint (which lives under the context path)."""
    return f"{settings.resolved_context_path}/api/auth/refresh-token"


def _cookie_options(settings: Settings) -> dict[str, Any]:
    return {
        "httponly": True,  # not readable from JavaScript
        "secure": settings.cookie_secure,
        "samesite": settings.cookie_samesite.lower(),
    }


def set_access_cookie(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        ACCESS_COOKIE, token, max_age=int(ACCESS_EXPIRATION.total_seconds()), path="/", **_cookie_options(settings)
    )


def set_refresh_cookie(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        REFRESH_COOKIE,
        token,
        max_age=int(REFRESH_EXPIRATION.total_seconds()),
        path=refresh_cookie_path(settings),
        **_cookie_options(settings),
    )


def _start_session(response: Response, result: LoginResult, settings: Settings) -> UserInfo:
    set_access_cookie(response, result.access_token, settings)
    set_refresh_cookie(response, result.refresh_token, settings)
    return result.user


# -- public endpoints --------------------------------------------------------------------------------
@router.post("/register", response_model=UserInfo)
async def register(
    body: RegisterRequest,
    response: Response,
    services: ServicesDep,
    token: Annotated[str, Query(description="Invitation token from the invitation email")],
) -> UserInfo:
    if not services.auth.validate_invitation_token(token, body.email):
        raise JsonError(400, {"error": "Invalid or mismatched token"})
    return _start_session(response, await services.auth.register(body), services.settings)


@router.post("/login", response_model=UserInfo)
async def login(body: LoginRequest, response: Response, services: ServicesDep) -> UserInfo:
    return _start_session(response, await services.auth.login(body), services.settings)


@router.post("/refresh-token")
async def refresh_token(
    response: Response,
    services: ServicesDep,
    refresh_token: Annotated[str | None, Cookie()] = None,
) -> Any:
    if refresh_token is None:
        return JSONResponse(status_code=401, content=error_body(401, "Refresh token missing"))
    try:
        new_access_token = await services.auth.refresh_token(refresh_token)
    except InvalidTokenError:
        return JSONResponse(status_code=403, content={"message": "Invalid or expired refresh token"})
    # (an expired refresh token raises TokenExpiredError -> 401 through the global handler)
    set_access_cookie(response, new_access_token, services.settings)
    return {"message": "Token refreshed successfully"}


@router.post("/forgot-password")
async def forgot_password(body: ForgotPasswordRequest, services: ServicesDep) -> dict[str, str]:
    await services.auth.send_reset_password_code(body)
    return {"message": "Reset password code sent to your email"}


@router.post("/verify-reset-code")
async def verify_reset_code(body: VerifyResetCodeRequest, services: ServicesDep) -> Any:
    try:
        token = services.auth.verify_reset_password_code(body)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})
    return {"message": "Verification successful", "token": token}


# -- authenticated endpoints -------------------------------------------------------------------------
@router.post("/logout", dependencies=[Authenticated])
async def logout(response: Response, services: ServicesDep) -> dict[str, str]:
    options = _cookie_options(services.settings)
    response.delete_cookie(ACCESS_COOKIE, path="/", **options)
    response.delete_cookie(REFRESH_COOKIE, path=refresh_cookie_path(services.settings), **options)
    return {"message": "Logout successful"}


@router.put("/update")
async def update(
    body: UpdateRequest,
    caller: CurrentUserDep,
    services: ServicesDep,
) -> dict[str, str]:
    """Change the password and/or username of the account ``email``.

    Allowed for the account's owner and for administrators. The password-reset flow is the owner case: the
    token returned by ``verify-reset-code`` belongs to the account that is being reset.
    """
    await services.auth.update(body, caller)
    return {"message": "User updated successfully"}


@router.put("/change-password", dependencies=[Authenticated])
async def change_password(body: ChangePasswordRequest, services: ServicesDep) -> dict[str, str]:
    await services.auth.change_password(body)
    return {"message": "Password updated successfully"}


@router.put("/{user_id}/update-profile")
async def update_profile(
    user_id: str, body: dict[str, Any], services: ServicesDep, caller: CurrentUserDep
) -> Response:
    """Merge settings into a profile. Your own (administrators: anybody's); somebody else's is a 404."""
    await services.auth.update_profile(user_id, body, caller)
    return Response(status_code=200)


@router.get("/{user_id}/profile")
async def get_profile(user_id: str, services: ServicesDep, caller: CurrentUserDep) -> dict[str, Any]:
    """A profile. Your own (administrators: anybody's); somebody else's is a 404."""
    return await services.auth.get_profile(user_id, caller)


# -- admin endpoints ---------------------------------------------------------------------------------
@router.get("/users", response_model=list[UserListItem], dependencies=[AdminOnly])
async def get_all_users(filter: Annotated[UserFilter, Query()], services: ServicesDep) -> list[UserListItem]:
    return await services.auth.get_all_users(filter)


@router.put("/users/{user_id}/credit", dependencies=[AdminOnly])
async def update_credit(user_id: str, body: CpuCreditChangeRequest, services: ServicesDep) -> dict[str, str]:
    await services.auth.update_cpu_credit(user_id, body)
    return {"message": "CPU credit updated"}


@router.put("/users/{user_id}/role", dependencies=[AdminOnly])
async def update_role(user_id: str, body: RoleChangeRequest, services: ServicesDep) -> dict[str, str]:
    await services.auth.update_role(user_id, body)
    return {"message": "Role updated"}


@router.post("/invite", dependencies=[AdminOnly])
async def invite_user(body: InviteRequest, services: ServicesDep) -> dict[str, str]:
    """Email an invitation link to ``email``. Administrators only."""
    await services.auth.send_invitation_email(body)
    return {"message": "Invitation sent successfully"}
