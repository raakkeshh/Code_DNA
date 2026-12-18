"""Service layer demonstrating inheritance, relative imports, and calls."""

from .base import AuditMixin, BaseEntity
from ..pkg.utils import format_name


class UserService(BaseEntity, AuditMixin):
    """Handles user operations."""

    def process(self, username: str, handlers: dict) -> str:
        def clean(raw: str) -> str:
            return format_name(raw)

        if self.validate():
            self.log_audit("process")
        cleaned = clean(username)
        if cleaned in handlers:
            return handlers[cleaned]()
        return cleaned
