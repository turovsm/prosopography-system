import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.application.use_cases.health import HealthCheckUseCase
from app.core.config import SecuritySettings, Settings
from app.core.container import AppContainer
from app.domain.exceptions import NotFoundError
from app.domain.ports.health import ComponentHealth, HealthProbePort, HealthStatus
from app.integrations.cpp_core.health import CppCoreHealthProbe
from app.main import create_app


def _test_settings() -> Settings:
    # noinspection PyArgumentList
    return Settings(
        _env_file=None,
        security=SecuritySettings(
            jwt_secret_key=SecretStr("health-test-jwt-secret-key-at-least-32-bytes")
        ),
    )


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


class _StubContainer(AppContainer):
    def __init__(self, settings: Settings, probes: tuple[HealthProbePort, ...]) -> None:
        super().__init__(settings)
        self._custom_probes = probes

    def build_health_check_use_case(self) -> HealthCheckUseCase:
        return HealthCheckUseCase(
            probes=self._custom_probes,
            app_version=self.settings.app.version,
        )


@pytest.mark.asyncio
async def test_health_endpoint_returns_200_with_real_cpp_probe() -> None:
    settings = _test_settings()
    container = _StubContainer(
        settings,
        probes=(
            _StaticProbe("postgres", HealthStatus.OK),
            _StaticProbe("redis", HealthStatus.OK),
            CppCoreHealthProbe(),
        ),
    )
    app = create_app(settings=settings, container=container)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/v1/health")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["components"]["postgres"]["status"] == "ok"
    assert body["components"]["redis"]["status"] == "ok"
    assert body["components"]["cpp_core"]["status"] == "ok"


@pytest.mark.asyncio
async def test_health_endpoint_returns_503_when_degraded() -> None:
    settings = _test_settings()
    container = _StubContainer(
        settings,
        probes=(
            _StaticProbe("postgres", HealthStatus.ERROR, detail="OperationalError"),
            _StaticProbe("redis", HealthStatus.OK),
            CppCoreHealthProbe(),
        ),
    )
    app = create_app(settings=settings, container=container)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/v1/health")

    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["components"]["postgres"]["status"] == "error"
    assert body["components"]["cpp_core"]["status"] == "ok"


@pytest.mark.asyncio
async def test_domain_exception_handler_maps_to_http_status() -> None:
    settings = _test_settings()
    container = _StubContainer(settings, probes=())
    app = create_app(settings=settings, container=container)

    @app.get("/api/v1/_test_not_found")
    async def _raise_not_found() -> None:
        raise NotFoundError("Person 42 not found", code="person_not_found")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/v1/_test_not_found")

    assert resp.status_code == 404
    assert resp.json() == {"error": {"code": "person_not_found", "message": "Person 42 not found"}}
