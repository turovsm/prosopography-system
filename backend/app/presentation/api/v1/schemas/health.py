from typing import Literal

from pydantic import BaseModel

from app.domain.ports.health import HealthStatus


class ComponentHealthSchema(BaseModel):
    status: HealthStatus
    detail: str | None = None


class HealthResponseSchema(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    components: dict[str, ComponentHealthSchema]
