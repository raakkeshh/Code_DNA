"""Caller module referencing shared_service."""

from .core_hub import shared_service


def run_app() -> int:
    return shared_service(5)
