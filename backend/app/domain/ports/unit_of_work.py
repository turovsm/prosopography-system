from types import TracebackType
from typing import Protocol, Self

from app.domain.ports.repositories import (
    AuditLogRepositoryPort,
    DocumentRepositoryPort,
    EntityResolutionRepositoryPort,
    ProsopographyRepositoryPort,
    SchemaPresetRepositoryPort,
    UserRepositoryPort,
    WorkspaceRepositoryPort,
)


class UnitOfWorkPort(Protocol):
    @property
    def users(self) -> UserRepositoryPort: ...

    @property
    def workspaces(self) -> WorkspaceRepositoryPort: ...

    @property
    def presets(self) -> SchemaPresetRepositoryPort: ...

    @property
    def audit_logs(self) -> AuditLogRepositoryPort: ...

    @property
    def documents(self) -> DocumentRepositoryPort: ...

    @property
    def prosopography(self) -> ProsopographyRepositoryPort: ...

    @property
    def er(self) -> EntityResolutionRepositoryPort: ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None: ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...
