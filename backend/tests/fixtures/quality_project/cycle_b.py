"""Cycle B participating in a 2-module circular import with cycle_a."""

from .cycle_a import step_a


def step_b(flag: bool) -> int:
    if flag:
        return step_a(False)
    return 2
