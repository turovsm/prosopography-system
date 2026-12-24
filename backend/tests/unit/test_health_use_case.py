import pytest

from app.application.use_cases.health import HealthCheckUseCase
from app.domain.ports.health import ComponentHealth, HealthStatus


class _StaticProbe:
    def __init__(self, name: str, status: HealthStatus, detail: str | None = None) -> None:
        self._name = name
        self._status = status
        self._detail = detail

    @property
    def name(self) -> str:
        return self._name

    async def check(self) -> ComponentHealth:
        return ComponentHealth(name=self._name, status=self._status, detail=self._detail)


class _ExplodingProbe:
    @property
    def name(self) -> str:
        return "broken"

    async def check(self) -> ComponentHealth:
        raise RuntimeError("boom")


@pytest.mark.asyncio
async def test_health_use_case_reports_ok_when_all_probes_pass() -> None:
    use_case = HealthCheckUseCase(
        probes=[
            _StaticProbe("postgres", HealthStatus.OK),
            _StaticProbe("redis", HealthStatus.OK),
            _StaticProbe("cpp_core", HealthStatus.OK),
        ],
        app_version="0.1.0",
    )

    result = await use_case.execute()

    assert result.status == "ok"
    assert result.version == "0.1.0"
    assert len(result.components) == 3
    assert all(comp.status is HealthStatus.OK for comp in result.components)


@pytest.mark.asyncio
async def test_health_use_case_degrades_on_error_or_exception() -> None:
    use_case = HealthCheckUseCase(
        probes=[
            _StaticProbe("postgres", HealthStatus.OK),
            _StaticProbe("redis", HealthStatus.ERROR, detail="ConnectionError"),
            _ExplodingProbe(),
        ],
        app_version="0.1.0",
    )

    result = await use_case.execute()

    assert result.status == "degraded"
    by_name = {comp.name: comp for comp in result.components}
    assert by_name["postgres"].status is HealthStatus.OK
    assert by_name["redis"].status is HealthStatus.ERROR
    assert by_name["broken"].status is HealthStatus.ERROR
    assert by_name["broken"].detail == "boom"
