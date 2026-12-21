from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class HealthStatus(StrEnum):
    OK = "ok"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class ComponentHealth:
    name: str
    status: HealthStatus
    detail: str | None = None


class HealthProbePort(Protocol):
    @property
    def name(self) -> str: ...

    async def check(self) -> ComponentHealth: ...
