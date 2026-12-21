from typing import Annotated

from fastapi import Depends, Request

from app.application.use_cases.health import HealthCheckUseCase
from app.core.container import AppContainer


def get_container(request: Request) -> AppContainer:
    container: AppContainer = request.app.state.container
    return container


def get_health_check_use_case(
    container: Annotated[AppContainer, Depends(get_container)],
) -> HealthCheckUseCase:
    return container.build_health_check_use_case()
