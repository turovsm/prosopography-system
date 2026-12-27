from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.entities.identity import AuditLog, SchemaPreset, User, Workspace
from app.domain.exceptions import ConflictError, NotFoundError
from app.infrastructure.db.mappers.identity import (
    audit_log_to_domain,
    preset_to_domain,
    user_to_domain,
    workspace_to_domain,
)
from app.infrastructure.db.models.identity import (
    AuditLogModel,
    SchemaPresetModel,
    UserModel,
    WorkspaceModel,
)


class SqlAlchemyUserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, user_id: UUID) -> User | None:
        model = await self._session.get(UserModel, user_id)
        return user_to_domain(model) if model is not None else None

    async def get_by_id_for_update(self, user_id: UUID) -> User | None:
        stmt = select(UserModel).where(UserModel.id == user_id).with_for_update(key_share=True)
        model: UserModel | None = await self._session.scalar(stmt)
        return user_to_domain(model) if model is not None else None

    async def get_by_email(self, email: str) -> User | None:
        model: UserModel | None = await self._session.scalar(
            select(UserModel).where(UserModel.email == email)
        )
        return user_to_domain(model) if model is not None else None

    async def list_all(self, *, limit: int, offset: int) -> list[User]:
        stmt = select(UserModel).order_by(UserModel.created_at.desc()).limit(limit).offset(offset)
        rows = (await self._session.scalars(stmt)).all()
        return [user_to_domain(row) for row in rows]

    async def add(self, user: User) -> User:
        model = UserModel(
            id=user.id,
            email=user.email,
            password_hash=user.password_hash,
            full_name=user.full_name,
            role=user.role,
            is_active=user.is_active,
            quota_overrides_json=dict(user.quota_overrides),
        )
        self._session.add(model)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            raise ConflictError(
                "A user with this email already exists", code="email_taken"
            ) from exc
        await self._session.refresh(model)
        return user_to_domain(model)

    async def update(self, user: User) -> User:
        model = await self._session.get(UserModel, user.id)
        if model is None:
            raise NotFoundError("User not found", code="user_not_found")
        model.full_name = user.full_name
        model.role = user.role
        model.is_active = user.is_active
        model.quota_overrides_json = dict(user.quota_overrides)
        await self._session.flush()
        await self._session.refresh(model)
        return user_to_domain(model)


class SqlAlchemyWorkspaceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, workspace_id: UUID) -> Workspace | None:
        model = await self._session.get(WorkspaceModel, workspace_id)
        return workspace_to_domain(model) if model is not None else None

    async def get_by_owner_and_slug(self, owner_id: UUID, slug: str) -> Workspace | None:
        stmt = select(WorkspaceModel).where(
            WorkspaceModel.owner_id == owner_id,
            WorkspaceModel.slug == slug,
        )
        model: WorkspaceModel | None = await self._session.scalar(stmt)
        return workspace_to_domain(model) if model is not None else None

    async def list_for_owner(self, owner_id: UUID) -> list[Workspace]:
        stmt = (
            select(WorkspaceModel)
            .where(WorkspaceModel.owner_id == owner_id)
            .order_by(WorkspaceModel.created_at.desc())
        )
        rows = (await self._session.scalars(stmt)).all()
        return [workspace_to_domain(row) for row in rows]

    async def count_for_owner(self, owner_id: UUID) -> int:
        stmt = select(func.count(WorkspaceModel.id)).where(WorkspaceModel.owner_id == owner_id)
        count = await self._session.scalar(stmt)
        return int(count or 0)

    async def add(self, workspace: Workspace) -> Workspace:
        model = WorkspaceModel(
            id=workspace.id,
            owner_id=workspace.owner_id,
            preset_id=workspace.preset_id,
            slug=workspace.slug,
            name=workspace.name,
            description=workspace.description,
            schema_config_json=dict(workspace.schema_config),
            settings_json=dict(workspace.settings),
        )
        self._session.add(model)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            raise ConflictError(
                "A workspace with this slug already exists",
                code="workspace_slug_taken",
            ) from exc
        await self._session.refresh(model)
        return workspace_to_domain(model)

    async def update(self, workspace: Workspace) -> Workspace:
        model = await self._session.get(WorkspaceModel, workspace.id)
        if model is None:
            raise NotFoundError("Workspace not found", code="workspace_not_found")
        model.name = workspace.name
        model.description = workspace.description
        model.schema_config_json = dict(workspace.schema_config)
        model.settings_json = dict(workspace.settings)
        await self._session.flush()
        await self._session.refresh(model)
        return workspace_to_domain(model)

    async def delete(self, workspace_id: UUID) -> None:
        await self._session.execute(delete(WorkspaceModel).where(WorkspaceModel.id == workspace_id))


class SqlAlchemySchemaPresetRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, preset_id: UUID) -> SchemaPreset | None:
        model = await self._session.get(SchemaPresetModel, preset_id)
        return preset_to_domain(model) if model is not None else None

    async def get_by_slug(self, slug: str) -> SchemaPreset | None:
        model: SchemaPresetModel | None = await self._session.scalar(
            select(SchemaPresetModel).where(SchemaPresetModel.slug == slug)
        )
        return preset_to_domain(model) if model is not None else None

    async def list_all(self) -> list[SchemaPreset]:
        stmt = select(SchemaPresetModel).order_by(SchemaPresetModel.name.asc())
        rows = (await self._session.scalars(stmt)).all()
        return [preset_to_domain(row) for row in rows]

    async def add(self, preset: SchemaPreset) -> SchemaPreset:
        model = SchemaPresetModel(
            id=preset.id,
            slug=preset.slug,
            name=preset.name,
            description=preset.description,
            schema_definition_json=dict(preset.schema_definition),
            is_system=preset.is_system,
            created_by=preset.created_by,
        )
        self._session.add(model)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            raise ConflictError(
                "A schema preset with this slug already exists",
                code="preset_slug_taken",
            ) from exc
        await self._session.refresh(model)
        return preset_to_domain(model)

    async def update(self, preset: SchemaPreset) -> SchemaPreset:
        model = await self._session.get(SchemaPresetModel, preset.id)
        if model is None:
            raise NotFoundError("Schema preset not found", code="preset_not_found")
        model.name = preset.name
        model.description = preset.description
        model.schema_definition_json = dict(preset.schema_definition)
        await self._session.flush()
        await self._session.refresh(model)
        return preset_to_domain(model)

    async def delete(self, preset_id: UUID) -> None:
        await self._session.execute(
            delete(SchemaPresetModel).where(SchemaPresetModel.id == preset_id)
        )


class SqlAlchemyAuditLogRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, entry: AuditLog) -> AuditLog:
        model = AuditLogModel(
            id=entry.id,
            actor_user_id=entry.actor_user_id,
            workspace_id=entry.workspace_id,
            action=entry.action,
            target_type=entry.target_type,
            target_id=entry.target_id,
            details_json=dict(entry.details),
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return audit_log_to_domain(model)

    async def list_recent(self, *, limit: int, offset: int) -> list[AuditLog]:
        stmt = (
            select(AuditLogModel)
            .order_by(AuditLogModel.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.scalars(stmt)).all()
        return [audit_log_to_domain(row) for row in rows]
