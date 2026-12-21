from app.application.use_cases.health import HealthCheckUseCase
from app.core.config import Settings
from app.domain.ports.health import HealthProbePort
from app.infrastructure.cache.redis import RedisClientManager, RedisHealthProbe
from app.infrastructure.db.health import PostgresHealthProbe
from app.infrastructure.db.session import DatabaseSessionManager
from app.integrations.cpp_core.health import CppCoreHealthProbe


class AppContainer:
    """Application composition root wiring infrastructure and integrations into use cases."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db_manager = DatabaseSessionManager(settings.db)
        self.redis_manager = RedisClientManager(settings.redis)
        self._health_probes: tuple[HealthProbePort, ...] = (
            PostgresHealthProbe(self.db_manager, settings.db),
            RedisHealthProbe(self.redis_manager, settings.redis),
            CppCoreHealthProbe(),
        )

    async def startup(self) -> None:
        self.db_manager.init()
        self.redis_manager.init()

    async def shutdown(self) -> None:
        await self.redis_manager.close()
        await self.db_manager.close()

    def build_health_check_use_case(self) -> HealthCheckUseCase:
        return HealthCheckUseCase(
            probes=self._health_probes,
            app_version=self.settings.app.version,
        )
