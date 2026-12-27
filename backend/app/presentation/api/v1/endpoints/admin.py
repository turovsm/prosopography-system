from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.application.dto.auth import AdminUpdateUserInput
from app.core.container import AppContainer
from app.domain.entities.identity import User
from app.presentation.api.dependencies import get_container, require_admin
from app.presentation.api.v1.endpoints.auth import to_user_schema
from app.presentation.api.v1.schemas.auth import (
    AdminUpdateUserRequestSchema,
    AuditLogResponseSchema,
    QueueSnapshotResponseSchema,
    UserResponseSchema,
)

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/users", response_model=list[UserResponseSchema])
async def list_users(
    _admin: Annotated[User, Depends(require_admin)],
    container: Annotated[AppContainer, Depends(get_container)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[UserResponseSchema]:
    use_case = container.build_list_users_admin_use_case()
    users = await use_case.execute(limit=limit, offset=offset)
    return [to_user_schema(u) for u in users]


@router.patch("/users/{user_id}", response_model=UserResponseSchema)
async def update_user(
    user_id: UUID,
    body: AdminUpdateUserRequestSchema,
    admin_user: Annotated[User, Depends(require_admin)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> UserResponseSchema:
    use_case = container.build_update_user_admin_use_case()
    updated = await use_case.execute(
        actor_user_id=admin_user.id,
        data=AdminUpdateUserInput(
            target_user_id=user_id,
            role=body.role,
            is_active=body.is_active,
            quota_overrides=body.quota_overrides,
        ),
    )
    return to_user_schema(updated)


@router.get("/audit-logs", response_model=list[AuditLogResponseSchema])
async def list_audit_logs(
    _admin: Annotated[User, Depends(require_admin)],
    container: Annotated[AppContainer, Depends(get_container)],
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[AuditLogResponseSchema]:
    use_case = container.build_list_audit_logs_admin_use_case()
    logs = await use_case.execute(limit=limit, offset=offset)
    return [
        AuditLogResponseSchema(
            id=entry.id,
            actor_user_id=entry.actor_user_id,
            workspace_id=entry.workspace_id,
            action=entry.action,
            target_type=entry.target_type,
            target_id=entry.target_id,
            details=entry.details,
            created_at=entry.created_at,
        )
        for entry in logs
    ]


@router.get("/queues", response_model=list[QueueSnapshotResponseSchema])
async def list_queues(
    _admin: Annotated[User, Depends(require_admin)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> list[QueueSnapshotResponseSchema]:
    use_case = container.build_get_queue_stats_admin_use_case()
    snapshots = await use_case.execute()
    return [
        QueueSnapshotResponseSchema(
            queue_name=snap.queue_name,
            pending_count=snap.pending_count,
            active_workers=snap.active_workers,
            active_tasks=snap.active_tasks,
        )
        for snap in snapshots
    ]
