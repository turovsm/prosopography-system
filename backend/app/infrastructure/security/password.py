import asyncio

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import SecuritySettings


class Argon2PasswordHasher:
    """Async-safe Argon2id password hasher parameterized from SecuritySettings."""

    def __init__(self, settings: SecuritySettings) -> None:
        self._hasher = PasswordHasher(
            time_cost=settings.argon2_time_cost,
            memory_cost=settings.argon2_memory_cost_kib,
            parallelism=settings.argon2_parallelism,
            type=Type.ID,
        )
        # Precomputed dummy hash to equalize timing when a login email does not exist.
        self._dummy_hash = self._hasher.hash("dummy-timing-equalization-secret")

    async def hash(self, plain_password: str) -> str:
        return await asyncio.to_thread(self._hasher.hash, plain_password)

    async def verify(self, password_hash: str, plain_password: str) -> bool:
        return await asyncio.to_thread(self._verify_sync, password_hash, plain_password)

    async def verify_dummy(self, plain_password: str) -> None:
        await asyncio.to_thread(self._verify_sync, self._dummy_hash, plain_password)

    def _verify_sync(self, password_hash: str, plain_password: str) -> bool:
        try:
            return bool(self._hasher.verify(password_hash, plain_password))
        except (VerifyMismatchError, InvalidHashError, VerificationError):
            return False
