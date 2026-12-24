from dataclasses import dataclass
from typing import Literal

from app.domain.ports.health import ComponentHealth


@dataclass(frozen=True, slots=True)
class SystemHealthDTO:
    status: Literal["ok", "degraded"]
    version: str
    components: tuple[ComponentHealth, ...]
