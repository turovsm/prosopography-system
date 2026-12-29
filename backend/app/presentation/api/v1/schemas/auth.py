from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field

from app.domain.value_objects.common import UserRole


class RegisterRequestSchema(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)
    full_name: str = Field(min_length=1, max_length=255)


class LoginRequestSchema(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class RefreshRequestSchema(BaseModel):
    refresh_token: str = Field(min_length=1)


class TokenPairResponseSchema(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in_seconds: int


class UserResponseSchema(BaseModel):
    id: UUID
    email: str
    full_name: str
    role: UserRole
    is_active: bool
    quota_overrides: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None


class AdminUpdateUserRequestSchema(BaseModel):
    role: UserRole | None = None
    is_active: bool | None = None
    quota_overrides: dict[str, Any] | None = None


class AuditLogResponseSchema(BaseModel):
    id: UUID
    actor_user_id: UUID | None = None
    workspace_id: UUID | None = None
    action: str
    target_type: str
    target_id: UUID | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None


class QueueSnapshotResponseSchema(BaseModel):
    queue_name: str
    pending_count: int
    active_workers: int
    active_tasks: int
