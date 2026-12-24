from uuid import uuid4

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import SecuritySettings
from app.domain.exceptions import UnauthorizedError
from app.domain.ports.security import TokenType
from app.infrastructure.security.jwt import JwtTokenProvider
from app.infrastructure.security.password import Argon2PasswordHasher


def _test_security_settings() -> SecuritySettings:
    return SecuritySettings(
        jwt_secret_key=SecretStr("unit-test-secret-key-at-least-32-bytes-long"),
        argon2_time_cost=1,
        argon2_memory_cost_kib=8192,
        argon2_parallelism=1,
    )


def test_short_jwt_secret_is_rejected() -> None:
    with pytest.raises(ValidationError):
        SecuritySettings(jwt_secret_key=SecretStr("too-short"))


@pytest.mark.asyncio
async def test_argon2_hash_verify_and_corrupted_hash() -> None:
    hasher = Argon2PasswordHasher(_test_security_settings())
    hashed = await hasher.hash("StrongPassphrase!1825")

    assert hashed.startswith("$argon2id$")
    assert await hasher.verify(hashed, "StrongPassphrase!1825") is True
    assert await hasher.verify(hashed, "wrong-password") is False
    assert await hasher.verify("not-a-valid-argon2-hash", "anything") is False
    await hasher.verify_dummy("any-password")


def test_jwt_issue_decode_and_type_isolation() -> None:
    provider = JwtTokenProvider(_test_security_settings())
    user_id = uuid4()

    pair = provider.create_token_pair(user_id)
    access_claims = provider.decode_token(pair.access_token, expected_type=TokenType.ACCESS)
    refresh_claims = provider.decode_token(pair.refresh_token, expected_type=TokenType.REFRESH)

    assert access_claims.subject == user_id
    assert refresh_claims.subject == user_id
    assert access_claims.jti != refresh_claims.jti

    with pytest.raises(UnauthorizedError):
        provider.decode_token(pair.refresh_token, expected_type=TokenType.ACCESS)
    with pytest.raises(UnauthorizedError):
        provider.decode_token(pair.access_token, expected_type=TokenType.REFRESH)

    other_settings = _test_security_settings().model_copy(
        update={"jwt_secret_key": SecretStr("another-secret-key-at-least-32-bytes-long")}
    )
    other_provider = JwtTokenProvider(other_settings)
    with pytest.raises(UnauthorizedError):
        other_provider.decode_token(pair.access_token, expected_type=TokenType.ACCESS)
