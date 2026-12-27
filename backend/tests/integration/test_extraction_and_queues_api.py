from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, update

from app.core.config import get_settings
from app.core.container import AppContainer
from app.domain.ports.messaging import QueueSnapshot
from app.domain.value_objects.common import UserRole
from app.infrastructure.db.models import UserModel, WorkspaceModel
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.main import create_app


class _RecordingTaskQueue:
    def __init__(self) -> None:
        self.enqueued: list[tuple[UUID, UUID, bool, bool]] = []

    async def enqueue_document_extraction(
        self,
        *,
        workspace_id: UUID,
        document_id: UUID,
        actor_user_id: UUID,
        priority: bool,
        reprocess: bool = False,
    ) -> tuple[str, str]:
        _ = actor_user_id
        self.enqueued.append((workspace_id, document_id, priority, reprocess))
        queue_name = "ai_priority" if priority else "ai_standard"
        return f"task-{len(self.enqueued)}", queue_name

    async def get_queue_snapshots(self) -> list[QueueSnapshot]:
        return [
            QueueSnapshot(
                queue_name="ai_priority",
                pending_count=1,
                active_workers=1,
                active_tasks=0,
            ),
            QueueSnapshot(
                queue_name="ai_standard",
                pending_count=3,
                active_workers=1,
                active_tasks=1,
            ),
        ]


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
async def test_extract_priority_routing_tabular_import_and_admin_queues(
    live_container: AppContainer,
) -> None:
    recorder = _RecordingTaskQueue()
    live_container.task_queue = recorder
    app = create_app(settings=live_container.settings, container=live_container)

    suffix = uuid4().hex[:8]
    free_email = f"queue-free-{suffix}@example.com"
    admin_email = f"queue-admin-{suffix}@example.com"
    created_user_ids: list[UUID] = []

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for email, name in ((free_email, "Бесплатный"), (admin_email, "Админ")):
                reg = await client.post(
                    "/api/v1/auth/register",
                    json={"email": email, "password": "SecurePassword!1825", "full_name": name},
                )
                assert reg.status_code == 201
                created_user_ids.append(UUID(reg.json()["id"]))

            _free_user_id, admin_user_id = created_user_ids

            async with SqlAlchemyUnitOfWork(live_container.db_manager.sessionmaker) as uow:
                await uow.session.execute(
                    update(UserModel)
                    .where(UserModel.id == admin_user_id)
                    .values(role=UserRole.ADMIN)
                )
                await uow.commit()

            async def _headers(email: str) -> dict[str, str]:
                resp = await client.post(
                    "/api/v1/auth/login",
                    json={"email": email, "password": "SecurePassword!1825"},
                )
                return {"Authorization": f"Bearer {resp.json()['access_token']}"}

            free_headers = await _headers(free_email)
            admin_headers = await _headers(admin_email)

            ws_resp = await client.post(
                "/api/v1/workspaces",
                headers=free_headers,
                json={"slug": f"ws-q-{suffix}", "name": "Очереди 1825"},
            )
            assert ws_resp.status_code == 201
            ws_id = ws_resp.json()["id"]

            # 1. Upload document and trigger extraction as FREE user -> ai_standard
            up = await client.post(
                f"/api/v1/workspaces/{ws_id}/documents",
                headers=free_headers,
                files={
                    "file": (
                        "bio.txt",
                        "Волконский С. Г. (1788–1865) — генерал-майор.".encode(),
                        "text/plain",
                    )
                },
            )
            assert up.status_code == 201
            doc_id = up.json()["id"]

            enq_free = await client.post(
                f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/extract",
                headers=free_headers,
            )
            assert enq_free.status_code == 202
            assert enq_free.json()["queue_name"] == "ai_standard"
            assert enq_free.json()["status"] == "pending"

            # 2. Trigger reprocess as ADMIN -> ai_priority
            enq_admin = await client.post(
                f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/extract",
                headers=admin_headers,
                json={"reprocess": True},
            )
            assert enq_admin.status_code == 202
            assert enq_admin.json()["queue_name"] == "ai_priority"
            assert recorder.enqueued[-1][2] is True
            assert recorder.enqueued[-1][3] is True

            # 3. Deterministic tabular CSV import endpoint -> 201
            csv_bytes = "ФИО,год_рождения,полк\nПестель Павел Иванович,1793,Вятский полк\n".encode()
            tab = await client.post(
                f"/api/v1/workspaces/{ws_id}/documents/import-tabular",
                headers=free_headers,
                files={"file": ("roster.csv", csv_bytes, "text/csv")},
                data={"title": "Список полка"},
            )
            assert tab.status_code == 201
            tab_body = tab.json()
            assert tab_body["tabular_row_count"] == 1
            assert tab_body["extraction"]["persons_created"] == 1
            assert tab_body["extraction"]["provenance_spans_created"] == 1

            # 4. /admin/queues requires admin role
            assert (
                await client.get("/api/v1/admin/queues", headers=free_headers)
            ).status_code == 403
            queues_resp = await client.get("/api/v1/admin/queues", headers=admin_headers)
            assert queues_resp.status_code == 200
            queues = queues_resp.json()
            assert [q["queue_name"] for q in queues] == ["ai_priority", "ai_standard"]
            assert queues[0]["pending_count"] == 1
    finally:
        async with SqlAlchemyUnitOfWork(live_container.db_manager.sessionmaker) as uow:
            if created_user_ids:
                await uow.session.execute(
                    delete(WorkspaceModel).where(WorkspaceModel.owner_id.in_(created_user_ids))
                )
                await uow.session.execute(
                    delete(UserModel).where(UserModel.id.in_(created_user_ids))
                )
            await uow.commit()
