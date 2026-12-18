"""Shared core hub and complex processor for quality_project."""

import json  # potentially unused import
import math
from typing import List


def complex_processor(a: int, b: int, c: int, d: int, e: int, f: int) -> List[int]:
    """Function intentionally exceeding complexity, nesting, and parameter thresholds."""
    items: List[int] = []
    if a > 0 and b > 0:
        for i in range(a):
            if i % 2 == 0:
                while c > 0:
                    if d > 0 or e > 0:
                        if f > 0:
                            items.append(i)
                    c -= 1
            elif i == 3:
                items.append(int(math.sqrt(9)))
    try:
        evens = [x for x in items if x % 2 == 0]
    except ValueError:
        evens = []
    return evens if evens else [0]


def shared_service(x: int) -> int:
    return x + 1
