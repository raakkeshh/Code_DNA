"""Citation extraction and evidence provenance validation (Module 7).

Verifies that every ``[E#]`` evidence reference cited in a generated response
corresponds to a real ``EvidenceItem`` in ``BuiltContext`` and checks for
potentially fabricated file paths. Citation validation audits provenance linkage
only—it does not guarantee complete factual correctness of prose claims.
"""

from __future__ import annotations

import re

from core.models import BuiltContext, CitationValidationResult, EvidenceCitation, EvidenceItem

# Strict bracketed citation syntax: [E1] or [E1, E2]
_CITE_GROUP_RE = re.compile(r"\[((?:E\d+)(?:\s*,\s*E\d+)*)\]")
_CITE_TOKEN_RE = re.compile(r"E\d+")
_UNBRACKETED_EID_RE = re.compile(r"(?<![\[A-Za-z0-9_])(E\d+)(?![\]A-Za-z0-9_])")

_FILE_MENTION_RE = re.compile(
    r"(?<![A-Za-z0-9_])([A-Za-z0-9_./\\-]+\.py)(?![A-Za-z0-9_])"
)
_FILE_LINE_RE = re.compile(
    r"(?<![A-Za-z0-9_])([A-Za-z0-9_./\\-]+\.py)(?::L?|#L|\s*\(?(?:lines?|L)\s*)(\d+)(?:\s*[-–]\s*L?(\d+))?",
    re.IGNORECASE,
)
_STANDALONE_LINE_RE = re.compile(
    r"\b(?:lines?|L)\s+(\d+)(?:\s*[-–]\s*L?(\d+))?",
    re.IGNORECASE,
)
_DOTTED_SYMBOL_RE = re.compile(
    r"(?<![A-Za-z0-9_./\\])([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+)(?![A-Za-z0-9_./\\])"
)
_NON_SYMBOL_EXTENSIONS = (
    ".py",
    ".json",
    ".md",
    ".txt",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".log",
    ".csv",
    ".html",
    ".js",
    ".css",
    ".env",
    ".git",
)
_IGNORED_DOTTED = {"e.g", "i.e", "v1.0", "v2.0"}


def _norm_path(path: str) -> str:
    return path.replace("\\", "/").lstrip("./")


def _line_range_fits(ref_start: int, ref_end: int, item: EvidenceItem) -> bool:
    if ref_start <= 0 or ref_end < ref_start:
        return False
    if item.start_line <= 0:
        return False
    upper = item.end_line if item.end_line >= item.start_line else item.start_line
    return item.start_line <= ref_start and ref_end <= upper


def _symbol_matches_item(symbol: str, item: EvidenceItem) -> bool:
    qname = item.qualified_name or ""
    if qname and (qname == symbol or qname.endswith(f".{symbol}")):
        return True
    if item.excerpt and symbol in item.excerpt:
        return True
    if any(symbol in fact for fact in item.summary_facts):
        return True
    return False


class ResponseValidator:
    """Audits generated LLM responses against ``BuiltContext`` evidence items."""

    def validate(
        self,
        answer_text: str,
        built_context: BuiltContext,
        *,
        was_repaired: bool = False,
    ) -> CitationValidationResult:
        """Validate strict ``[E#]`` citations, paths, line numbers, and dotted symbols."""
        if not answer_text or not answer_text.strip():
            return CitationValidationResult(
                is_valid=False,
                status="unverified",
                notes=["Generated answer text is empty."],
            )

        ev_by_id: dict[str, EvidenceItem] = {
            item.evidence_id: item for item in built_context.evidence_items if item.evidence_id
        }
        known_files: set[str] = set()
        items_by_file: dict[str, list[EvidenceItem]] = {}
        for item in built_context.evidence_items:
            if item.file_path:
                norm = _norm_path(item.file_path)
                known_files.add(norm)
                items_by_file.setdefault(norm, []).append(item)
            # Also recognize .py files explicitly reported in Module 3/4/5 static summary facts
            for fact in item.summary_facts:
                for ref_fp in _FILE_MENTION_RE.findall(fact):
                    known_files.add(_norm_path(ref_fp))

        basename_to_paths: dict[str, set[str]] = {}
        for fp in known_files:
            base = fp.rsplit("/", 1)[-1]
            basename_to_paths.setdefault(base, set()).add(fp)

        cited_ids_ordered: list[str] = []
        for group in _CITE_GROUP_RE.findall(answer_text):
            for tok in _CITE_TOKEN_RE.findall(group):
                if tok not in cited_ids_ordered:
                    cited_ids_ordered.append(tok)

        stripped_brackets = _CITE_GROUP_RE.sub("", answer_text)
        unbracketed_ids: list[str] = []
        for tok in _UNBRACKETED_EID_RE.findall(stripped_brackets):
            if tok not in unbracketed_ids:
                unbracketed_ids.append(tok)

        valid_citations: list[EvidenceCitation] = []
        invalid_ids: list[str] = []

        lines = answer_text.splitlines()
        for ev_id in cited_ids_ordered:
            item = ev_by_id.get(ev_id)
            if item is None:
                invalid_ids.append(ev_id)
                continue
            snippet = ""
            bracketed_tag = f"[{ev_id}"
            for line in lines:
                if bracketed_tag in line or f" {ev_id}]" in line or f",{ev_id}" in line:
                    snippet = line.strip()[:180]
                    break
            valid_citations.append(
                EvidenceCitation(
                    evidence_id=ev_id,
                    file_path=item.file_path,
                    qualified_name=item.qualified_name,
                    start_line=item.start_line,
                    end_line=item.end_line,
                    claim_snippet=snippet,
                )
            )

        uncited_files: list[str] = []
        for raw_fp in _FILE_MENTION_RE.findall(answer_text):
            norm_fp = _norm_path(raw_fp)
            if "/" in norm_fp:
                is_known = norm_fp in known_files
            else:
                matches = basename_to_paths.get(norm_fp, set())
                is_known = len(matches) == 1
            if not is_known and norm_fp not in uncited_files:
                uncited_files.append(norm_fp)

        invalid_line_refs: list[str] = []
        mismatched_symbols: list[str] = []

        for line in lines:
            line_cited_ids: list[str] = []
            for grp in _CITE_GROUP_RE.findall(line):
                line_cited_ids.extend(_CITE_TOKEN_RE.findall(grp))
            line_items = [ev_by_id[eid] for eid in line_cited_ids if eid in ev_by_id]

            # Validate file:line references
            matched_spans: list[tuple[int, int]] = []
            for m in _FILE_LINE_RE.finditer(line):
                matched_spans.append(m.span())
                norm_fp = _norm_path(m.group(1))
                r_start = int(m.group(2))
                r_end = int(m.group(3)) if m.group(3) else r_start
                candidate_items = [
                    it for it in (line_items or items_by_file.get(norm_fp, []))
                    if _norm_path(it.file_path) == norm_fp
                    or ("/" not in norm_fp and _norm_path(it.file_path).rsplit("/", 1)[-1] == norm_fp)
                ]
                if not candidate_items:
                    # Also check basename if unique and no slash
                    if "/" not in norm_fp and len(basename_to_paths.get(norm_fp, set())) == 1:
                        resolved_fp = next(iter(basename_to_paths[norm_fp]))
                        candidate_items = items_by_file.get(resolved_fp, [])
                in_summary_facts = any(
                    (
                        f"{norm_fp}:L{r_start}" in fact
                        or f"{norm_fp}:{r_start}" in fact
                    )
                    for it in line_items
                    for fact in it.summary_facts
                )
                if candidate_items and not in_summary_facts and not any(
                    _line_range_fits(r_start, r_end, it) for it in candidate_items
                ):
                    ref_label = f"{norm_fp}:{r_start}-{r_end}" if r_end != r_start else f"{norm_fp}:{r_start}"
                    if ref_label not in invalid_line_refs:
                        invalid_line_refs.append(ref_label)

            # Validate standalone "line X / lines X-Y" tied to cited [E#] on this line
            if line_items:
                for m in _STANDALONE_LINE_RE.finditer(line):
                    if any(s <= m.start() and m.end() <= e for s, e in matched_spans):
                        continue
                    r_start = int(m.group(1))
                    r_end = int(m.group(2)) if m.group(2) else r_start
                    if not any(_line_range_fits(r_start, r_end, it) for it in line_items):
                        ref_label = f"L{r_start}-L{r_end}" if r_end != r_start else f"L{r_start}"
                        if ref_label not in invalid_line_refs:
                            invalid_line_refs.append(ref_label)

            # Validate dotted qualified symbols on lines that cite [E#]
            if line_items:
                for sym in _DOTTED_SYMBOL_RE.findall(line):
                    lower_sym = sym.lower()
                    if any(lower_sym.endswith(ext) for ext in _NON_SYMBOL_EXTENSIONS):
                        continue
                    if lower_sym in _IGNORED_DOTTED:
                        continue
                    first_part = sym.split(".", 1)[0]
                    if first_part in {"self", "cls", "super"}:
                        continue
                    if not any(_symbol_matches_item(sym, it) for it in line_items):
                        if sym not in mismatched_symbols:
                            mismatched_symbols.append(sym)

        notes: list[str] = [
            "Citation validation checks strict [E#] syntax, repository-relative paths, "
            "explicit line ranges, and referenced qualified symbol provenance; it does not "
            "guarantee complete factual correctness of natural-language prose."
        ]
        if invalid_ids:
            notes.append(
                f"Detected unknown/fabricated evidence ID(s): {', '.join(invalid_ids)}."
            )
        if unbracketed_ids:
            notes.append(
                f"Detected unbracketed evidence ID(s) ({', '.join(unbracketed_ids)}); "
                "strict [E#] bracket syntax is required."
            )
        if uncited_files:
            notes.append(
                f"Detected Python file path(s) not present in retrieved evidence: {', '.join(uncited_files)}."
            )
        if invalid_line_refs:
            notes.append(
                f"Detected out-of-range or fabricated source line reference(s): {', '.join(invalid_line_refs)}."
            )
        if mismatched_symbols:
            notes.append(
                f"Detected qualified symbol(s) not matching referenced evidence: {', '.join(mismatched_symbols)}."
            )
        if built_context.evidence_items and not valid_citations:
            notes.append("Response made claims without any valid [E#] evidence citations.")

        is_valid = (
            not invalid_ids
            and not unbracketed_ids
            and not uncited_files
            and not invalid_line_refs
            and not mismatched_symbols
            and (bool(valid_citations) or not built_context.evidence_items)
        )
        status = (
            "repaired"
            if is_valid and was_repaired
            else ("verified" if is_valid else "unverified")
        )

        return CitationValidationResult(
            is_valid=is_valid,
            status=status,
            valid_citations=valid_citations,
            invalid_evidence_ids=invalid_ids,
            uncited_file_mentions=uncited_files,
            invalid_line_references=invalid_line_refs,
            mismatched_symbols=mismatched_symbols,
            notes=notes,
        )
