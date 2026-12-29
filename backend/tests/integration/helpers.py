from collections.abc import Sequence
from uuid import UUID

from httpx import AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.infrastructure.db.models import UserModel, WorkspaceModel
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork


async def login_auth_headers(
    client: AsyncClient,
    *,
    user_email: str,
    password: str = "SecurePassword!1825",
) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": user_email, "password": password},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def cleanup_workspace_and_user(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    workspace_id: UUID,
    user_id: UUID,
) -> None:
    async with SqlAlchemyUnitOfWork(sessionmaker) as uow:
        await uow.session.execute(delete(WorkspaceModel).where(WorkspaceModel.id == workspace_id))
        await uow.session.execute(delete(UserModel).where(UserModel.id == user_id))
        await uow.commit()


async def cleanup_users_and_workspaces(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    user_ids: Sequence[UUID],
) -> None:
    if not user_ids:
        return
    async with SqlAlchemyUnitOfWork(sessionmaker) as uow:
        await uow.session.execute(
            delete(WorkspaceModel).where(WorkspaceModel.owner_id.in_(user_ids))
        )
        await uow.session.execute(delete(UserModel).where(UserModel.id.in_(user_ids)))
        await uow.commit()
