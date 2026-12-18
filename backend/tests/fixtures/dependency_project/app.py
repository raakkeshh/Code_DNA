"""Application entrypoint for dependency_project fixture."""

import os
from pkg.service import UserService
from pkg.utils import format_name as fmt


def bootstrap() -> str:
    svc = UserService()
    label = fmt("alice")
    return os.path.join(".", svc.process(label, {}))
