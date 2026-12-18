"""Cycle A participating in a 2-module circular import with cycle_b."""

from .cycle_b import step_b


def step_a(flag: bool) -> int:
    if flag:
        return step_b(False)
    return 1
