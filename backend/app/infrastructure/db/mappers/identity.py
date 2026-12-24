from app.domain.entities.identity import AuditLog, SchemaPreset, User, Workspace
from app.infrastructure.db.models.identity import (
    AuditLogModel,
    SchemaPresetModel,
    UserModel,
    WorkspaceModel,
)


def user_to_domain(model: UserModel) -> User:
    return User(
        id=model.id,
        email=model.email,
        password_hash=model.password_hash,
        full_name=model.full_name,
        role=model.role,
        is_active=model.is_active,
        quota_overrides=dict(model.quota_overrides_json),
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def preset_to_domain(model: SchemaPresetModel) -> SchemaPreset:
    return SchemaPreset(
        id=model.id,
        slug=model.slug,
        name=model.name,
        description=model.description,
        schema_definition=dict(model.schema_definition_json),
        is_system=model.is_system,
        created_by=model.created_by,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def workspace_to_domain(model: WorkspaceModel) -> Workspace:
    return Workspace(
        id=model.id,
        owner_id=model.owner_id,
        slug=model.slug,
        name=model.name,
        description=model.description,
        preset_id=model.preset_id,
        schema_config=dict(model.schema_config_json),
        settings=dict(model.settings_json),
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def audit_log_to_domain(model: AuditLogModel) -> AuditLog:
    return AuditLog(
        id=model.id,
        actor_user_id=model.actor_user_id,
        workspace_id=model.workspace_id,
        action=model.action,
        target_type=model.target_type,
        target_id=model.target_id,
        details=dict(model.details_json),
        created_at=model.created_at,
    )
