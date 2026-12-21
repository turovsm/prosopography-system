import asyncio
from collections.abc import Sequence

from app.application.dto.health import SystemHealthDTO
from app.domain.ports.health import ComponentHealth, HealthProbePort, HealthStatus


class HealthCheckUseCase:
    def __init__(self, probes: Sequence[HealthProbePort], app_version: str) -> None:
        self._probes = tuple(probes)
        self._app_version = app_version

    async def execute(self) -> SystemHealthDTO:
        results = await asyncio.gather(*(self._run_probe(probe) for probe in self._probes))
        all_ok = all(item.status is HealthStatus.OK for item in results)
        return SystemHealthDTO(
            status="ok" if all_ok else "degraded",
            version=self._app_version,
            components=tuple(results),
        )

    @staticmethod
    async def _run_probe(probe: HealthProbePort) -> ComponentHealth:
        try:
            return await probe.check()
        except Exception as exc:
            return ComponentHealth(
                name=probe.name,
                status=HealthStatus.ERROR,
                detail=str(exc),
            )
