"""Deterministic rule-based query understanding & intent detection (Module 7).

Classifies natural-language developer questions into supported analysis intents,
extracts explicit Python files, qualified symbols, and keywords, flags
ambiguity without fabricating nonexistent targets, and selects a multi-source
retrieval strategy for ``RAGEngine``.
"""

from __future__ import annotations

import re

from core.code_chunker import normalize_identifier
from core.models import QueryAnalysis

SUPPORTED_INTENTS: tuple[str, ...] = (
    "code_explanation",
    "symbol_discovery",
    "dependency_analysis",
    "architecture_explanation",
    "change_impact",
    "risk_analysis",
    "code_quality",
    "test_recommendation",
    "refactoring_suggestion",
    "general_understanding",
    "out_of_scope",
)

_FILE_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_])([A-Za-z0-9_./\\-]+\.py)(?![A-Za-z0-9_])"
)
_BACKTICK_RE = re.compile(r"`([A-Za-z_][A-Za-z0-9_.]*)`")
_DOTTED_SYMBOL_RE = re.compile(
    r"\b([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+)\b"
)
_SNAKE_OR_PASCAL_RE = re.compile(
    r"\b(?:[a-z_][a-z0-9_]*_[a-z0-9_]+|[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*)\b"
)
_WORD_RE = re.compile(r"[A-Za-z0-9_]+")

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "code",
        "codedna",
        "do",
        "does",
        "explain",
        "file",
        "files",
        "find",
        "for",
        "from",
        "function",
        "functions",
        "how",
        "i",
        "if",
        "in",
        "is",
        "it",
        "locate",
        "me",
        "module",
        "of",
        "on",
        "or",
        "project",
        "repo",
        "repository",
        "should",
        "show",
        "the",
        "this",
        "to",
        "what",
        "when",
        "where",
        "which",
        "why",
        "with",
        "would",
    }
)

# Clear external tech/framework indicators unlikely to appear inside a Python codebase
# unless explicitly matched in known_files or known_symbols.
_OUT_OF_SCOPE_PHRASES: tuple[str, ...] = (
    "kubernetes",
    "helm chart",
    "terraform",
    "ansible",
    "jenkinsfile",
    "react redux",
    "redux",
    "angular",
    "vue.js",
    "oauth2 jwt",
    "spring boot",
    "hibernate",
    "dotnet",
    "asp.net",
    "swiftui",
    "jetpack compose",
    "prometheus alerts",
    "grafana",
    "mongodb",
    "graphql mutation",
    "solidity",
    "blockchain",
    "weather forecast",
    "recipe",
)

_VAGUE_PRONOUNS: frozenset[str] = frozenset(
    {"this", "that", "it", "they", "them", "these", "those", "here", "there"}
)


class QueryAnalyzer:
    """Rule-based deterministic analyzer for developer code intelligence questions."""

    def analyze(
        self,
        question: str,
        *,
        known_files: set[str] | None = None,
        known_symbols: set[str] | None = None,
    ) -> QueryAnalysis:
        """Analyze a question and produce intent, entities, and retrieval strategy."""
        if not isinstance(question, str) or not question.strip():
            return QueryAnalysis(
                original_question=str(question),
                normalized_question="",
                intent="out_of_scope",
                confidence_category="low",
                is_ambiguous=True,
                ambiguity_notes=["Question is empty."],
                retrieval_strategy="reject",
                warnings=["Question must be a non-empty string."],
            )

        raw = question.strip()
        lower = raw.lower()
        normalized = " ".join(_WORD_RE.findall(normalize_identifier(raw)))
        known_files_set = {f.replace("\\", "/") for f in (known_files or set())}
        known_symbols_set = set(known_symbols or set())

        explicit_files = self._extract_files(raw)
        raw_symbols = self._extract_symbols(raw, explicit_files)
        explicit_symbols, symbol_ambig_notes = self._canonicalize_symbols(
            raw_symbols, known_symbols_set
        )
        keywords = self._extract_keywords(raw, explicit_files, explicit_symbols)

        # Check if any extracted entity matches actual repository artifacts
        matched_known_entity = any(
            fp in known_files_set for fp in explicit_files
        ) or any(
            sym in known_symbols_set
            or any(ks.endswith(f".{sym}") or ks == sym for ks in known_symbols_set)
            for sym in explicit_symbols
        )

        intent, confidence, base_strategy, intent_warnings = self._detect_intent(
            lower=lower,
            explicit_files=explicit_files,
            explicit_symbols=explicit_symbols,
            keywords=keywords,
            matched_known_entity=matched_known_entity,
        )

        is_ambiguous, ambiguity_notes = self._detect_ambiguity(
            raw=raw,
            lower=lower,
            intent=intent,
            explicit_files=explicit_files,
            explicit_symbols=explicit_symbols,
            keywords=keywords,
        )
        if symbol_ambig_notes:
            is_ambiguous = True
            for note in symbol_ambig_notes:
                if note not in ambiguity_notes:
                    ambiguity_notes.append(note)

        if is_ambiguous and confidence == "high":
            confidence = "medium"

        # If impact/risk/dependency question has no explicit symbol/file, retrieval must locate
        # candidate targets via hybrid search before running graph/impact queries.
        strategy = base_strategy
        if intent in ("change_impact", "risk_analysis", "dependency_analysis"):
            if explicit_files or explicit_symbols:
                strategy = "graph_primary"
            else:
                strategy = "hybrid"
        elif explicit_symbols and not any(
            w in lower for w in ("how", "why", "explain", "architecture", "refactor")
        ):
            strategy = "hybrid"

        warnings = list(intent_warnings)
        if ambiguity_notes:
            warnings.extend(ambiguity_notes)

        return QueryAnalysis(
            original_question=raw,
            normalized_question=normalized,
            intent=intent,
            explicit_files=explicit_files,
            explicit_symbols=explicit_symbols,
            keywords=keywords,
            confidence_category=confidence,
            is_ambiguous=is_ambiguous,
            ambiguity_notes=ambiguity_notes,
            retrieval_strategy=strategy,
            warnings=warnings,
        )

    @staticmethod
    def _extract_files(raw: str) -> list[str]:
        found: list[str] = []
        for match in _FILE_PATH_RE.findall(raw):
            cleaned = match.replace("\\", "/").lstrip("./")
            if cleaned not in found:
                found.append(cleaned)
        return found

    @staticmethod
    def _canonicalize_symbols(
        symbols: list[str],
        known_symbols: set[str],
    ) -> tuple[list[str], list[str]]:
        """Resolve partial dotted or short symbol names to unique canonical names."""
        if not symbols or not known_symbols:
            return (list(symbols), [])
        resolved: list[str] = []
        notes: list[str] = []
        for sym in symbols:
            if sym in known_symbols:
                if sym not in resolved:
                    resolved.append(sym)
                continue
            matches = sorted(ks for ks in known_symbols if ks.endswith(f".{sym}"))
            if len(matches) == 1:
                canon = matches[0]
                if canon not in resolved:
                    resolved.append(canon)
            else:
                if sym not in resolved:
                    resolved.append(sym)
                if len(matches) > 1:
                    notes.append(
                        f"Ambiguous symbol '{sym}' matched multiple targets: {', '.join(matches[:5])}."
                    )
        return (resolved, notes)

    @staticmethod
    def _extract_symbols(raw: str, explicit_files: list[str]) -> list[str]:
        file_tokens = set(explicit_files) | {fp.rsplit("/", 1)[-1] for fp in explicit_files}
        found: list[str] = []

        def _add(sym: str) -> None:
            cleaned = sym.strip("()[].,:;'\"")
            if (
                not cleaned
                or cleaned in file_tokens
                or cleaned.endswith(".py")
                or cleaned in found
            ):
                return
            found.append(cleaned)

        # Collect backticked symbols first
        masked = raw
        for m in _BACKTICK_RE.findall(raw):
            _add(m)
            masked = masked.replace(f"`{m}`", " ")

        # Collect full dotted qualified symbols (e.g. CodeParser.parse_source or core.parser.CodeParser.parse_source)
        # and mask them out so standalone parts (CodeParser, parse_source) are not treated as separate targets.
        dotted_matches = list(_DOTTED_SYMBOL_RE.finditer(masked))
        # Sort longest first in case of overlapping spans; mask spans via index replacement
        if dotted_matches:
            chars = list(masked)
            for match in dotted_matches:
                sym = match.group(1)
                if not sym.endswith(".py") and sym not in file_tokens:
                    _add(sym)
                    for idx in range(match.start(1), match.end(1)):
                        chars[idx] = " "
            masked = "".join(chars)

        for m in _SNAKE_OR_PASCAL_RE.findall(masked):
            _add(m)
        return found

    @staticmethod
    def _extract_keywords(
        raw: str,
        explicit_files: list[str],
        explicit_symbols: list[str],
    ) -> list[str]:
        words = _WORD_RE.findall(raw.lower())
        norm_words = normalize_identifier(" ".join(words)).split()
        skip = set(_STOPWORDS) | {fp.lower() for fp in explicit_files}
        for sym in explicit_symbols:
            skip.add(sym.lower())
        seen: set[str] = set()
        out: list[str] = []
        for tok in words + norm_words:
            if len(tok) <= 1 or tok in skip or tok in seen:
                continue
            seen.add(tok)
            out.append(tok)
        return out

    @staticmethod
    def _detect_intent(
        *,
        lower: str,
        explicit_files: list[str],
        explicit_symbols: list[str],
        keywords: list[str],
        matched_known_entity: bool,
    ) -> tuple[str, str, str, list[str]]:
        warnings: list[str] = []

        # Out-of-scope check (unless user explicitly names an existing repo file or symbol)
        if not matched_known_entity and any(phrase in lower for phrase in _OUT_OF_SCOPE_PHRASES):
            warnings.append(
                "Question references technologies outside standard Python static analysis; "
                "evidence sufficiency will be strictly verified."
            )
            return ("out_of_scope", "high", "hybrid", warnings)

        if any(
            kw in lower
            for kw in (
                "risk",
                "risky",
                "highest risk",
                "how safe",
                "danger of changing",
                "blast radius",
            )
        ):
            return ("risk_analysis", "high", "graph_primary", warnings)

        if any(
            kw in lower
            for kw in (
                "what happens if",
                "what breaks",
                "if i modify",
                "if i change",
                "change impact",
                "impact of modifying",
                "impact of changing",
                "impact analysis",
                "affected components",
                "downstream impact",
            )
        ) or ("changes" in lower and ("what" in lower or "impact" in lower or "affect" in lower)):
            return ("change_impact", "high", "graph_primary", warnings)

        if any(
            kw in lower
            for kw in (
                "which tests",
                "relevant tests",
                "test recommendation",
                "recommend test",
                "tests cover",
                "unit tests",
                "test suite",
            )
        ):
            return ("test_recommendation", "high", "graph_primary", warnings)

        if any(
            kw in lower
            for kw in (
                "refactor",
                "clean up",
                "reduce complexity",
                "decouple",
                "split this",
                "improve maintainability",
                "how can i improve",
            )
        ):
            return ("refactoring_suggestion", "high", "hybrid", warnings)

        if any(
            kw in lower
            for kw in (
                "cyclomatic",
                "complexity",
                "code smell",
                "smells",
                "unused import",
                "unreferenced",
                "long function",
                "deep nesting",
                "quality score",
                "code quality",
                "maintainability",
            )
        ):
            return ("code_quality", "high", "hybrid", warnings)

        if any(
            kw in lower
            for kw in (
                "circular depend",
                "dependency cycle",
                "cycle",
                "coupling",
                "fan-in",
                "fan in",
                "fan-out",
                "fan out",
                "centrality",
                "pagerank",
                "hotspot",
                "architecture",
                "high-level design",
            )
        ):
            return ("architecture_explanation", "high", "hybrid", warnings)

        if any(
            kw in lower
            for kw in (
                "depend on",
                "depends on",
                "dependency",
                "dependencies",
                "caller",
                "callers",
                "callee",
                "callees",
                "who calls",
                "what does it call",
                "inherits",
                "inheritance",
                "imports",
            )
        ):
            return ("dependency_analysis", "high", "graph_primary", warnings)

        if any(
            kw in lower
            for kw in (
                "overview",
                "summarize the repo",
                "summary of the repo",
                "what does this repo",
                "what does this project",
                "main modules",
                "how are modules",
                "end-to-end pipeline",
                "pipeline",
            )
        ):
            return ("general_understanding", "medium", "hybrid", warnings)

        if any(
            lower.startswith(prefix) or prefix in lower
            for prefix in (
                "where is ",
                "where are ",
                "where does ",
                "which function",
                "which class",
                "which method",
                "which module",
                "which file",
                "find ",
                "locate ",
                "show me ",
            )
        ):
            return ("symbol_discovery", "high", "hybrid", warnings)

        if any(
            kw in lower
            for kw in ("how does", "how do", "how is", "how are", "explain", "walk through", "work")
        ) or explicit_files or explicit_symbols:
            conf = "high" if (explicit_files or explicit_symbols or len(keywords) >= 2) else "medium"
            return ("code_explanation", conf, "hybrid", warnings)

        return ("general_understanding", "low", "hybrid", warnings)

    @staticmethod
    def _detect_ambiguity(
        *,
        raw: str,
        lower: str,
        intent: str,
        explicit_files: list[str],
        explicit_symbols: list[str],
        keywords: list[str],
    ) -> tuple[bool, list[str]]:
        notes: list[str] = []
        words = _WORD_RE.findall(lower)
        has_pronoun = any(w in _VAGUE_PRONOUNS for w in words)

        if (
            not explicit_files
            and not explicit_symbols
            and intent != "out_of_scope"
            and (
                len(keywords) <= 1
                or (has_pronoun and len(words) <= 6)
                or (
                    intent in ("change_impact", "risk_analysis")
                    and len(keywords) <= 2
                )
            )
        ):
            notes.append(
                "Query does not specify an unambiguous target file, class, or function; "
                "results will rely on candidate retrieval and should not be assumed exhaustive."
            )
            return True, notes

        if len(raw) <= 3:
            notes.append("Very short query; intent classification is tentative.")
            return True, notes

        return False, notes
