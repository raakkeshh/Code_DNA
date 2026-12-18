"""Pytest configuration ensuring fixture repositories are never collected or executed."""

collect_ignore = ["fixtures"]

try:
    import mongomock as _mongomock

    if not all(part.isdigit() for part in str(_mongomock.SERVER_VERSION).split(".")):
        _mongomock.SERVER_VERSION = "7.0.0"
except ImportError:
    pass
