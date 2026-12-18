"""Recursive Python repository scanner and security filter (Module 1).

Walks a repository directory deterministically, prunes excluded and unsafe
entries before traversal, enforces configurable size/count/depth/time limits,
and produces ``ScannedFile`` instances compatible with Module 2's
``CodeParser.parse_files()``.
"""

from __future__ import annotations

import fnmatch
import hashlib
import io
import os
from pathlib import Path
import stat
import time
import tokenize
from typing import Iterable

from core.models import ScanError, ScanResult, ScannedFile
from core.parser import DEFAULT_MAX_FILE_SIZE_BYTES

DEFAULT_MAX_FILES = 5_000
DEFAULT_MAX_TOTAL_SOURCE_BYTES = 50 * 1024 * 1024  # 50 MiB
DEFAULT_MAX_TRAVERSAL_DEPTH = 50
DEFAULT_MAX_SCAN_SECONDS = 60.0

DEFAULT_EXCLUDED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        "node_modules",
        "build",
        "dist",
        "site-packages",
        ".next",
        ".nuxt",
        ".cache",
        "coverage",
        "datasets",
        "weights",
        "checkpoints",
        "vendor",
        "Pods",
        "target",
    }
)


def _is_symlink_or_reparse_point(path: Path) -> bool:
    """Return True if ``path`` is a symbolic link or Windows junction/reparse point."""
    try:
        if path.is_symlink():
            return True
        st = os.lstat(path)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        if reparse_flag and hasattr(st, "st_file_attributes"):
            return bool(st.st_file_attributes & reparse_flag)
    except OSError:
        return True
    return False


def _decode_python_source(raw_bytes: bytes) -> tuple[str, str]:
    """Decode Python source bytes respecting PEP 263 encoding declarations."""
    if b"\x00" in raw_bytes:
        raise ValueError("File contains null bytes (binary file).")

    encoding, _ = tokenize.detect_encoding(io.BytesIO(raw_bytes).readline)
    text = raw_bytes.decode(encoding)
    return text, encoding


class RepositoryScanner:
    """Scans a repository root safely for Python source files."""

    def __init__(
        self,
        max_file_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
        max_files: int = DEFAULT_MAX_FILES,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_SOURCE_BYTES,
        max_depth: int = DEFAULT_MAX_TRAVERSAL_DEPTH,
        max_scan_seconds: float | None = DEFAULT_MAX_SCAN_SECONDS,
        excluded_dirs: Iterable[str] = DEFAULT_EXCLUDED_DIRS,
        excluded_patterns: Iterable[str] = (),
    ) -> None:
        if max_file_size_bytes <= 0:
            raise ValueError("max_file_size_bytes must be positive.")
        if max_files <= 0:
            raise ValueError("max_files must be positive.")
        if max_total_bytes <= 0:
            raise ValueError("max_total_bytes must be positive.")
        if max_depth < 0:
            raise ValueError("max_depth must be non-negative.")
        if max_scan_seconds is not None and max_scan_seconds <= 0:
            raise ValueError("max_scan_seconds must be positive when set.")

        self.max_file_size_bytes = max_file_size_bytes
        self.max_files = max_files
        self.max_total_bytes = max_total_bytes
        self.max_depth = max_depth
        self.max_scan_seconds = max_scan_seconds
        self.excluded_dirs = frozenset(excluded_dirs)
        self.excluded_patterns = tuple(excluded_patterns)

    def _matches_excluded_pattern(self, relative_posix: str, name: str) -> bool:
        for pattern in self.excluded_patterns:
            if fnmatch.fnmatch(relative_posix, pattern) or fnmatch.fnmatch(name, pattern):
                return True
        return False

    def scan_directory(self, root_dir: str | Path) -> ScanResult:
        """Recursively scan ``root_dir`` and extract Python files and metadata."""
        root_candidate = Path(root_dir)
        if _is_symlink_or_reparse_point(root_candidate):
            return ScanResult(
                errors=[
                    ScanError(
                        relative_path=".",
                        error_type="SymlinkError",
                        message="Repository root cannot be a symbolic link or junction.",
                    )
                ],
                warnings=["Scan aborted: repository root is a symbolic link or junction."],
                status="partial",
            )

        if not root_candidate.exists() or not root_candidate.is_dir():
            return ScanResult(
                errors=[
                    ScanError(
                        relative_path=".",
                        error_type="DirectoryNotFoundError",
                        message=f"Directory does not exist: {root_dir}",
                    )
                ],
                warnings=[f"Directory does not exist: {root_dir}"],
                status="partial",
            )

        resolved_root = root_candidate.resolve()
        started_at = time.monotonic()

        files: list[ScannedFile] = []
        errors: list[ScanError] = []
        warnings: list[str] = []
        total_python_files = 0
        skipped_files = 0
        discovered_total_files = 0
        skipped_non_python_files = 0
        total_source_bytes = 0
        limit_exceeded = False
        file_limit_warned = False
        size_limit_warned = False
        time_limit_warned = False

        def _on_walk_error(exc: OSError) -> None:
            rel = str(exc.filename or ".")
            try:
                rel = Path(rel).resolve().relative_to(resolved_root).as_posix()
            except Exception:
                pass
            errors.append(
                ScanError(
                    relative_path=rel,
                    error_type=type(exc).__name__,
                    message=str(exc),
                )
            )

        for dirpath, dirnames, filenames in os.walk(
            resolved_root,
            topdown=True,
            followlinks=False,
            onerror=_on_walk_error,
        ):
            current_dir = Path(dirpath)
            try:
                rel_dir = current_dir.resolve().relative_to(resolved_root)
            except (OSError, ValueError):
                dirnames[:] = []
                continue

            depth = 0 if rel_dir == Path(".") else len(rel_dir.parts)

            # Prune excluded directories, symlinks, junctions, and depth-exceeded subtrees.
            kept_dirs: list[str] = []
            for dirname in sorted(dirnames):
                child_dir = current_dir / dirname
                rel_child_posix = (
                    dirname if rel_dir == Path(".") else f"{rel_dir.as_posix()}/{dirname}"
                )
                if dirname in self.excluded_dirs:
                    continue
                if self._matches_excluded_pattern(rel_child_posix, dirname):
                    continue
                if _is_symlink_or_reparse_point(child_dir):
                    warnings.append(
                        f"Skipped symbolic link or junction directory: {rel_child_posix}"
                    )
                    continue
                if depth >= self.max_depth:
                    limit_exceeded = True
                    warnings.append(
                        f"Maximum directory traversal depth ({self.max_depth}) reached at '{rel_child_posix}'."
                    )
                    continue
                kept_dirs.append(dirname)
            dirnames[:] = kept_dirs

            for filename in sorted(filenames):
                discovered_total_files += 1
                if not filename.endswith(".py"):
                    skipped_non_python_files += 1
                    continue

                rel_posix = (
                    filename if rel_dir == Path(".") else f"{rel_dir.as_posix()}/{filename}"
                )
                if self._matches_excluded_pattern(rel_posix, filename):
                    continue

                total_python_files += 1
                file_path = current_dir / filename

                if (
                    self.max_scan_seconds is not None
                    and (time.monotonic() - started_at) > self.max_scan_seconds
                ):
                    limit_exceeded = True
                    skipped_files += 1
                    if not time_limit_warned:
                        warnings.append(
                            f"Maximum scan duration ({self.max_scan_seconds}s) exceeded; remaining files skipped."
                        )
                        time_limit_warned = True
                    continue

                if len(files) >= self.max_files:
                    limit_exceeded = True
                    skipped_files += 1
                    if not file_limit_warned:
                        warnings.append(
                            f"Maximum Python file count ({self.max_files}) reached; remaining files skipped."
                        )
                        file_limit_warned = True
                    continue

                if _is_symlink_or_reparse_point(file_path):
                    skipped_files += 1
                    errors.append(
                        ScanError(
                            relative_path=rel_posix,
                            error_type="SymlinkError",
                            message="Skipped symbolic link or reparse point.",
                        )
                    )
                    continue

                try:
                    resolved_file = file_path.resolve()
                    resolved_file.relative_to(resolved_root)
                except (OSError, ValueError):
                    skipped_files += 1
                    errors.append(
                        ScanError(
                            relative_path=rel_posix,
                            error_type="PathTraversalError",
                            message="File resolves outside repository root.",
                        )
                    )
                    continue

                try:
                    file_size = resolved_file.stat().st_size
                except OSError as exc:
                    skipped_files += 1
                    errors.append(
                        ScanError(
                            relative_path=rel_posix,
                            error_type=type(exc).__name__,
                            message=str(exc),
                        )
                    )
                    continue

                if file_size > self.max_file_size_bytes:
                    skipped_files += 1
                    errors.append(
                        ScanError(
                            relative_path=rel_posix,
                            error_type="FileSizeLimitError",
                            message=(
                                f"File size ({file_size} bytes) exceeds limit of "
                                f"{self.max_file_size_bytes} bytes."
                            ),
                        )
                    )
                    continue

                if total_source_bytes + file_size > self.max_total_bytes:
                    limit_exceeded = True
                    skipped_files += 1
                    if not size_limit_warned:
                        warnings.append(
                            f"Maximum collected source size ({self.max_total_bytes} bytes) reached; remaining files skipped."
                        )
                        size_limit_warned = True
                    continue

                try:
                    raw_bytes = resolved_file.read_bytes()
                except OSError as exc:
                    skipped_files += 1
                    errors.append(
                        ScanError(
                            relative_path=rel_posix,
                            error_type=type(exc).__name__,
                            message=str(exc),
                        )
                    )
                    continue

                actual_size = len(raw_bytes)
                if actual_size > self.max_file_size_bytes:
                    skipped_files += 1
                    errors.append(
                        ScanError(
                            relative_path=rel_posix,
                            error_type="FileSizeLimitError",
                            message=(
                                f"File size ({actual_size} bytes) exceeds limit of "
                                f"{self.max_file_size_bytes} bytes."
                            ),
                        )
                    )
                    continue

                if total_source_bytes + actual_size > self.max_total_bytes:
                    limit_exceeded = True
                    skipped_files += 1
                    if not size_limit_warned:
                        warnings.append(
                            f"Maximum collected source size ({self.max_total_bytes} bytes) reached; remaining files skipped."
                        )
                        size_limit_warned = True
                    continue

                try:
                    content, encoding = _decode_python_source(raw_bytes)
                except ValueError as exc:
                    skipped_files += 1
                    errors.append(
                        ScanError(
                            relative_path=rel_posix,
                            error_type="BinaryFileError",
                            message=str(exc),
                        )
                    )
                    continue
                except (UnicodeDecodeError, LookupError, SyntaxError) as exc:
                    skipped_files += 1
                    errors.append(
                        ScanError(
                            relative_path=rel_posix,
                            error_type="EncodingError",
                            message=f"Unsupported or invalid text encoding: {exc}",
                        )
                    )
                    continue

                total_source_bytes += actual_size
                files.append(
                    ScannedFile(
                        file_name=filename,
                        relative_path=rel_posix,
                        extension=".py",
                        size_bytes=actual_size,
                        content=content,
                        line_count=len(content.splitlines()),
                        sha256=hashlib.sha256(raw_bytes).hexdigest(),
                        encoding=encoding,
                    )
                )

        files.sort(key=lambda item: item.relative_path)

        if skipped_files > 0 or errors or limit_exceeded:
            status = "partial"
        elif total_python_files == 0:
            status = "empty"
        else:
            status = "complete"

        return ScanResult(
            files=files,
            errors=errors,
            warnings=warnings,
            total_python_files=total_python_files,
            collected_files=len(files),
            skipped_files=skipped_files,
            discovered_total_files=discovered_total_files,
            skipped_non_python_files=skipped_non_python_files,
            total_source_bytes=total_source_bytes,
            status=status,
        )
