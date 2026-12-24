from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import jwt

from app.core.config import SecuritySettings
from app.domain.exceptions import UnauthorizedError
from app.domain.ports.security import TokenClaims, TokenPair, TokenType


class JwtTokenProvider:
    def __init__(self, settings: SecuritySettings) -> None:
        self._secret = settings.jwt_secret_key.get_secret_value()
        self._algorithm = settings.jwt_algorithm
        self._issuer = settings.jwt_issuer
        self._audience = settings.jwt_audience
        self._access_ttl = timedelta(minutes=settings.access_token_expire_minutes)
        self._refresh_ttl = timedelta(minutes=settings.refresh_token_expire_minutes)

    def create_token_pair(self, user_id: UUID) -> TokenPair:
        now = datetime.now(UTC)
        access_token = self._encode(user_id, TokenType.ACCESS, now, now + self._access_ttl)
        refresh_token = self._encode(user_id, TokenType.REFRESH, now, now + self._refresh_ttl)
        return TokenPair(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in_seconds=int(self._access_ttl.total_seconds()),
        )

    def decode_token(self, token: str, *, expected_type: TokenType) -> TokenClaims:
        try:
            payload = jwt.decode(
                token,
                self._secret,
                algorithms=[self._algorithm],
                issuer=self._issuer,
                audience=self._audience,
                options={"require": ["exp", "iat", "sub", "iss", "aud", "jti", "type"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise UnauthorizedError("Token has expired", code="token_expired") from exc
        except jwt.PyJWTError as exc:
            raise UnauthorizedError("Invalid authentication token", code="invalid_token") from exc

        raw_type = payload.get("type")
        if raw_type != expected_type.value:
            raise UnauthorizedError("Unexpected token type", code="invalid_token_type")

        try:
            subject = UUID(str(payload["sub"]))
            jti = str(payload["jti"])
            expires_at = datetime.fromtimestamp(float(payload["exp"]), tz=UTC)
        except (KeyError, TypeError, ValueError) as exc:
            raise UnauthorizedError("Malformed token claims", code="invalid_token") from exc

        return TokenClaims(
            subject=subject,
            token_type=expected_type,
            jti=jti,
            expires_at=expires_at,
        )

    def _encode(
        self,
        user_id: UUID,
        token_type: TokenType,
        issued_at: datetime,
        expires_at: datetime,
    ) -> str:
        payload = {
            "sub": str(user_id),
            "type": token_type.value,
            "iss": self._issuer,
            "aud": self._audience,
            "iat": issued_at,
            "exp": expires_at,
            "jti": uuid4().hex,
        }
        return jwt.encode(payload, self._secret, algorithm=self._algorithm)
