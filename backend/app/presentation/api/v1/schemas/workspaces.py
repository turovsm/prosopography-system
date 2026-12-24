from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


class CreateWorkspaceRequestSchema(BaseModel):
    slug: str = Field(min_length=2, max_length=120)
    name: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=4000)
    preset_id: UUID | None = None
    schema_config: dict[str, Any] = Field(default_factory=dict)
    settings: dict[str, Any] = Field(default_factory=dict)


class UpdateWorkspaceRequestSchema(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=4000)
    schema_config: dict[str, Any] | None = None
    settings: dict[str, Any] | None = None


class WorkspaceResponseSchema(BaseModel):
    id: UUID
    owner_id: UUID
    slug: str
    name: str
    description: str
    preset_id: UUID | None = None
    schema_config: dict[str, Any]
    settings: dict[str, Any]
    created_at: datetime | None = None
    updated_at: datetime | None = None


class CreateSchemaPresetRequestSchema(BaseModel):
    slug: str = Field(min_length=2, max_length=120)
    name: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=4000)
    schema_definition: dict[str, Any] = Field(default_factory=dict)


class UpdateSchemaPresetRequestSchema(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=4000)
    schema_definition: dict[str, Any] | None = None


class SchemaPresetResponseSchema(BaseModel):
    id: UUID
    slug: str
    name: str
    description: str
    schema_definition: dict[str, Any]
    is_system: bool
    created_by: UUID | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
