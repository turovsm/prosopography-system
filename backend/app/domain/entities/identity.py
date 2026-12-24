from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from app.domain.value_objects.common import UserRole


@dataclass(slots=True)
class User:
    id: UUID
    email: str
    password_hash: str
    full_name: str
    role: UserRole = UserRole.FREE
    is_active: bool = True
    quota_overrides: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class SchemaPreset:
    id: UUID
    slug: str
    name: str
    description: str = ""
    schema_definition: dict[str, Any] = field(default_factory=dict)
    is_system: bool = True
    created_by: UUID | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class Workspace:
    id: UUID
    owner_id: UUID
    slug: str
    name: str
    description: str = ""
    preset_id: UUID | None = None
    schema_config: dict[str, Any] = field(default_factory=dict)
    settings: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class AuditLog:
    id: UUID
    action: str
    target_type: str
    actor_user_id: UUID | None = None
    workspace_id: UUID | None = None
    target_id: UUID | None = None
    details: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None
