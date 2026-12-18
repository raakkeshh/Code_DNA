"""Unit tests for Module 7 ResponseValidator citation provenance checks."""

from __future__ import annotations

from core.models import BuiltContext, EvidenceItem
from core.response_validator import ResponseValidator


def _sample_context() -> BuiltContext:
    return BuiltContext(
        repository_name="demo",
        snapshot_id="rev1",
        evidence_items=[
            EvidenceItem(
                evidence_id="E1",
                source_module="module6_search",
                evidence_type="source_code",
                file_path="core/parser.py",
                qualified_name="core.parser.CodeParser.parse_source",
                start_line=10,
                end_line=25,
            ),
            EvidenceItem(
                evidence_id="E2",
                source_module="module3_graph",
                evidence_type="dependency",
                file_path="core/pipeline.py",
                qualified_name="core.pipeline.analyze_local_repository",
                start_line=88,
                end_line=103,
            ),
        ],
    )


def test_response_validator_accepts_valid_citations() -> None:
    validator = ResponseValidator()
    ctx = _sample_context()
    res = validator.validate(
        "`CodeParser.parse_source` in core/parser.py parses source safely [E1], called by pipeline [E2].",
        ctx,
    )
    assert res.is_valid is True
    assert res.status == "verified"
    assert [c.evidence_id for c in res.valid_citations] == ["E1", "E2"]
    assert res.invalid_evidence_ids == []
    assert res.uncited_file_mentions == []


def test_response_validator_flags_fabricated_ids_and_unretrieved_files() -> None:
    validator = ResponseValidator()
    ctx = _sample_context()
    res = validator.validate(
        "The function lives in core/fake_module.py [E1] and also calls magic [E99].",
        ctx,
    )
    assert res.is_valid is False
    assert res.status == "unverified"
    assert "E99" in res.invalid_evidence_ids
    assert "core/fake_module.py" in res.uncited_file_mentions

    no_cite = validator.validate("Some prose with zero evidence IDs.", ctx)
    assert no_cite.is_valid is False
    assert no_cite.status == "unverified"


def test_validator_strict_syntax_paths_lines_and_symbols() -> None:
    validator = ResponseValidator()
    ctx = BuiltContext(
        repository_name="demo",
        snapshot_id="rev1",
        evidence_items=[
            EvidenceItem(
                evidence_id="E1",
                source_module="module6_search",
                evidence_type="source_code",
                file_path="core/parser.py",
                qualified_name="core.parser.CodeParser.parse_source",
                start_line=10,
                end_line=25,
            ),
            EvidenceItem(
                evidence_id="E2",
                source_module="module6_search",
                evidence_type="source_code",
                file_path="pkg_a/utils.py",
                qualified_name="pkg_a.utils.helper",
                start_line=1,
                end_line=10,
            ),
            EvidenceItem(
                evidence_id="E3",
                source_module="module6_search",
                evidence_type="source_code",
                file_path="pkg_b/utils.py",
                qualified_name="pkg_b.utils.helper",
                start_line=1,
                end_line=10,
            ),
        ],
    )

    # Unbracketed evidence ID E1 rejected
    unbracketed = validator.validate("See core/parser.py (E1) for parsing.", ctx)
    assert unbracketed.is_valid is False

    # Wrong directory sharing basename is rejected
    wrong_dir = validator.validate("Parsed in wrong_dir/parser.py [E1].", ctx)
    assert wrong_dir.is_valid is False
    assert "wrong_dir/parser.py" in wrong_dir.uncited_file_mentions

    # Ambiguous bare basename rejected, unique bare basename allowed
    ambig_base = validator.validate("Helper lives in utils.py [E2].", ctx)
    assert ambig_base.is_valid is False
    assert "utils.py" in ambig_base.uncited_file_mentions

    unique_base = validator.validate("`CodeParser.parse_source` is in parser.py [E1].", ctx)
    assert unique_base.is_valid is True

    # Out-of-range fabricated line reference rejected
    bad_line = validator.validate("See core/parser.py:L900-L920 [E1].", ctx)
    assert bad_line.is_valid is False
    assert "core/parser.py:900-920" in bad_line.invalid_line_references

    # Mismatched qualified symbol under [E1] rejected
    bad_sym = validator.validate("`CodeParser.parse_file` is in core/parser.py [E1].", ctx)
    assert bad_sym.is_valid is False
    assert "CodeParser.parse_file" in bad_sym.mismatched_symbols
