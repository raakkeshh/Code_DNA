"""Unit tests inside search_project fixture to verify exclude_tests filter."""

from auth_service import AuthManager


def test_authenticate_user_happy_path() -> None:
    """Verify AuthManager records authenticated usernames."""
    manager = AuthManager()
    assert manager.authenticateUser("alice", "tok") is True
