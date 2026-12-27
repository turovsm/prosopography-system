from collections.abc import Callable
from uuid import UUID, uuid4

from app.application.dto.auth import AdminUpdateUserInput, LoginUserInput, RegisterUserInput
from app.domain.entities.identity import AuditLog, User
from app.domain.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
    ValidationError,
)
from app.domain.ports.security import (
    PasswordHasherPort,
    TokenPair,
    TokenProviderPort,
    TokenType,
)
from app.domain.ports.unit_of_work import UnitOfWorkPort
from app.domain.value_objects.common import UserRole


def _normalize_email(raw: str) -> str:
    return raw.strip().lower()


class RegisterUserUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWorkPort],
        password_hasher: PasswordHasherPort,
        password_min_length: int,
    ) -> None:
        self._uow_factory = uow_factory
        self._password_hasher = password_hasher
        self._password_min_length = password_min_length

    async def execute(self, data: RegisterUserInput) -> User:
        email = _normalize_email(data.email)
        full_name = data.full_name.strip()
        if not full_name:
            raise ValidationError("Full name must not be empty", code="invalid_full_name")
        if len(data.password) < self._password_min_length:
            raise ValidationError(
                f"Password must be at least {self._password_min_length} characters",
                code="password_too_short",
            )

        password_hash = await self._password_hasher.hash(data.password)
        async with self._uow_factory() as uow:
            existing = await uow.users.get_by_email(email)
            if existing is not None:
                raise ConflictError("A user with this email already exists", code="email_taken")
            user = await uow.users.add(
                User(
                    id=uuid4(),
                    email=email,
                    password_hash=password_hash,
                    full_name=full_name,
                    role=UserRole.FREE,
                    is_active=True,
                )
            )
            await uow.commit()
            return user


class LoginUserUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWorkPort],
        password_hasher: PasswordHasherPort,
        token_provider: TokenProviderPort,
    ) -> None:
        self._uow_factory = uow_factory
        self._password_hasher = password_hasher
        self._token_provider = token_provider

    async def execute(self, data: LoginUserInput) -> TokenPair:
        email = _normalize_email(data.email)
        async with self._uow_factory() as uow:
            user = await uow.users.get_by_email(email)

        if user is None:
            await self._password_hasher.verify_dummy(data.password)
            raise UnauthorizedError("Invalid email or password", code="invalid_credentials")

        valid = await self._password_hasher.verify(user.password_hash, data.password)
        if not valid:
            raise UnauthorizedError("Invalid email or password", code="invalid_credentials")

        if not user.is_active:
            raise UnauthorizedError("User account is inactive", code="user_inactive")

        return self._token_provider.create_token_pair(user.id)


class RefreshTokenUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWorkPort],
        token_provider: TokenProviderPort,
    ) -> None:
        self._uow_factory = uow_factory
        self._token_provider = token_provider

    async def execute(self, refresh_token: str) -> TokenPair:
        claims = self._token_provider.decode_token(refresh_token, expected_type=TokenType.REFRESH)
        async with self._uow_factory() as uow:
            user = await uow.users.get_by_id(claims.subject)
        if user is None or not user.is_active:
            raise UnauthorizedError("User account is unavailable", code="invalid_token")
        return self._token_provider.create_token_pair(user.id)


class GetCurrentUserUseCase:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWorkPort],
        token_provider: TokenProviderPort,
    ) -> None:
        self._uow_factory = uow_factory
        self._token_provider = token_provider

    async def execute(self, access_token: str) -> User:
        claims = self._token_provider.decode_token(access_token, expected_type=TokenType.ACCESS)
        async with self._uow_factory() as uow:
            user = await uow.users.get_by_id(claims.subject)
        if user is None or not user.is_active:
            raise UnauthorizedError("User account is unavailable", code="invalid_token")
        return user


class ListUsersAdminUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, limit: int = 50, offset: int = 0) -> list[User]:
        async with self._uow_factory() as uow:
            return await uow.users.list_all(limit=limit, offset=offset)


class UpdateUserAdminUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, actor_user_id: UUID, data: AdminUpdateUserInput) -> User:
        new_role = data.role
        new_is_active = data.is_active

        if data.target_user_id == actor_user_id:
            if isinstance(new_role, UserRole) and new_role is not UserRole.ADMIN:
                raise ForbiddenError(
                    "Administrators cannot demote their own account",
                    code="cannot_self_demote",
                )
            if new_is_active is False:
                raise ForbiddenError(
                    "Administrators cannot deactivate their own account",
                    code="cannot_self_deactivate",
                )

        async with self._uow_factory() as uow:
            user = await uow.users.get_by_id_for_update(data.target_user_id)
            if user is None:
                raise NotFoundError("User not found", code="user_not_found")

            changes: dict[str, object] = {}
            if isinstance(new_role, UserRole) and new_role != user.role:
                changes["role"] = {"from": user.role.value, "to": new_role.value}
                user.role = new_role
            if isinstance(new_is_active, bool) and new_is_active != user.is_active:
                changes["is_active"] = {"from": user.is_active, "to": new_is_active}
                user.is_active = new_is_active
            if data.quota_overrides is not None:
                changes["quota_overrides"] = dict(data.quota_overrides)
                user.quota_overrides = dict(data.quota_overrides)

            updated = await uow.users.update(user)
            if changes:
                await uow.audit_logs.add(
                    AuditLog(
                        id=uuid4(),
                        actor_user_id=actor_user_id,
                        action="admin.user_updated",
                        target_type="user",
                        target_id=updated.id,
                        details=changes,
                    )
                )
            await uow.commit()
            return updated


class ListAuditLogsAdminUseCase:
    def __init__(self, uow_factory: Callable[[], UnitOfWorkPort]) -> None:
        self._uow_factory = uow_factory

    async def execute(self, *, limit: int = 100, offset: int = 0) -> list[AuditLog]:
        async with self._uow_factory() as uow:
            return await uow.audit_logs.list_recent(limit=limit, offset=offset)
