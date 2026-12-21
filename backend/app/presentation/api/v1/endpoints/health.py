from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.application.use_cases.health import HealthCheckUseCase
from app.presentation.api.dependencies import get_health_check_use_case
from app.presentation.api.v1.schemas.health import ComponentHealthSchema, HealthResponseSchema

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponseSchema)
async def health_check(
    response: Response,
    use_case: Annotated[HealthCheckUseCase, Depends(get_health_check_use_case)],
) -> HealthResponseSchema:
    result = await use_case.execute()
    if result.status != "ok":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return HealthResponseSchema(
        status=result.status,
        version=result.version,
        components={
            comp.name: ComponentHealthSchema(status=comp.status, detail=comp.detail)
            for comp in result.components
        },
    )
