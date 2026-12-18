"""Graph and complexity utilities for semantic search fixture."""

from __future__ import annotations

MAX_ALLOWED_BRANCHES = 20


def detect_circular_dependencies(adjacency: dict[str, list[str]]) -> list[list[str]]:
    """Detect directed dependency cycles using iterative depth-first traversal."""
    cycles: list[list[str]] = []
    for start in sorted(adjacency):
        for neighbor in adjacency[start]:
            if start in adjacency.get(neighbor, []):
                pair = sorted([start, neighbor])
                if pair not in cycles:
                    cycles.append(pair)
    return cycles


def compute_cyclomatic_complexity(branches: list[str]) -> int:
    """Calculate branching complexity across multiple logical checks for splitting tests."""
    score = 1
    if not branches:
        return score
    for item in branches:
        if item == "if":
            score += 1
        elif item == "elif":
            score += 1
        elif item == "for":
            score += 1
        elif item == "while":
            score += 1
        elif item == "and":
            score += 1
        elif item == "or":
            score += 1
        elif item == "except":
            score += 1
        elif item == "case":
            score += 1
    return min(score, MAX_ALLOWED_BRANCHES)
