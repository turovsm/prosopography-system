from types import TracebackType
from typing import Self

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.ports.repositories import (
    AuditLogRepositoryPort,
    DocumentRepositoryPort,
    EntityResolutionRepositoryPort,
    ProsopographyRepositoryPort,
    SchemaPresetRepositoryPort,
    UserRepositoryPort,
    WorkspaceRepositoryPort,
)
from app.infrastructure.db.repositories.corpus import SqlAlchemyDocumentRepository
from app.infrastructure.db.repositories.er import SqlAlchemyEntityResolutionRepository
from app.infrastructure.db.repositories.identity import (
    SqlAlchemyAuditLogRepository,
    SqlAlchemySchemaPresetRepository,
    SqlAlchemyUserRepository,
    SqlAlchemyWorkspaceRepository,
)
from app.infrastructure.db.repositories.prosopography import SqlAlchemyProsopographyRepository


class SqlAlchemyUnitOfWork:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker
        self._session: AsyncSession | None = None
        self._users: SqlAlchemyUserRepository | None = None
        self._workspaces: SqlAlchemyWorkspaceRepository | None = None
        self._presets: SqlAlchemySchemaPresetRepository | None = None
        self._audit_logs: SqlAlchemyAuditLogRepository | None = None
        self._documents: SqlAlchemyDocumentRepository | None = None
        self._prosopography: SqlAlchemyProsopographyRepository | None = None
        self._er: SqlAlchemyEntityResolutionRepository | None = None

    @property
    def session(self) -> AsyncSession:
        if self._session is None:
            raise RuntimeError("UnitOfWork session is not active; use 'async with uow:'")
        return self._session

    @property
    def users(self) -> UserRepositoryPort:
        if self._users is None:
            raise RuntimeError("UnitOfWork is not active; use 'async with uow:'")
        return self._users

    @property
    def workspaces(self) -> WorkspaceRepositoryPort:
        if self._workspaces is None:
            raise RuntimeError("UnitOfWork is not active; use 'async with uow:'")
        return self._workspaces

    @property
    def presets(self) -> SchemaPresetRepositoryPort:
        if self._presets is None:
            raise RuntimeError("UnitOfWork is not active; use 'async with uow:'")
        return self._presets

    @property
    def audit_logs(self) -> AuditLogRepositoryPort:
        if self._audit_logs is None:
            raise RuntimeError("UnitOfWork is not active; use 'async with uow:'")
        return self._audit_logs

    @property
    def documents(self) -> DocumentRepositoryPort:
        if self._documents is None:
            raise RuntimeError("UnitOfWork is not active; use 'async with uow:'")
        return self._documents

    @property
    def prosopography(self) -> ProsopographyRepositoryPort:
        if self._prosopography is None:
            raise RuntimeError("UnitOfWork is not active; use 'async with uow:'")
        return self._prosopography

    @property
    def er(self) -> EntityResolutionRepositoryPort:
        if self._er is None:
            raise RuntimeError("UnitOfWork is not active; use 'async with uow:'")
        return self._er

    async def __aenter__(self) -> Self:
        session = self._sessionmaker()
        self._session = session
        self._users = SqlAlchemyUserRepository(session)
        self._workspaces = SqlAlchemyWorkspaceRepository(session)
        self._presets = SqlAlchemySchemaPresetRepository(session)
        self._audit_logs = SqlAlchemyAuditLogRepository(session)
        self._documents = SqlAlchemyDocumentRepository(session)
        self._prosopography = SqlAlchemyProsopographyRepository(session)
        self._er = SqlAlchemyEntityResolutionRepository(session)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if self._session is None:
            return
        try:
            if exc_type is not None:
                await self._session.rollback()
        finally:
            await self._session.close()
            self._session = None
            self._users = None
            self._workspaces = None
            self._presets = None
            self._audit_logs = None
            self._documents = None
            self._prosopography = None
            self._er = None

    async def commit(self) -> None:
        await self.session.commit()

    async def rollback(self) -> None:
        await self.session.rollback()
