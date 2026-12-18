"""Sample Python module used to demonstrate CodeDNA Module 2 AST parsing."""

import os
import json as json_lib
from pathlib import Path
from .scanner import scan_files

MAX_RETRIES: int = 3
DEFAULT_TIMEOUT = 30
app_name = "CodeDNA"


def trace(fn):
    """Simple pass-through decorator for demonstration."""
    return fn


@trace
def validate_user(username: str, password: str, strict: bool = True) -> bool:
    """Validate user credentials using basic length checks."""
    min_length = 4

    def is_non_empty(value: str) -> bool:
        return len(value.strip()) >= min_length

    if strict and not is_non_empty(username):
        return False
    return bool(password) and os.path.exists(".")


class BaseService:
    """Base service providing shared configuration."""

    service_version: str = "1.0"


class AuthService(BaseService):
    """Handles authentication workflows for CodeDNA."""

    token_prefix = "Bearer"

    def __init__(self, provider: str) -> None:
        self.provider: str = provider
        self.is_ready = True

    def authenticate(self, username: str, password: str) -> bool:
        """Authenticate a user and verify the environment."""
        valid = validate_user(username, password)
        return valid and self.is_ready

    @classmethod
    def from_env(cls, env_key: str = "AUTH_PROVIDER") -> "AuthService":
        """Create an AuthService instance from an environment variable."""
        provider_name = os.getenv(env_key, "local")
        return cls(provider_name)

    @staticmethod
    def normalize_username(username: str) -> str:
        """Normalize usernames to lowercase without surrounding spaces."""
        return username.strip().lower()


async def fetch_repository_metadata(repo_url: str, retries: int = MAX_RETRIES) -> dict:
    """Asynchronously fetch metadata for a repository."""
    service = AuthService.from_env()
    normalized = AuthService.normalize_username("Admin")
    payload = json_lib.dumps({"repo": repo_url, "user": normalized, "retries": retries})
    return {"payload": payload, "provider": service.provider}
