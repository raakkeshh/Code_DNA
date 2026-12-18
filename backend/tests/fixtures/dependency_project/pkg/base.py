"""Base classes for dependency_project fixture."""


class BaseEntity:
    """Base entity with validation."""

    def validate(self) -> bool:
        return True


class AuditMixin:
    """Audit logging mixin."""

    def log_audit(self, action: str) -> str:
        return action
