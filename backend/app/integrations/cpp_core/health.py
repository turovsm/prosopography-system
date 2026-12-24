import prosopo_core

from app.domain.ports.health import ComponentHealth, HealthStatus


class CppCoreHealthProbe:
    @property
    def name(self) -> str:
        return "cpp_core"

    async def check(self) -> ComponentHealth:
        try:
            normalized = prosopo_core.normalize_historical_ru("Петръ")
            if normalized != "петр":
                return ComponentHealth(
                    name=self.name,
                    status=HealthStatus.ERROR,
                    detail="unexpected_normalization_output",
                )
            return ComponentHealth(name=self.name, status=HealthStatus.OK)
        except Exception as exc:
            return ComponentHealth(
                name=self.name,
                status=HealthStatus.ERROR,
                detail=type(exc).__name__,
            )
