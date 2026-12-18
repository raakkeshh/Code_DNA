"""Unit tests for Module 1 repository validation, cloning, and metadata."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
import subprocess

import pytest

from core.repository import (
    GitNotAvailableError,
    InvalidGitHubURLError,
    RepositoryCloneError,
    RepositoryManager,
    build_clone_command,
    build_sanitized_git_env,
    extract_git_metadata,
    remove_directory_force,
    validate_github_url,
    verify_git_available,
)


@pytest.mark.parametrize(
    ("raw_url", "expected_owner", "expected_name"),
    [
        ("https://github.com/octocat/Hello-World", "octocat", "Hello-World"),
        ("https://github.com/octocat/Hello-World.git", "octocat", "Hello-World"),
        ("https://github.com/octocat/Hello-World/", "octocat", "Hello-World"),
        ("https://github.com/pallets/flask.py.git/", "pallets", "flask.py"),
        ("https://github.com/user123/my_repo_2", "user123", "my_repo_2"),
    ],
)
def test_valid_github_urls(raw_url: str, expected_owner: str, expected_name: str) -> None:
    validated = validate_github_url(raw_url)
    assert validated.owner == expected_owner
    assert validated.name == expected_name
    assert validated.normalized_url == f"https://github.com/{expected_owner}/{expected_name}"
    assert validated.clone_url == f"https://github.com/{expected_owner}/{expected_name}.git"


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "http://github.com/owner/repo",
        "ssh://git@github.com/owner/repo.git",
        "git://github.com/owner/repo.git",
        "https://gitlab.com/owner/repo",
        "https://api.github.com/owner/repo",
        "https://user:pass@github.com/owner/repo",
        "https://github.com:8443/owner/repo",
        "https://github.com/owner",
        "https://github.com/owner/repo/issues",
        "https://github.com/owner/repo/pull/12",
        "https://github.com/owner/repo/tree/main",
        "https://github.com/owner/repo/blob/main/app.py",
        "https://github.com/owner/repo?tab=readme",
        "https://github.com/owner/repo#readme",
        "https://github.com/owner/repo%2e%2e",
        "https://github.com/owner/repo%2Fsub",
        "https://github.com/-badowner/repo",
        "https://github.com/owner/..",
        "https://github.com/owner/repo\\sub",
    ],
)
def test_invalid_github_urls(bad_url: str) -> None:
    with pytest.raises(InvalidGitHubURLError):
        validate_github_url(bad_url)


def test_git_unavailable_raises_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    with pytest.raises(GitNotAvailableError):
        verify_git_available()


def test_git_command_and_sanitized_env_safety(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token-value")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret")

    env = build_sanitized_git_env()
    assert "GITHUB_TOKEN" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_LFS_SKIP_SMUDGE"] == "1"
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"

    cmd = build_clone_command("git", "https://github.com/octocat/repo.git", Path("C:/tmp/repo"))
    assert isinstance(cmd, list)
    assert "--depth" in cmd and "1" in cmd
    assert "--no-recurse-submodules" in cmd
    assert f"core.hooksPath={os.devnull}" in cmd
    assert "core.symlinks=false" in cmd
    assert "credential.helper=" in cmd
    assert "--" in cmd


def test_clone_timeout_and_failure_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("core.repository.verify_git_available", lambda: "git")

    def fake_timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd=["git"], timeout=5)

    monkeypatch.setattr(subprocess, "run", fake_timeout)

    manager = RepositoryManager(clone_timeout_seconds=5)
    with pytest.raises(RepositoryCloneError, match="timed out"):
        with manager.temporary_clone("https://github.com/octocat/Hello-World"):
            pass

    def fake_private_fail(*_args, **_kwargs):
        return subprocess.CompletedProcess(
            args=["git"],
            returncode=128,
            stdout="",
            stderr="fatal: Authentication failed for 'https://github.com/octocat/private.git/'",
        )

    monkeypatch.setattr(subprocess, "run", fake_private_fail)
    with pytest.raises(RepositoryCloneError, match="authentication"):
        manager.clone_repository("https://github.com/octocat/private", tmp_path)


def test_temporary_clone_cleans_up_even_on_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("core.repository.verify_git_available", lambda: "git")
    created_paths: list[Path] = []

    def fake_clone(cmd, **_kwargs):
        target = Path(cmd[-1])
        target.mkdir(parents=True, exist_ok=True)
        git_obj = target / ".git" / "objects" / "pack"
        git_obj.mkdir(parents=True, exist_ok=True)
        pack_file = git_obj / "pack-test.idx"
        pack_file.write_bytes(b"pack")
        os.chmod(pack_file, stat.S_IREAD)
        (target / "app.py").write_text("x = 1\n", encoding="utf-8")
        created_paths.append(target.parent)
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_clone)
    monkeypatch.setattr("core.repository.extract_git_metadata", lambda _p: ("abc123", "main"))

    manager = RepositoryManager()
    with pytest.raises(RuntimeError, match="downstream failure"):
        with manager.temporary_clone("https://github.com/octocat/Hello-World") as (repo_dir, info):
            assert repo_dir.exists()
            assert info.commit_sha == "abc123"
            assert info.branch == "main"
            raise RuntimeError("downstream failure")

    assert len(created_paths) == 1
    assert not created_paths[0].exists()


def test_extract_git_metadata_from_local_git_repo(tmp_path: Path) -> None:
    repo = tmp_path / "local_repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    (repo / "main.py").write_text("print('hi')\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "main.py"], check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=CodeDNA",
            "-c",
            "user.email=codedna@example.com",
            "commit",
            "-m",
            "Initial commit",
        ],
        check=True,
        capture_output=True,
    )

    sha, branch = extract_git_metadata(repo)
    assert sha is not None and len(sha) == 40
    assert branch in ("main", "master")

    remove_directory_force(repo)
    assert not repo.exists()


def test_sparse_python_clone_flags_and_partial_clone_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cmd_plain = build_clone_command("git", "https://github.com/octocat/repo.git", Path("C:/tmp/repo"))
    assert "--no-tags" in cmd_plain
    assert "--filter=blob:none" not in cmd_plain

    cmd_sparse = build_clone_command(
        "git",
        "https://github.com/octocat/repo.git",
        Path("C:/tmp/repo"),
        python_sparse=True,
    )
    assert "--no-tags" in cmd_sparse
    assert "--filter=blob:none" in cmd_sparse
    assert "--no-checkout" in cmd_sparse

    monkeypatch.setattr("core.repository.verify_git_available", lambda: "git")
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        if "--filter=blob:none" in cmd:
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=128,
                stdout="",
                stderr="fatal: remote does not support filtering",
            )
        target = Path(cmd[-1])
        target.mkdir(parents=True, exist_ok=True)
        (target / "app.py").write_text("x = 1\n", encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr("core.repository.extract_git_metadata", lambda _p: ("sha123", "main"))

    manager = RepositoryManager(python_only_sparse=True)
    cloned_dir, info = manager.clone_repository("https://github.com/octocat/Hello-World", tmp_path)
    assert (cloned_dir / "app.py").exists()
    assert info.commit_sha == "sha123"
    assert len(calls) == 2
    assert "--filter=blob:none" in calls[0]
    assert "--filter=blob:none" not in calls[1]
