from dataclasses import dataclass
from typing import Any
from uuid import UUID


@dataclass(frozen=True, slots=True)
class CreateWorkspaceInput:
    slug: str
    name: str
    description: str = ""
    preset_id: UUID | None = None
    schema_config: dict[str, Any] | None = None
    settings: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class UpdateWorkspaceInput:
    workspace_id: UUID
    name: str | None = None
    description: str | None = None
    schema_config: dict[str, Any] | None = None
    settings: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class CreateSchemaPresetInput:
    slug: str
    name: str
    description: str = ""
    schema_definition: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class UpdateSchemaPresetInput:
    preset_id: UUID
    name: str | None = None
    description: str | None = None
    schema_definition: dict[str, Any] | None = None
