import asyncio

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import DatabaseSettings
from app.domain.ports.health import ComponentHealth, HealthStatus
from app.infrastructure.db.session import DatabaseSessionManager


class PostgresHealthProbe:
    def __init__(self, db_manager: DatabaseSessionManager, settings: DatabaseSettings) -> None:
        self._db_manager = db_manager
        self._timeout = settings.healthcheck_timeout_seconds

    @property
    def name(self) -> str:
        return "postgres"

    async def check(self) -> ComponentHealth:
        try:
            await asyncio.wait_for(self._ping(), timeout=self._timeout)
            return ComponentHealth(name=self.name, status=HealthStatus.OK)
        except (TimeoutError, SQLAlchemyError, OSError, RuntimeError) as exc:
            return ComponentHealth(
                name=self.name,
                status=HealthStatus.ERROR,
                detail=type(exc).__name__,
            )

    async def _ping(self) -> None:
        async with self._db_manager.sessionmaker() as session:
            await session.execute(text("SELECT 1"))
