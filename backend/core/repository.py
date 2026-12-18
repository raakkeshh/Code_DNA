"""Repository validation, isolated cloning, and metadata extraction (Module 1).

Note on Security Boundaries:
    URL validation checks syntactic format only; network accessibility and
    existence are only verified during ``git clone``. The safeguards here
    (``shell=False``, sanitized environment, disabled hooks/LFS/symlinks,
    timeouts, and post-clone size checks) mitigate common injection and
    accidental-execution risks, but do not replace OS or container isolation
    for multi-tenant production services.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import time
from typing import Iterator
from urllib.parse import unquote, urlsplit

from core.models import RepositoryInfo

DEFAULT_CLONE_TIMEOUT_SECONDS = 120
DEFAULT_MAX_CLONE_DISK_BYTES = 200 * 1024 * 1024  # 200 MiB soft post-clone check

# GitHub owner: 1-39 alphanumeric/hyphen chars, no leading/trailing hyphen or '--'.
_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$")
# GitHub repository name: alphanumeric, '.', '_', '-', not '.' or '..'.
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")

_SAFE_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "TEMP",
    "TMP",
    "TMPDIR",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "LOCALAPPDATA",
    "LANG",
    "LC_ALL",
)


class RepositoryError(Exception):
    """Base exception for Module 1 repository ingestion failures."""


class InvalidGitHubURLError(RepositoryError, ValueError):
    """Raised when a supplied GitHub repository URL fails syntactic validation."""


class GitNotAvailableError(RepositoryError):
    """Raised when the ``git`` executable cannot be located or invoked."""


class RepositoryCloneError(RepositoryError):
    """Raised when cloning a remote repository fails, times out, or exceeds limits."""


@dataclass(frozen=True, slots=True)
class ValidatedGitHubURL:
    """Normalized components extracted from a valid GitHub HTTPS repository URL."""

    owner: str
    name: str
    normalized_url: str
    clone_url: str


def validate_github_url(url: str) -> ValidatedGitHubURL:
    """Validate and normalize a public HTTPS GitHub repository URL.

    This checks URL syntax only; it does not verify that the repository exists
    or is publicly reachable over the network.
    """
    if not isinstance(url, str) or not url.strip():
        raise InvalidGitHubURLError("GitHub URL must be a non-empty string.")

    raw = url.strip()
    if any(ch.isspace() or ord(ch) < 32 for ch in raw) or "\\" in raw:
        raise InvalidGitHubURLError("GitHub URL contains invalid whitespace or control characters.")

    parsed = urlsplit(raw)

    if parsed.scheme.lower() != "https":
        raise InvalidGitHubURLError("Only HTTPS GitHub repository URLs are supported.")

    if parsed.username is not None or parsed.password is not None:
        raise InvalidGitHubURLError("Embedded credentials in URLs are not permitted.")

    if parsed.port is not None:
        raise InvalidGitHubURLError("Custom ports are not permitted in GitHub URLs.")

    if parsed.netloc.lower() != "github.com":
        raise InvalidGitHubURLError("Only exact hostname 'github.com' is permitted.")

    if parsed.query or parsed.fragment:
        raise InvalidGitHubURLError("Query parameters and URL fragments are not permitted.")

    # Reject percent-encoded characters or path traversal segments to avoid ambiguity.
    if "%" in parsed.path or unquote(parsed.path) != parsed.path:
        raise InvalidGitHubURLError("Percent-encoded characters in GitHub URL path are not permitted.")

    segments = [seg for seg in parsed.path.split("/") if seg]
    if len(segments) != 2:
        raise InvalidGitHubURLError(
            "GitHub URL must point directly to a repository (https://github.com/<owner>/<repo>)."
        )

    owner, repo_segment = segments
    if repo_segment.endswith(".git"):
        repo_name = repo_segment[:-4]
    else:
        repo_name = repo_segment

    if not _OWNER_RE.match(owner):
        raise InvalidGitHubURLError(f"Invalid GitHub repository owner name: {owner!r}.")

    if (
        not repo_name
        or repo_name in (".", "..")
        or repo_name.endswith(".")
        or not _REPO_RE.match(repo_name)
    ):
        raise InvalidGitHubURLError(f"Invalid GitHub repository name: {repo_name!r}.")

    normalized_url = f"https://github.com/{owner}/{repo_name}"
    clone_url = f"{normalized_url}.git"
    return ValidatedGitHubURL(
        owner=owner,
        name=repo_name,
        normalized_url=normalized_url,
        clone_url=clone_url,
    )


def verify_git_available() -> str:
    """Ensure ``git`` is installed and callable, returning its executable path."""
    git_exe = shutil.which("git")
    if not git_exe:
        raise GitNotAvailableError(
            "Git executable was not found in PATH. Please install Git to clone repositories."
        )

    try:
        completed = subprocess.run(
            [git_exe, "--version"],
            capture_output=True,
            text=True,
            shell=False,
            timeout=10,
            env=build_sanitized_git_env(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise GitNotAvailableError(f"Failed to execute Git: {exc}") from exc

    if completed.returncode != 0:
        raise GitNotAvailableError(
            f"Git returned non-zero status ({completed.returncode}): {completed.stderr.strip()}"
        )
    return git_exe


def build_sanitized_git_env() -> dict[str, str]:
    """Construct a minimal environment dict for Git child processes."""
    env: dict[str, str] = {}
    for key in _SAFE_ENV_KEYS:
        value = os.environ.get(key)
        if value is not None:
            env[key] = value

    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ASKPASS"] = ""
    env["GIT_LFS_SKIP_SMUDGE"] = "1"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    return env


def build_clone_command(
    git_exe: str,
    clone_url: str,
    target_dir: Path,
    *,
    python_sparse: bool = False,
) -> list[str]:
    """Build a hardened ``git clone`` argument list (never uses a shell string)."""
    cmd = [
        git_exe,
        "-c",
        f"core.hooksPath={os.devnull}",
        "-c",
        "core.symlinks=false",
        "-c",
        "credential.helper=",
        "-c",
        "filter.lfs.smudge=",
        "-c",
        "filter.lfs.process=",
        "-c",
        "filter.lfs.required=false",
        "clone",
        "--depth",
        "1",
        "--no-recurse-submodules",
        "--single-branch",
        "--no-tags",
    ]
    if python_sparse:
        cmd.extend(["--filter=blob:none", "--no-checkout"])
    cmd.extend(["--", clone_url, str(target_dir)])
    return cmd


def _handle_remove_readonly(func, path: str, _exc_info) -> None:
    """Clear read-only attributes on Windows (common in ``.git/objects``) before retry."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def remove_directory_force(path: Path) -> None:
    """Recursively delete a directory safely, including read-only Git files."""
    if path.exists():
        shutil.rmtree(path, onerror=_handle_remove_readonly)


def _compute_directory_size_bytes(root: Path) -> int:
    """Compute total regular file bytes under ``root`` without following symlinks."""
    total = 0
    for dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
        for filename in filenames:
            candidate = Path(dirpath) / filename
            try:
                if not candidate.is_symlink():
                    total += candidate.stat().st_size
            except OSError:
                continue
    return total


def extract_git_metadata(repo_dir: Path) -> tuple[str | None, str | None]:
    """Extract HEAD commit SHA and branch name from a Git working tree."""
    git_exe = shutil.which("git")
    if not git_exe or not (repo_dir / ".git").exists():
        return None, None

    env = build_sanitized_git_env()
    commit_sha: str | None = None
    branch: str | None = None

    try:
        sha_proc = subprocess.run(
            [git_exe, "-C", str(repo_dir), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            shell=False,
            timeout=10,
            env=env,
        )
        if sha_proc.returncode == 0:
            commit_sha = sha_proc.stdout.strip() or None

        branch_proc = subprocess.run(
            [git_exe, "-C", str(repo_dir), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            shell=False,
            timeout=10,
            env=env,
        )
        if branch_proc.returncode == 0:
            raw_branch = branch_proc.stdout.strip()
            if raw_branch and raw_branch != "HEAD":
                branch = raw_branch
            else:
                sym_proc = subprocess.run(
                    [git_exe, "-C", str(repo_dir), "symbolic-ref", "--short", "HEAD"],
                    capture_output=True,
                    text=True,
                    shell=False,
                    timeout=10,
                    env=env,
                )
                if sym_proc.returncode == 0:
                    branch = sym_proc.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return commit_sha, branch

    return commit_sha, branch


def _classify_git_clone_error(stderr: str, returncode: int) -> str:
    """Translate raw Git stderr into a clear user-facing error message."""
    lowered = stderr.lower()
    if "authentication failed" in lowered or "could not read username" in lowered:
        return "Repository requires authentication (private or inaccessible repository)."
    if "repository not found" in lowered or "not found" in lowered:
        return "Repository was not found or is private."
    if "could not resolve host" in lowered or "unable to access" in lowered:
        return f"Network error while accessing GitHub: {stderr.strip()}"
    return f"Git clone failed with exit code {returncode}: {stderr.strip() or 'unknown error'}"


class RepositoryManager:
    """Manages safe GitHub cloning, isolated workspaces, and Git metadata."""

    def __init__(
        self,
        clone_timeout_seconds: int = DEFAULT_CLONE_TIMEOUT_SECONDS,
        max_clone_disk_bytes: int = DEFAULT_MAX_CLONE_DISK_BYTES,
        python_only_sparse: bool = True,
    ) -> None:
        if clone_timeout_seconds <= 0:
            raise ValueError("clone_timeout_seconds must be a positive integer.")
        if max_clone_disk_bytes <= 0:
            raise ValueError("max_clone_disk_bytes must be a positive integer.")

        self.clone_timeout_seconds = clone_timeout_seconds
        self.max_clone_disk_bytes = max_clone_disk_bytes
        self.python_only_sparse = python_only_sparse

    def clone_repository(
        self,
        github_url: str,
        destination_dir: Path,
    ) -> tuple[Path, RepositoryInfo]:
        """Validate ``github_url`` and shallow-clone into ``destination_dir``."""
        validated = validate_github_url(github_url)
        git_exe = verify_git_available()

        target_dir = destination_dir / validated.name
        git_env = build_sanitized_git_env()
        started = time.monotonic()

        def _remaining_timeout() -> float:
            rem = self.clone_timeout_seconds - (time.monotonic() - started)
            if rem <= 0:
                raise subprocess.TimeoutExpired(cmd=["git", "clone"], timeout=self.clone_timeout_seconds)
            return rem

        use_sparse = self.python_only_sparse
        command = build_clone_command(
            git_exe,
            validated.clone_url,
            target_dir,
            python_sparse=use_sparse,
        )

        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                shell=False,
                timeout=_remaining_timeout(),
                env=git_env,
            )
            # Graceful fallback if remote Git server rejects partial clone (--filter=blob:none).
            if (
                completed.returncode != 0
                and use_sparse
                and any(
                    hint in completed.stderr.lower()
                    for hint in ("filter", "partial clone", "does not support", "filtering")
                )
            ):
                remove_directory_force(target_dir)
                use_sparse = False
                command = build_clone_command(
                    git_exe,
                    validated.clone_url,
                    target_dir,
                    python_sparse=False,
                )
                completed = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    shell=False,
                    timeout=_remaining_timeout(),
                    env=git_env,
                )

            if completed.returncode != 0:
                remove_directory_force(target_dir)
                raise RepositoryCloneError(
                    _classify_git_clone_error(completed.stderr, completed.returncode)
                )

            # Check out only Python files when partial clone created a real Git working tree.
            if use_sparse and (target_dir / ".git" / "HEAD").is_file():
                for subcmd in (
                    [git_exe, "-C", str(target_dir), "sparse-checkout", "init", "--no-cone"],
                    [git_exe, "-C", str(target_dir), "sparse-checkout", "set", "/**/*.py", "/*.py"],
                    [git_exe, "-C", str(target_dir), "checkout", "HEAD"],
                ):
                    step_proc = subprocess.run(
                        subcmd,
                        capture_output=True,
                        text=True,
                        shell=False,
                        timeout=_remaining_timeout(),
                        env=git_env,
                    )
                    if step_proc.returncode != 0:
                        remove_directory_force(target_dir)
                        raise RepositoryCloneError(
                            _classify_git_clone_error(step_proc.stderr, step_proc.returncode)
                        )
        except subprocess.TimeoutExpired as exc:
            remove_directory_force(target_dir)
            raise RepositoryCloneError(
                f"Cloning timed out after {self.clone_timeout_seconds} seconds."
            ) from exc
        except OSError as exc:
            remove_directory_force(target_dir)
            raise RepositoryCloneError(f"Failed to launch Git clone: {exc}") from exc

        disk_bytes = _compute_directory_size_bytes(target_dir)
        if disk_bytes > self.max_clone_disk_bytes:
            remove_directory_force(target_dir)
            raise RepositoryCloneError(
                f"Cloned repository disk usage ({disk_bytes} bytes) exceeds limit of "
                f"{self.max_clone_disk_bytes} bytes."
            )

        commit_sha, branch = extract_git_metadata(target_dir)
        repo_info = RepositoryInfo(
            name=validated.name,
            owner=validated.owner,
            url=validated.normalized_url,
            commit_sha=commit_sha,
            branch=branch,
            ingested_at=datetime.now(timezone.utc).isoformat(),
            cloned_disk_bytes=disk_bytes,
        )
        return target_dir, repo_info

    @contextmanager
    def temporary_clone(self, github_url: str) -> Iterator[tuple[Path, RepositoryInfo]]:
        """Clone a GitHub repository into an isolated temp workspace and clean up."""
        temp_dir = Path(tempfile.mkdtemp(prefix="codedna_repo_"))
        try:
            repo_dir, repo_info = self.clone_repository(github_url, temp_dir)
            yield repo_dir, repo_info
        finally:
            remove_directory_force(temp_dir)

    def inspect_local_repository(self, local_path: str | Path) -> tuple[Path, RepositoryInfo]:
        """Validate a local repository directory and extract available metadata."""
        candidate = Path(local_path)
        if candidate.is_symlink():
            raise RepositoryError("Local repository root must not be a symbolic link.")
        if not candidate.exists() or not candidate.is_dir():
            raise RepositoryError(f"Local repository directory does not exist: {local_path}")

        resolved = candidate.resolve()
        commit_sha, branch = extract_git_metadata(resolved)
        repo_info = RepositoryInfo(
            name=resolved.name,
            owner="local",
            url=f"local://{resolved.name}",
            commit_sha=commit_sha,
            branch=branch,
            ingested_at=datetime.now(timezone.utc).isoformat(),
        )
        return resolved, repo_info
