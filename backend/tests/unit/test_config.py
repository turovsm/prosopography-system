import pytest
from pydantic import ValidationError

from app.core.config import EntityResolutionSettings, IngestionSettings, Settings

_TEST_JWT_SECRET = "test-only-jwt-secret-key-at-least-32-bytes-long"


def _load_settings() -> Settings:
    # noinspection PyArgumentList
    return Settings(_env_file=None)


def test_nested_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SECURITY__JWT_SECRET_KEY", _TEST_JWT_SECRET)
    monkeypatch.setenv("SERVER__PORT", "9123")
    monkeypatch.setenv("DB__USER", "custom_user")
    monkeypatch.setenv("DB__PASSWORD", "p@ss:word/1")
    monkeypatch.setenv("DB__HOST", "db.internal")
    monkeypatch.setenv("DB__PORT", "5433")
    monkeypatch.setenv("DB__NAME", "custom_db")
    monkeypatch.setenv("REDIS__PASSWORD", "r@dis")
    monkeypatch.setenv("CPP__MAX_WORKERS", "8")

    settings = _load_settings()

    assert settings.server.port == 9123
    assert (
        settings.db.url
        == "postgresql+asyncpg://custom_user:p%40ss%3Aword%2F1@db.internal:5433/custom_db"
    )
    assert settings.redis.url == "redis://:r%40dis@localhost:6379/0"
    assert settings.cpp.max_workers == 8


def test_config_invariants_reject_invalid_values() -> None:
    with pytest.raises(ValidationError):
        EntityResolutionSettings(hitl_threshold=0.95, auto_merge_threshold=0.90)

    with pytest.raises(ValidationError):
        EntityResolutionSettings(weight_name=1e-15, weight_date=1e10, weight_context=0.0)

    with pytest.raises(ValidationError):
        IngestionSettings(chunk_size_chars=500, chunk_overlap_chars=500)


def test_empty_database_password_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SECURITY__JWT_SECRET_KEY", _TEST_JWT_SECRET)
    monkeypatch.setenv("DB__PASSWORD", "")
    with pytest.raises(ValidationError):
        _load_settings()


def test_connection_urls_preserve_spaces_and_bracket_ipv6(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SECURITY__JWT_SECRET_KEY", _TEST_JWT_SECRET)
    monkeypatch.setenv("DB__USER", "user name")
    monkeypatch.setenv("DB__PASSWORD", "pass word")
    monkeypatch.setenv("DB__HOST", "::1")
    monkeypatch.setenv("DB__NAME", "my db?v=1")
    monkeypatch.setenv("REDIS__PASSWORD", "redis pass")
    monkeypatch.setenv("REDIS__HOST", "::1")

    settings = _load_settings()

    assert (
        settings.db.url == "postgresql+asyncpg://user%20name:pass%20word@[::1]:5432/my%20db%3Fv%3D1"
    )
    assert settings.redis.url == "redis://:redis%20pass@[::1]:6379/0"

    # Already-bracketed IPv6 literal is not double-bracketed
    monkeypatch.setenv("DB__HOST", "[::1]")
    bracketed = _load_settings()
    assert (
        bracketed.db.url
        == "postgresql+asyncpg://user%20name:pass%20word@[::1]:5432/my%20db%3Fv%3D1"
    )


def test_missing_or_placeholder_jwt_secret_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SECURITY__JWT_SECRET_KEY", raising=False)
    with pytest.raises(ValidationError):
        _load_settings()

    monkeypatch.setenv(
        "SECURITY__JWT_SECRET_KEY",
        "replace-with-secure-random-key-at-least-32-chars",
    )
    with pytest.raises(ValidationError):
        _load_settings()
