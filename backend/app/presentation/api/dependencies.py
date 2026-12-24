from typing import Annotated
from uuid import UUID

from fastapi import Depends, Path, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.application.use_cases.health import HealthCheckUseCase
from app.core.container import AppContainer
from app.domain.entities.identity import User, Workspace
from app.domain.exceptions import ForbiddenError, UnauthorizedError
from app.domain.value_objects.common import UserRole

_bearer_scheme = HTTPBearer(auto_error=False)


def get_container(request: Request) -> AppContainer:
    container: AppContainer = request.app.state.container
    return container


def get_health_check_use_case(
    container: Annotated[AppContainer, Depends(get_container)],
) -> HealthCheckUseCase:
    return container.build_health_check_use_case()


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise UnauthorizedError("Missing bearer authentication token", code="missing_token")
    use_case = container.build_get_current_user_use_case()
    return await use_case.execute(credentials.credentials)


async def require_admin(
    current_user: Annotated[User, Depends(get_current_user)],
) -> User:
    if current_user.role is not UserRole.ADMIN:
        raise ForbiddenError("Administrator privileges required", code="admin_required")
    return current_user


async def get_authorized_workspace(
    workspace_id: Annotated[UUID, Path(...)],
    current_user: Annotated[User, Depends(get_current_user)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> Workspace:
    use_case = container.build_authorize_workspace_access_use_case()
    return await use_case.execute(workspace_id=workspace_id, user=current_user)
