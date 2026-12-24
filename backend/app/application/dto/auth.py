from dataclasses import dataclass
from typing import Any
from uuid import UUID

from app.domain.value_objects.common import UserRole


@dataclass(frozen=True, slots=True)
class RegisterUserInput:
    email: str
    password: str
    full_name: str


@dataclass(frozen=True, slots=True)
class LoginUserInput:
    email: str
    password: str


@dataclass(frozen=True, slots=True)
class AdminUpdateUserInput:
    target_user_id: UUID
    role: UserRole | None = None
    is_active: bool | None = None
    quota_overrides: dict[str, Any] | None = None
