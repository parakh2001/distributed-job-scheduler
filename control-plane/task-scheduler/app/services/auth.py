from datetime import UTC, datetime
from secrets import token_urlsafe
from uuid import uuid4

from pwdlib import PasswordHash

from app.core.security import AccessTokens
from app.models.user import User
from app.repositories.users import UserRepository


class AuthService:
    def __init__(
        self, users: UserRepository, passwords: PasswordHash, tokens: AccessTokens
    ) -> None:
        self._users = users
        self._passwords = passwords
        self._tokens = tokens
        self._dummy_hash = passwords.hash(token_urlsafe(32))

    @property
    def token_expires_in(self) -> int:
        return self._tokens.expires_in

    def register(self, email: str, password: str) -> User:
        user = User(
            id=uuid4(),
            email=email,
            password_hash=self._passwords.hash(password),
            created_at=datetime.now(UTC),
        )
        self._users.add(user)
        return user

    def login(self, email: str, password: str) -> str | None:
        user = self._users.get_by_email(email)
        # Verify a hash for unknown accounts too to reduce timing differences.
        password_hash = user.password_hash if user else self._dummy_hash
        valid = self._passwords.verify(password, password_hash)
        if user is None or not valid:
            return None
        return self._tokens.issue(user.id)

    def user_for_token(self, token: str) -> User | None:
        user_id = self._tokens.subject(token)
        if user_id is None:
            return None
        return self._users.get_by_id(user_id)
