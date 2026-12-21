import asyncio

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import RedisSettings
from app.domain.ports.health import ComponentHealth, HealthStatus


class RedisClientManager:
    def __init__(self, settings: RedisSettings) -> None:
        self._settings = settings
        self._client: Redis | None = None

    def init(self) -> None:
        if self._client is not None:
            return
        self._client = Redis.from_url(
            self._settings.url,
            socket_timeout=self._settings.socket_timeout_seconds,
            socket_connect_timeout=self._settings.socket_connect_timeout_seconds,
            decode_responses=True,
        )

    async def close(self) -> None:
        if self._client is None:
            return
        await self._client.aclose()
        self._client = None

    @property
    def client(self) -> Redis:
        if self._client is None:
            raise RuntimeError("RedisClientManager is not initialized")
        return self._client


class RedisHealthProbe:
    def __init__(self, redis_manager: RedisClientManager, settings: RedisSettings) -> None:
        self._redis_manager = redis_manager
        self._timeout = settings.healthcheck_timeout_seconds

    @property
    def name(self) -> str:
        return "redis"

    async def check(self) -> ComponentHealth:
        try:
            pong = await asyncio.wait_for(
                self._redis_manager.client.ping(),
                timeout=self._timeout,
            )
            if not pong:
                return ComponentHealth(
                    name=self.name,
                    status=HealthStatus.ERROR,
                    detail="empty_pong",
                )
            return ComponentHealth(name=self.name, status=HealthStatus.OK)
        except (TimeoutError, RedisError, OSError, RuntimeError) as exc:
            return ComponentHealth(
                name=self.name,
                status=HealthStatus.ERROR,
                detail=type(exc).__name__,
            )
