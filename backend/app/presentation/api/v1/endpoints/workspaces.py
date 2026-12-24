from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status

from app.application.dto.workspaces import (
    CreateSchemaPresetInput,
    CreateWorkspaceInput,
    UpdateSchemaPresetInput,
    UpdateWorkspaceInput,
)
from app.core.container import AppContainer
from app.domain.entities.identity import SchemaPreset, User, Workspace
from app.presentation.api.dependencies import (
    get_authorized_workspace,
    get_container,
    get_current_user,
    require_admin,
)
from app.presentation.api.v1.schemas.workspaces import (
    CreateSchemaPresetRequestSchema,
    CreateWorkspaceRequestSchema,
    SchemaPresetResponseSchema,
    UpdateSchemaPresetRequestSchema,
    UpdateWorkspaceRequestSchema,
    WorkspaceResponseSchema,
)

workspaces_router = APIRouter(prefix="/workspaces", tags=["workspaces"])
presets_router = APIRouter(prefix="/presets", tags=["presets"])


def _to_workspace_schema(ws: Workspace) -> WorkspaceResponseSchema:
    return WorkspaceResponseSchema(
        id=ws.id,
        owner_id=ws.owner_id,
        slug=ws.slug,
        name=ws.name,
        description=ws.description,
        preset_id=ws.preset_id,
        schema_config=ws.schema_config,
        settings=ws.settings,
        created_at=ws.created_at,
        updated_at=ws.updated_at,
    )


def _to_preset_schema(preset: SchemaPreset) -> SchemaPresetResponseSchema:
    return SchemaPresetResponseSchema(
        id=preset.id,
        slug=preset.slug,
        name=preset.name,
        description=preset.description,
        schema_definition=preset.schema_definition,
        is_system=preset.is_system,
        created_by=preset.created_by,
        created_at=preset.created_at,
        updated_at=preset.updated_at,
    )


@workspaces_router.post(
    "", response_model=WorkspaceResponseSchema, status_code=status.HTTP_201_CREATED
)
async def create_workspace(
    body: CreateWorkspaceRequestSchema,
    current_user: Annotated[User, Depends(get_current_user)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> WorkspaceResponseSchema:
    use_case = container.build_create_workspace_use_case()
    ws = await use_case.execute(
        owner=current_user,
        data=CreateWorkspaceInput(
            slug=body.slug,
            name=body.name,
            description=body.description,
            preset_id=body.preset_id,
            schema_config=body.schema_config,
            settings=body.settings,
        ),
    )
    return _to_workspace_schema(ws)


@workspaces_router.get("", response_model=list[WorkspaceResponseSchema])
async def list_workspaces(
    current_user: Annotated[User, Depends(get_current_user)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> list[WorkspaceResponseSchema]:
    use_case = container.build_list_user_workspaces_use_case()
    items = await use_case.execute(owner_id=current_user.id)
    return [_to_workspace_schema(ws) for ws in items]


@workspaces_router.get("/{workspace_id}", response_model=WorkspaceResponseSchema)
async def get_workspace(
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
) -> WorkspaceResponseSchema:
    return _to_workspace_schema(workspace)


@workspaces_router.patch("/{workspace_id}", response_model=WorkspaceResponseSchema)
async def update_workspace(
    body: UpdateWorkspaceRequestSchema,
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> WorkspaceResponseSchema:
    use_case = container.build_update_workspace_use_case()
    updated = await use_case.execute(
        data=UpdateWorkspaceInput(
            workspace_id=workspace.id,
            name=body.name,
            description=body.description,
            schema_config=body.schema_config,
            settings=body.settings,
        )
    )
    return _to_workspace_schema(updated)


@workspaces_router.delete("/{workspace_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workspace(
    workspace: Annotated[Workspace, Depends(get_authorized_workspace)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> Response:
    use_case = container.build_delete_workspace_use_case()
    await use_case.execute(workspace_id=workspace.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@presets_router.get("", response_model=list[SchemaPresetResponseSchema])
async def list_presets(
    _current_user: Annotated[User, Depends(get_current_user)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> list[SchemaPresetResponseSchema]:
    use_case = container.build_list_schema_presets_use_case()
    presets = await use_case.execute()
    return [_to_preset_schema(p) for p in presets]


@presets_router.post(
    "", response_model=SchemaPresetResponseSchema, status_code=status.HTTP_201_CREATED
)
async def create_preset(
    body: CreateSchemaPresetRequestSchema,
    admin_user: Annotated[User, Depends(require_admin)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> SchemaPresetResponseSchema:
    use_case = container.build_create_schema_preset_use_case()
    preset = await use_case.execute(
        actor_user_id=admin_user.id,
        data=CreateSchemaPresetInput(
            slug=body.slug,
            name=body.name,
            description=body.description,
            schema_definition=body.schema_definition,
        ),
    )
    return _to_preset_schema(preset)


@presets_router.patch("/{preset_id}", response_model=SchemaPresetResponseSchema)
async def update_preset(
    preset_id: UUID,
    body: UpdateSchemaPresetRequestSchema,
    admin_user: Annotated[User, Depends(require_admin)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> SchemaPresetResponseSchema:
    use_case = container.build_update_schema_preset_use_case()
    preset = await use_case.execute(
        actor_user_id=admin_user.id,
        data=UpdateSchemaPresetInput(
            preset_id=preset_id,
            name=body.name,
            description=body.description,
            schema_definition=body.schema_definition,
        ),
    )
    return _to_preset_schema(preset)


@presets_router.delete("/{preset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_preset(
    preset_id: UUID,
    admin_user: Annotated[User, Depends(require_admin)],
    container: Annotated[AppContainer, Depends(get_container)],
) -> Response:
    use_case = container.build_delete_schema_preset_use_case()
    await use_case.execute(actor_user_id=admin_user.id, preset_id=preset_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
