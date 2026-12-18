"""Service layer for impact_project fixture."""

from auth import validate_user


class BaseService:
    def ping(self) -> str:
        return "pong"


class AuthService(BaseService):
    def authenticate(self, username: str) -> bool:
        return login(username)

    def check(self, username: str) -> bool:
        return self.authenticate(username)

    @staticmethod
    def verify_token(token: str) -> bool:
        return bool(token)


def login(username: str) -> bool:
    return validate_user(username)


def register(username: str) -> bool:
    return validate_user(username)
