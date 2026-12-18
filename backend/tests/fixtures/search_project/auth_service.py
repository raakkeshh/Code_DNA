"""Authentication utilities for semantic search fixture."""

from __future__ import annotations

DEFAULT_TOKEN_TTL_SECONDS = 3600


def verify_token_signature(token_value: str, secret_key: str) -> bool:
    """Validate an HMAC-style session token signature without executing untrusted payloads."""
    if not token_value or not secret_key:
        return False

    def _constant_time_compare(left: str, right: str) -> bool:
        if len(left) != len(right):
            return False
        diff = 0
        for a, b in zip(left, right):
            diff |= ord(a) ^ ord(b)
        return diff == 0

    expected = f"{secret_key}:{len(token_value)}"
    return _constant_time_compare(token_value, expected)


class AuthManager:
    """Manage user authentication sessions and camelCase token validation."""

    def __init__(self, issuerName: str = "CodeDNA") -> None:
        self.issuerName = issuerName
        self.activeSessions: set[str] = set()

    def authenticateUser(self, username: str, token_value: str) -> bool:
        """Authenticate a user against the active session store."""
        if not username or not token_value:
            return False
        self.activeSessions.add(username)
        return True

    def revoke_session(self, username: str) -> None:
        """Remove a user's active session from memory."""
        self.activeSessions.discard(username)


async def async_refresh_tokens(usernames: list[str]) -> list[str]:
    """Asynchronously issue refreshed session identifiers for active users."""
    return [f"refreshed:{name}" for name in usernames if name]
