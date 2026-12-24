from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID


class TokenType(StrEnum):
    ACCESS = "access"
    REFRESH = "refresh"


@dataclass(frozen=True, slots=True)
class TokenClaims:
    subject: UUID
    token_type: TokenType
    jti: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class TokenPair:
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in_seconds: int = 0


class PasswordHasherPort(Protocol):
    async def hash(self, plain_password: str) -> str: ...

    async def verify(self, password_hash: str, plain_password: str) -> bool: ...

    async def verify_dummy(self, plain_password: str) -> None: ...


class TokenProviderPort(Protocol):
    def create_token_pair(self, user_id: UUID) -> TokenPair: ...

    def decode_token(self, token: str, *, expected_type: TokenType) -> TokenClaims: ...
