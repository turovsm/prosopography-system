from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.application.dto.auth import LoginUserInput, RegisterUserInput
from app.core.container import AppContainer
from app.domain.entities.identity import User
from app.presentation.api.dependencies import get_container, get_current_user
from app.presentation.api.v1.schemas.auth import (
    LoginRequestSchema,
    RefreshRequestSchema,
    RegisterRequestSchema,
    TokenPairResponseSchema,
    UserResponseSchema,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def to_user_schema(user: User) -> UserResponseSchema:
    return UserResponseSchema(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        is_active=user.is_active,
        quota_overrides=user.quota_overrides,
        created_at=user.created_at,
    )


@router.post("/register", response_model=UserResponseSchema, status_code=status.HTTP_201_CREATED)
async def register(
    body: RegisterRequestSchema,
    container: Annotated[AppContainer, Depends(get_container)],
) -> UserResponseSchema:
    use_case = container.build_register_user_use_case()
    user = await use_case.execute(
        RegisterUserInput(
            email=str(body.email),
            password=body.password,
            full_name=body.full_name,
        )
    )
    return to_user_schema(user)


@router.post("/login", response_model=TokenPairResponseSchema)
async def login(
    body: LoginRequestSchema,
    container: Annotated[AppContainer, Depends(get_container)],
) -> TokenPairResponseSchema:
    use_case = container.build_login_user_use_case()
    tokens = await use_case.execute(LoginUserInput(email=str(body.email), password=body.password))
    return TokenPairResponseSchema(
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        token_type=tokens.token_type,
        expires_in_seconds=tokens.expires_in_seconds,
    )


@router.post("/refresh", response_model=TokenPairResponseSchema)
async def refresh_tokens(
    body: RefreshRequestSchema,
    container: Annotated[AppContainer, Depends(get_container)],
) -> TokenPairResponseSchema:
    use_case = container.build_refresh_token_use_case()
    tokens = await use_case.execute(body.refresh_token)
    return TokenPairResponseSchema(
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        token_type=tokens.token_type,
        expires_in_seconds=tokens.expires_in_seconds,
    )


@router.get("/me", response_model=UserResponseSchema)
async def read_current_user(
    current_user: Annotated[User, Depends(get_current_user)],
) -> UserResponseSchema:
    return to_user_schema(current_user)
