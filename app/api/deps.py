"""Request dependencies: access to the service container and authentication."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.container import Services
from app.core.errors import ForbiddenError, UnauthorizedError
from app.core.principal import CurrentUser

# Declares the "bearer-jwt" scheme for the Swagger UI "Authorize" button. ``auto_error=False`` because
# the token may also arrive in the ``access_token`` cookie, which is what the web frontend uses.
bearer_scheme = HTTPBearer(scheme_name="bearer-jwt", bearerFormat="JWT", auto_error=False)

ACCESS_COOKIE = "access_token"
REFRESH_COOKIE = "refresh_token"


def get_services(request: Request) -> Services:
    return request.app.state.services


async def get_current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    services: Annotated[Services, Depends(get_services)],
) -> CurrentUser:
    """Authenticate via ``Authorization: Bearer <jwt>`` or, failing that, the ``access_token`` cookie."""
    token = credentials.credentials if credentials is not None else request.cookies.get(ACCESS_COOKIE)
    if not token:
        raise UnauthorizedError("Authentication required")
    return await services.auth.authenticate(token)


async def caller_from_request(request: Request, services: Services) -> CurrentUser:
    """Authenticate by hand, for routes that only *sometimes* require a login (the job log stream).

    Same rules as :func:`get_current_user`, but the route does not declare the security scheme.
    """
    credentials = await bearer_scheme(request)
    return await get_current_user(request, credentials, services)


async def require_admin(user: Annotated[CurrentUser, Depends(get_current_user)]) -> CurrentUser:
    """``@PreAuthorize("hasAnyRole('ADMIN')")``."""
    if not user.is_admin:
        raise ForbiddenError("Access Denied")
    return user


ServicesDep = Annotated[Services, Depends(get_services)]
CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]
