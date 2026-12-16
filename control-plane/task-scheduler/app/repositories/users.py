from threading import Lock
from typing import Protocol
from uuid import UUID

from app.models.user import User


class DuplicateEmailError(Exception):
    pass


class UserRepository(Protocol):
    def add(self, user: User) -> None: ...

    def get_by_email(self, email: str) -> User | None: ...

    def get_by_id(self, user_id: UUID) -> User | None: ...


class InMemoryUserRepository:
    def __init__(self) -> None:
        self._by_id: dict[UUID, User] = {}
        self._by_email: dict[str, User] = {}
        self._lock = Lock()

    def add(self, user: User) -> None:
        with self._lock:
            email_key = user.email.casefold()
            if email_key in self._by_email:
                raise DuplicateEmailError
            self._by_id[user.id] = user
            self._by_email[email_key] = user

    def get_by_email(self, email: str) -> User | None:
        with self._lock:
            return self._by_email.get(email.casefold())

    def get_by_id(self, user_id: UUID) -> User | None:
        with self._lock:
            return self._by_id.get(user_id)
