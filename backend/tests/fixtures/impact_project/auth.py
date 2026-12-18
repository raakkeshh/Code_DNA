"""Authentication helpers for impact_project fixture."""


def validate_user(username: str) -> bool:
    return bool(username.strip())


def unused_helper() -> str:
    return "isolated"
