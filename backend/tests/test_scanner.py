"""Unit tests for Module 1 recursive repository scanner and security filters."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from core.scanner import DEFAULT_EXCLUDED_DIRS, RepositoryScanner


def test_recursive_discovery_determinism_and_exclusions(tmp_path: Path) -> None:
    repo = tmp_path / "sample_repo"
    (repo / "pkg" / "sub").mkdir(parents=True)
    (repo / "tests").mkdir()

    (repo / "zeta.py").write_text("z = 1\n", encoding="utf-8")
    (repo / "alpha.py").write_bytes(b"a = 1\nb = 2\n")
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "sub" / "worker.py").write_text("def run():\n    pass\n", encoding="utf-8")
    (repo / "tests" / "test_app.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")

    # Unsupported / sensitive files
    (repo / "README.md").write_text("# readme\n", encoding="utf-8")
    (repo / ".env").write_text("SECRET=12345\n", encoding="utf-8")

    # Excluded directories
    for excluded in ("__pycache__", ".venv", "venv", "node_modules", ".git", "dist", "build"):
        d = repo / excluded
        d.mkdir(parents=True, exist_ok=True)
        (d / "ignored.py").write_text("x = 1\n", encoding="utf-8")

    result = RepositoryScanner().scan_directory(repo)

    assert result.status == "complete"
    assert result.total_python_files == 5
    assert result.collected_files == 5
    assert result.skipped_files == 0

    rel_paths = [f.relative_path for f in result.files]
    assert rel_paths == [
        "alpha.py",
        "pkg/__init__.py",
        "pkg/sub/worker.py",
        "tests/test_app.py",
        "zeta.py",
    ]

    alpha = result.files[0]
    assert alpha.file_name == "alpha.py"
    assert alpha.extension == ".py"
    assert alpha.line_count == 2
    assert alpha.size_bytes == len(b"a = 1\nb = 2\n")
    assert alpha.sha256 == hashlib.sha256(b"a = 1\nb = 2\n").hexdigest()


def test_configurable_excluded_patterns(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "gen_pb2.py").write_text("y = 2\n", encoding="utf-8")
    (repo / "tests" / "test_one.py").write_text("z = 3\n", encoding="utf-8")

    scanner = RepositoryScanner(excluded_patterns=("tests", "*_pb2.py"))
    result = scanner.scan_directory(repo)

    assert [f.relative_path for f in result.files] == ["app.py"]


def test_empty_repository_returns_empty_status(tmp_path: Path) -> None:
    repo = tmp_path / "empty_repo"
    repo.mkdir()
    (repo / "README.md").write_text("# Nothing here\n", encoding="utf-8")

    result = RepositoryScanner().scan_directory(repo)
    assert result.status == "empty"
    assert result.total_python_files == 0
    assert result.collected_files == 0
    assert result.skipped_files == 0


def test_encoding_declaration_and_invalid_encoding_or_binary(tmp_path: Path) -> None:
    repo = tmp_path / "enc_repo"
    repo.mkdir()

    latin1_bytes = "# -*- coding: latin-1 -*-\ncity = 'São Paulo'\n".encode("latin-1")
    (repo / "valid_latin1.py").write_bytes(latin1_bytes)
    (repo / "broken_utf8.py").write_bytes(b"x = '\xff\xfe\xfd'\n")
    (repo / "binary_fake.py").write_bytes(b"def x():\n\x00\x01\x02")

    result = RepositoryScanner().scan_directory(repo)

    assert result.status == "partial"
    assert result.total_python_files == 3
    assert result.collected_files == 1
    assert result.skipped_files == 2
    assert result.files[0].relative_path == "valid_latin1.py"
    assert result.files[0].encoding in ("latin-1", "iso-8859-1")
    assert "São Paulo" in result.files[0].content
    error_types = {err.error_type for err in result.errors}
    assert "EncodingError" in error_types
    assert "BinaryFileError" in error_types


def test_file_size_file_count_total_size_and_depth_limits(tmp_path: Path) -> None:
    # 1. File size limit
    r1 = tmp_path / "size_limit"
    r1.mkdir()
    (r1 / "small.py").write_text("x = 1\n", encoding="utf-8")
    (r1 / "large.py").write_text("x = '" + ("a" * 200) + "'\n", encoding="utf-8")

    res1 = RepositoryScanner(max_file_size_bytes=50).scan_directory(r1)
    assert res1.status == "partial"
    assert res1.collected_files == 1
    assert res1.skipped_files == 1
    assert res1.errors[0].error_type == "FileSizeLimitError"

    # 2. File count limit
    r2 = tmp_path / "count_limit"
    r2.mkdir()
    for i in range(4):
        (r2 / f"f{i}.py").write_text(f"v = {i}\n", encoding="utf-8")

    res2 = RepositoryScanner(max_files=2).scan_directory(r2)
    assert res2.status == "partial"
    assert res2.collected_files == 2
    assert res2.skipped_files == 2
    assert any("Maximum Python file count" in w for w in res2.warnings)

    # 3. Combined source size limit
    r3 = tmp_path / "total_limit"
    r3.mkdir()
    (r3 / "a.py").write_text("a = '1234567890'\n", encoding="utf-8")
    (r3 / "b.py").write_text("b = '1234567890'\n", encoding="utf-8")

    res3 = RepositoryScanner(max_total_bytes=20).scan_directory(r3)
    assert res3.status == "partial"
    assert res3.collected_files == 1
    assert res3.skipped_files == 1
    assert any("Maximum collected source size" in w for w in res3.warnings)

    # 4. Traversal depth limit
    r4 = tmp_path / "depth_limit"
    deep = r4 / "d1" / "d2" / "d3"
    deep.mkdir(parents=True)
    (r4 / "top.py").write_text("x = 1\n", encoding="utf-8")
    (deep / "too_deep.py").write_text("y = 2\n", encoding="utf-8")

    res4 = RepositoryScanner(max_depth=1).scan_directory(r4)
    assert res4.status == "partial"
    assert [f.relative_path for f in res4.files] == ["top.py"]
    assert any("Maximum directory traversal depth" in w for w in res4.warnings)


def test_symlink_junction_and_path_traversal_protection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "sec_repo"
    repo.mkdir()
    (repo / "safe.py").write_text("ok = True\n", encoding="utf-8")
    (repo / "evil_link.py").write_text("secret = True\n", encoding="utf-8")
    (repo / "link_dir").mkdir()
    (repo / "link_dir" / "hidden.py").write_text("x = 1\n", encoding="utf-8")

    # Simulate symlink / Windows NTFS junction detection deterministically.
    def fake_is_reparse(path: Path) -> bool:
        return path.name in {"evil_link.py", "link_dir"}

    monkeypatch.setattr("core.scanner._is_symlink_or_reparse_point", fake_is_reparse)

    res = RepositoryScanner().scan_directory(repo)
    assert res.status == "partial"
    assert [f.relative_path for f in res.files] == ["safe.py"]
    assert any(err.error_type == "SymlinkError" for err in res.errors)
    assert any("Skipped symbolic link or junction directory: link_dir" in w for w in res.warnings)


def test_default_excluded_dirs_contains_expected_entries() -> None:
    for required in (
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        "node_modules",
        "dist",
        "build",
        "datasets",
        "weights",
        "checkpoints",
    ):
        assert required in DEFAULT_EXCLUDED_DIRS


def test_scanner_excludes_datasets_weights_and_counts_non_python_files(tmp_path: Path) -> None:
    repo = tmp_path / "ml_repo"
    (repo / "models").mkdir(parents=True)
    (repo / "datasets").mkdir()
    (repo / "weights").mkdir()
    (repo / "checkpoints").mkdir()

    (repo / "train.py").write_text("def train():\n    return 1\n", encoding="utf-8")
    # Legitimate Python packages named models/ must still be analyzed
    (repo / "models" / "net.py").write_text("class Net:\n    pass\n", encoding="utf-8")
    # Media & binary files outside .py must be counted & skipped cleanly
    (repo / "hero.mp4").write_bytes(b"\x00\x01\x02video")
    (repo / "frame.jpg").write_bytes(b"\xff\xd8\xff\xe0jpg")
    (repo / "datasets" / "ignore.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "weights" / "model.pt").write_bytes(b"weights")
    (repo / "checkpoints" / "ckpt.py").write_text("y = 2\n", encoding="utf-8")

    res = RepositoryScanner().scan_directory(repo)
    assert res.status == "complete"
    assert [f.relative_path for f in res.files] == ["models/net.py", "train.py"]
    assert res.collected_files == 2
    assert res.skipped_non_python_files == 2
    assert res.discovered_total_files == 4
