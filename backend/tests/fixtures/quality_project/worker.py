"""Second consumer referencing shared_service for hotspot fan-in testing."""

from .core_hub import shared_service


def execute_worker() -> int:
    return shared_service(10)
