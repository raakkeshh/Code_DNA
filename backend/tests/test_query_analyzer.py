"""Unit tests for Module 7 deterministic QueryAnalyzer."""

from __future__ import annotations

import pytest

from core.query_analyzer import QueryAnalyzer


@pytest.mark.parametrize(
    ("question", "expected_intent"),
    [
        ("How does repository scanning work?", "code_explanation"),
        ("Where does the app validate GitHub URLs?", "symbol_discovery"),
        ("What does `core.parser.CodeParser.parse_source` call or depend on?", "dependency_analysis"),
        ("How are circular dependencies detected?", "architecture_explanation"),
        ("What happens if CodeParser.parse_source changes?", "change_impact"),
        ("What is the risk and blast radius of editing core/parser.py?", "risk_analysis"),
        ("Where is cyclomatic complexity calculated?", "code_quality"),
        ("Which tests cover core/repository.py?", "test_recommendation"),
        ("How can I refactor complex methods in core/complexity_analyzer.py?", "refactoring_suggestion"),
        ("Give a general overview of the main modules in this repo.", "general_understanding"),
        ("Configure Kubernetes Helm chart ingress autoscaling and Prometheus alerts.", "out_of_scope"),
        ("How does the React Redux OAuth2 JWT cookie provider work?", "out_of_scope"),
    ],
)
def test_intent_classification_across_supported_categories(
    question: str,
    expected_intent: str,
) -> None:
    qa = QueryAnalyzer().analyze(
        question,
        known_files={"core/parser.py", "core/repository.py", "core/complexity_analyzer.py"},
        known_symbols={"core.parser.CodeParser.parse_source"},
    )
    assert qa.intent == expected_intent


def test_entity_extraction_and_ambiguity_flags() -> None:
    analyzer = QueryAnalyzer()
    qa = analyzer.analyze(
        "What happens if `core.parser.CodeParser.parse_source` in core/parser.py changes?",
        known_files={"core/parser.py"},
        known_symbols={"core.parser.CodeParser.parse_source"},
    )
    assert "core/parser.py" in qa.explicit_files
    assert "core.parser.CodeParser.parse_source" in qa.explicit_symbols
    assert qa.retrieval_strategy == "graph_primary"
    assert qa.is_ambiguous is False

    vague = analyzer.analyze("Explain this")
    assert vague.is_ambiguous is True
    assert vague.ambiguity_notes
    assert vague.explicit_files == []
    assert vague.explicit_symbols == []

    empty = analyzer.analyze("   ")
    assert empty.retrieval_strategy == "reject"
    assert empty.intent == "out_of_scope"


def test_partial_dotted_method_not_split_into_separate_entities() -> None:
    analyzer = QueryAnalyzer()
    qa = analyzer.analyze(
        "What happens if CodeParser.parse_source changes?",
        known_files={"core/parser.py"},
        known_symbols={"core.parser.CodeParser", "core.parser.CodeParser.parse_source"},
    )
    assert qa.explicit_symbols == ["core.parser.CodeParser.parse_source"]
    assert "core.parser.CodeParser" not in qa.explicit_symbols
    assert "parse_source" not in qa.explicit_symbols

    # Even without known_symbols table, dotted symbol stays whole (no parent-class split)
    qa_raw = analyzer.analyze("What happens if CodeParser.parse_source changes?")
    assert qa_raw.explicit_symbols == ["CodeParser.parse_source"]
