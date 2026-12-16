from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt


class AccessTokens:
    algorithm = "HS256"
    expires_in = 30 * 60

    def __init__(self, secret: str) -> None:
        if len(secret.encode("utf-8")) < 32:
            raise RuntimeError("Set JWT_SECRET to a random secret of at least 32 bytes")
        self._secret = secret

    def issue(self, user_id: UUID) -> str:
        now = datetime.now(UTC)
        return jwt.encode(
            {
                "sub": str(user_id),
                "iat": now,
                "exp": now + timedelta(seconds=self.expires_in),
            },
            self._secret,
            algorithm=self.algorithm,
        )

    def subject(self, token: str) -> UUID | None:
        try:
            claims = jwt.decode(
                token,
                self._secret,
                algorithms=[self.algorithm],
                options={"require": ["sub", "iat", "exp"]},
            )
            return UUID(claims["sub"])
        except (jwt.InvalidTokenError, ValueError):
            return None
