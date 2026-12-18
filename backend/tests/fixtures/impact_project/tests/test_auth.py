"""Graph-linked test file for impact_project fixture."""

from auth import validate_user


def test_validate_user() -> None:
    assert validate_user("alice") is True
