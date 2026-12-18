"""Utility helpers for dependency_project fixture."""

import os


def format_name(name: str) -> str:
    return os.path.normpath(name.strip().title())
