import re
from collections.abc import Callable
from uuid import UUID, uuid4

from app.application.dto.workspaces import (
    CreateSchemaPresetInput,
    CreateWorkspaceInput,
    UpdateSchemaPresetInput,
    UpdateWorkspaceInput,
)
from app.domain.entities.identity import AuditLog, SchemaPreset, User, Workspace
from app.domain.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from app.domain.ports.unit_of_work import UnitOfWorkPort
from app.domain.value_objects.common import UserRole

_SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_MIN_SLUG_LEN = 2
_MAX_SLUG_LEN = 120


def _validate_slug(raw_slug: str, *, code: str) -> str:
    slug = raw_slug.strip().lower()
    if not (_MIN_SLUG_LEN <= len(slug) <= _MAX_SLUG_LEN) or not _SLUG_PATTERN.match(slug):
        raise ValidationError(
            "Slug must be 2-120 lowercase alphanumeric characters separated by single hyphens",
            code=code,
        )
    return slug


def _resolve_max_workspaces(
    user: User,
    *,
    free_max_workspaces: int,
    pro_max_workspaces: int,
) -> int:
    if user.role is UserRole.ADMIN:
        return 0
    override = user.quota_overrides.get("max_workspaces")
    if isinstance(override, int) and override >= 0:
        return override
    if user.role is UserRole.PRO:
        return pro_max_workspaces
    return free_max_workspaces


class AuthorizeWorkspaceAccessUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, workspace_id: UUID, user: User) -> Workspace:
        async with self._uow_factory() as uow:
            workspace = await uow.workspaces.get_by_id(workspace_id)
        if workspace is None:
            raise NotFoundError("Workspace not found", code="workspace_not_found")
        if workspace.owner_id != user.id and user.role is not UserRole.ADMIN:
            raise ForbiddenError(
                "You do not have access to this workspace",
                code="workspace_access_denied",
            )
        return workspace


class CreateWorkspaceUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWorkPort],
        *,
        free_max_workspaces: int,
        pro_max_workspaces: int,
    ) -> None:
        self._uow_factory = uow_factory
        self._free_max_workspaces = free_max_workspaces
        self._pro_max_workspaces = pro_max_workspaces

    async def execute(self, *, owner: User, data: CreateWorkspaceInput) -> Workspace:
        slug = _validate_slug(data.slug, code="invalid_workspace_slug")
        name = data.name.strip()
        if not name:
            raise ValidationError("Workspace name must not be empty", code="invalid_workspace_name")

        async with self._uow_factory() as uow:
            locked_owner = await uow.users.get_by_id_for_update(owner.id)
            if locked_owner is None or not locked_owner.is_active:
                raise NotFoundError("Owner account not found", code="user_not_found")

            max_workspaces = _resolve_max_workspaces(
                locked_owner,
                free_max_workspaces=self._free_max_workspaces,
                pro_max_workspaces=self._pro_max_workspaces,
            )

            if max_workspaces > 0:
                current_count = await uow.workspaces.count_for_owner(locked_owner.id)
                if current_count >= max_workspaces:
                    raise ForbiddenError(
                        f"Workspace limit reached ({max_workspaces}) for your plan tier",
                        code="workspace_quota_exceeded",
                    )

            if await uow.workspaces.get_by_owner_and_slug(locked_owner.id, slug) is not None:
                raise ConflictError(
                    "A workspace with this slug already exists",
                    code="workspace_slug_taken",
                )

            schema_config: dict[str, object] = {}
            if data.preset_id is not None:
                preset = await uow.presets.get_by_id(data.preset_id)
                if preset is None:
                    raise NotFoundError("Schema preset not found", code="preset_not_found")
                schema_config.update(preset.schema_definition)
            if data.schema_config:
                schema_config.update(data.schema_config)

            workspace = await uow.workspaces.add(
                Workspace(
                    id=uuid4(),
                    owner_id=locked_owner.id,
                    slug=slug,
                    name=name,
                    description=data.description.strip(),
                    preset_id=data.preset_id,
                    schema_config=schema_config,
                    settings=dict(data.settings) if data.settings else {},
                )
            )
            await uow.commit()
            return workspace


class ListUserWorkspacesUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, owner_id: UUID) -> list[Workspace]:
        async with self._uow_factory() as uow:
            return await uow.workspaces.list_for_owner(owner_id)


class UpdateWorkspaceUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, data: UpdateWorkspaceInput) -> Workspace:
        async with self._uow_factory() as uow:
            workspace = await uow.workspaces.get_by_id(data.workspace_id)
            if workspace is None:
                raise NotFoundError("Workspace not found", code="workspace_not_found")
            if data.name is not None:
                stripped = data.name.strip()
                if not stripped:
                    raise ValidationError(
                        "Workspace name must not be empty",
                        code="invalid_workspace_name",
                    )
                workspace.name = stripped
            if data.description is not None:
                workspace.description = data.description.strip()
            if data.schema_config is not None:
                workspace.schema_config = dict(data.schema_config)
            if data.settings is not None:
                workspace.settings = dict(data.settings)
            updated = await uow.workspaces.update(workspace)
            await uow.commit()
            return updated


class DeleteWorkspaceUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, workspace_id: UUID) -> None:
        async with self._uow_factory() as uow:
            if await uow.workspaces.get_by_id(workspace_id) is None:
                raise NotFoundError("Workspace not found", code="workspace_not_found")
            await uow.workspaces.delete(workspace_id)
            await uow.commit()


class ListSchemaPresetsUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self) -> list[SchemaPreset]:
        async with self._uow_factory() as uow:
            return await uow.presets.list_all()


class CreateSchemaPresetUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, actor_user_id: UUID, data: CreateSchemaPresetInput) -> SchemaPreset:
        slug = _validate_slug(data.slug, code="invalid_preset_slug")
        name = data.name.strip()
        if not name:
            raise ValidationError("Preset name must not be empty", code="invalid_preset_name")

        async with self._uow_factory() as uow:
            if await uow.presets.get_by_slug(slug) is not None:
                raise ConflictError(
                    "A schema preset with this slug already exists",
                    code="preset_slug_taken",
                )
            preset = await uow.presets.add(
                SchemaPreset(
                    id=uuid4(),
                    slug=slug,
                    name=name,
                    description=data.description.strip(),
                    schema_definition=dict(data.schema_definition)
                    if data.schema_definition
                    else {},
                    is_system=True,
                    created_by=actor_user_id,
                )
            )
            await uow.audit_logs.add(
                AuditLog(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    action="admin.preset_created",
                    target_type="schema_preset",
                    target_id=preset.id,
                    details={"slug": preset.slug},
                )
            )
            await uow.commit()
            return preset


class UpdateSchemaPresetUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, actor_user_id: UUID, data: UpdateSchemaPresetInput) -> SchemaPreset:
        async with self._uow_factory() as uow:
            preset = await uow.presets.get_by_id(data.preset_id)
            if preset is None:
                raise NotFoundError("Schema preset not found", code="preset_not_found")
            if data.name is not None:
                stripped = data.name.strip()
                if not stripped:
                    raise ValidationError(
                        "Preset name must not be empty", code="invalid_preset_name"
                    )
                preset.name = stripped
            if data.description is not None:
                preset.description = data.description.strip()
            if data.schema_definition is not None:
                preset.schema_definition = dict(data.schema_definition)
            updated = await uow.presets.update(preset)
            await uow.audit_logs.add(
                AuditLog(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    action="admin.preset_updated",
                    target_type="schema_preset",
                    target_id=updated.id,
                    details={"slug": updated.slug},
                )
            )
            await uow.commit()
            return updated


class DeleteSchemaPresetUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, actor_user_id: UUID, preset_id: UUID) -> None:
        async with self._uow_factory() as uow:
            preset = await uow.presets.get_by_id(preset_id)
            if preset is None:
                raise NotFoundError("Schema preset not found", code="preset_not_found")
            await uow.presets.delete(preset_id)
            await uow.audit_logs.add(
                AuditLog(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    action="admin.preset_deleted",
                    target_type="schema_preset",
                    target_id=preset_id,
                    details={"slug": preset.slug},
                )
            )
            await uow.commit()
