from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.core.config import get_settings
from app.core.container import AppContainer
from app.infrastructure.db.models import UserModel, WorkspaceModel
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
async def test_document_upload_chunking_dedup_isolation_and_delete(
    live_container: AppContainer,
) -> None:
    app = create_app(settings=live_container.settings, container=live_container)
    suffix = uuid4().hex[:8]
    owner_email = f"doc-owner-{suffix}@example.com"
    outsider_email = f"doc-outsider-{suffix}@example.com"
    created_user_ids: list[UUID] = []

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for email, name in ((owner_email, "Владелец"), (outsider_email, "Чужой")):
                reg = await client.post(
                    "/api/v1/auth/register",
                    json={"email": email, "password": "SecurePassword!1825", "full_name": name},
                )
                assert reg.status_code == 201
                created_user_ids.append(UUID(reg.json()["id"]))

            async def _headers(email: str) -> dict[str, str]:
                resp = await client.post(
                    "/api/v1/auth/login",
                    json={"email": email, "password": "SecurePassword!1825"},
                )
                return {"Authorization": f"Bearer {resp.json()['access_token']}"}

            owner_headers = await _headers(owner_email)
            outsider_headers = await _headers(outsider_email)

            ws_resp = await client.post(
                "/api/v1/workspaces",
                headers=owner_headers,
                json={"slug": f"ws-{suffix}", "name": "Архив 1825"},
            )
            assert ws_resp.status_code == 201
            ws_id = ws_resp.json()["id"]

            sample_text = (
                "Волконский С. Г. (1788–1865) — генерал-майор.\n\n"
                "Трубецкой С. П. (1790–1860) — полковник.\n\n"
                "Пестель П. И. (1793–1826) — полковник Вятского полка."
            ).encode()

            # 1. Upload TXT with auto chunking
            up = await client.post(
                f"/api/v1/workspaces/{ws_id}/documents",
                headers=owner_headers,
                files={"file": ("decembrists.txt", sample_text, "text/plain")},
                data={"title": "Алфавит Боровкова", "publication_year": "1827"},
            )
            assert up.status_code == 201
            body = up.json()
            doc_id = body["id"]
            assert body["status"] == "chunked"
            assert body["resolved_chunking_strategy"] == "paragraph"
            assert body["chunk_count"] >= 1

            # 2. Duplicate upload in same workspace -> 409
            dup = await client.post(
                f"/api/v1/workspaces/{ws_id}/documents",
                headers=owner_headers,
                files={"file": ("copy.txt", sample_text, "text/plain")},
            )
            assert dup.status_code == 409

            # 3. Detail returns chunks with exact offsets
            detail = await client.get(
                f"/api/v1/workspaces/{ws_id}/documents/{doc_id}",
                headers=owner_headers,
            )
            assert detail.status_code == 200
            detail_json = detail.json()
            raw = detail_json["raw_text"]
            for chunk in detail_json["chunks"]:
                assert raw[chunk["char_start"] : chunk["char_end"]] == chunk["text"]

            # 4. Cross-workspace isolation -> 403
            forbidden = await client.get(
                f"/api/v1/workspaces/{ws_id}/documents/{doc_id}",
                headers=outsider_headers,
            )
            assert forbidden.status_code == 403

            # 5. Delete cascades cleanly
            deleted = await client.delete(
                f"/api/v1/workspaces/{ws_id}/documents/{doc_id}",
                headers=owner_headers,
            )
            assert deleted.status_code == 204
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
