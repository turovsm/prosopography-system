from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, update

from app.core.config import get_settings
from app.core.container import AppContainer
from app.domain.value_objects.common import UserRole
from app.infrastructure.db.models import (
    AuditLogModel,
    SchemaPresetModel,
    UserModel,
    WorkspaceModel,
)
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.main import create_app


@pytest_asyncio.fixture
async def live_container() -> AsyncIterator[AppContainer]:
    settings = get_settings()
    container = AppContainer(settings)
    await container.startup()
    try:
        yield container
    finally:
        await container.shutdown()


@pytest.mark.asyncio
async def test_auth_tiers_quotas_workspaces_presets_and_admin_flow(
    live_container: AppContainer,
) -> None:
    test_settings = live_container.settings.model_copy(
        update={
            "quota": live_container.settings.quota.model_copy(update={"free_max_workspaces": 1})
        }
    )
    live_container.settings = test_settings
    app = create_app(settings=test_settings, container=live_container)

    suffix = uuid4().hex[:8]
    free_email = f"free-{suffix}@example.com"
    other_email = f"other-{suffix}@example.com"
    admin_email = f"admin-{suffix}@example.com"
    preset_slug = f"decembrists-{suffix}"

    created_user_ids: list[UUID] = []
    created_preset_ids: list[UUID] = []

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for email, name in (
                (free_email, "Бесплатный Историк"),
                (other_email, "Другой Исследователь"),
                (admin_email, "Системный Администратор"),
            ):
                reg = await client.post(
                    "/api/v1/auth/register",
                    json={"email": email, "password": "SecurePassword!1825", "full_name": name},
                )
                assert reg.status_code == 201
                assert reg.json()["role"] == "free"
                created_user_ids.append(UUID(reg.json()["id"]))

            free_user_id, _other_user_id, admin_user_id = created_user_ids

            async with SqlAlchemyUnitOfWork(live_container.db_manager.sessionmaker) as uow:
                await uow.session.execute(
                    update(UserModel)
                    .where(UserModel.id == admin_user_id)
                    .values(role=UserRole.ADMIN)
                )
                await uow.commit()

            async def _auth_headers(email: str) -> dict[str, str]:
                resp = await client.post(
                    "/api/v1/auth/login",
                    json={"email": email, "password": "SecurePassword!1825"},
                )
                assert resp.status_code == 200
                return {"Authorization": f"Bearer {resp.json()['access_token']}"}

            free_headers = await _auth_headers(free_email)
            other_headers = await _auth_headers(other_email)
            admin_headers = await _auth_headers(admin_email)

            forbidden_preset = await client.post(
                "/api/v1/presets",
                headers=free_headers,
                json={"slug": preset_slug, "name": "Unauthorized"},
            )
            assert forbidden_preset.status_code == 403

            preset_resp = await client.post(
                "/api/v1/presets",
                headers=admin_headers,
                json={
                    "slug": preset_slug,
                    "name": "Декабристы",
                    "schema_definition": {"attributes": ["estate", "rank"]},
                },
            )
            assert preset_resp.status_code == 201
            preset_id = preset_resp.json()["id"]
            created_preset_ids.append(UUID(preset_id))

            ws1 = await client.post(
                "/api/v1/workspaces",
                headers=free_headers,
                json={
                    "slug": "decembrists-1825",
                    "name": "Мой корпус декабристов",
                    "preset_id": preset_id,
                },
            )
            assert ws1.status_code == 201
            ws1_id = ws1.json()["id"]
            assert ws1.json()["schema_config"] == {"attributes": ["estate", "rank"]}

            ws2_blocked = await client.post(
                "/api/v1/workspaces",
                headers=free_headers,
                json={"slug": "second-ws", "name": "Второй проект"},
            )
            assert ws2_blocked.status_code == 403
            assert ws2_blocked.json()["error"]["code"] == "workspace_quota_exceeded"

            assert (
                await client.get(f"/api/v1/workspaces/{ws1_id}", headers=other_headers)
            ).status_code == 403
            assert (
                await client.get(f"/api/v1/workspaces/{ws1_id}", headers=admin_headers)
            ).status_code == 200

            upgrade_resp = await client.patch(
                f"/api/v1/admin/users/{free_user_id}",
                headers=admin_headers,
                json={"role": "pro"},
            )
            assert upgrade_resp.status_code == 200
            assert upgrade_resp.json()["role"] == "pro"

            ws2_ok = await client.post(
                "/api/v1/workspaces",
                headers=free_headers,
                json={"slug": "second-ws", "name": "Второй проект"},
            )
            assert ws2_ok.status_code == 201

            self_demote = await client.patch(
                f"/api/v1/admin/users/{admin_user_id}",
                headers=admin_headers,
                json={"role": "free"},
            )
            assert self_demote.status_code == 403

            logs = await client.get("/api/v1/admin/audit-logs", headers=admin_headers)
            assert logs.status_code == 200
            records = {
                (entry["action"], entry["actor_user_id"], entry["target_id"])
                for entry in logs.json()
            }
            assert ("admin.preset_created", str(admin_user_id), preset_id) in records
            assert ("admin.user_updated", str(admin_user_id), str(free_user_id)) in records

    finally:
        async with SqlAlchemyUnitOfWork(live_container.db_manager.sessionmaker) as uow:
            if created_user_ids:
                await uow.session.execute(
                    delete(AuditLogModel).where(AuditLogModel.actor_user_id.in_(created_user_ids))
                )
                await uow.session.execute(
                    delete(WorkspaceModel).where(WorkspaceModel.owner_id.in_(created_user_ids))
                )
            if created_preset_ids:
                await uow.session.execute(
                    delete(SchemaPresetModel).where(SchemaPresetModel.id.in_(created_preset_ids))
                )
            if created_user_ids:
                await uow.session.execute(
                    delete(UserModel).where(UserModel.id.in_(created_user_ids))
                )
            await uow.commit()
