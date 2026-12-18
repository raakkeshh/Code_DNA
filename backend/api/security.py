"""Security helpers: path containment, safe archive extraction, rate limiting, and auth."""

from __future__ import annotations

from collections import deque
import hmac
import io
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tarfile
import threading
import time
import zipfile

from fastapi import HTTPException, Request, status

REPO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
USER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
MAX_ARCHIVE_COMPRESSION_RATIO = 50.0


class ArchiveValidationError(ValueError):
    """Raised when an uploaded repository archive fails security or limit checks."""


def validate_repo_id(repo_id: str) -> str:
    """Validate repository identifier to prevent path traversal."""
    cleaned = (repo_id or "").strip()
    if not REPO_ID_RE.fullmatch(cleaned) or ".." in cleaned:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid repository identifier.",
        )
    return cleaned


def validate_job_id(job_id: str) -> str:
    """Validate background job identifier."""
    cleaned = (job_id or "").strip()
    if not JOB_ID_RE.fullmatch(cleaned):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid job identifier.",
        )
    return cleaned


def slugify_repo_id(raw_name: str, fallback: str = "repository") -> str:
    """Create a deterministic, URL-safe, traversal-free repository slug."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (raw_name or "").strip()).strip(".-")
    cleaned = re.sub(r"\.{2,}", ".", cleaned).strip(".")
    if not cleaned:
        cleaned = fallback
    return cleaned[:48]


def validate_user_id(user_id: str) -> str:
    """Validate user identifier before constructing storage paths."""
    cleaned = (user_id or "").strip()
    if not USER_ID_RE.fullmatch(cleaned) or ".." in cleaned:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid user identifier.",
        )
    return cleaned


def safe_repo_dir(storage_dir: Path, repo_id: str, owner_id: str = "") -> Path:
    """Resolve an isolated project directory inside `<storage_dir>/users/<owner_id>/projects/<repo_id>`."""
    valid_repo = validate_repo_id(repo_id)
    if owner_id:
        valid_owner = validate_user_id(owner_id)
        projects_root = (storage_dir / "users" / valid_owner / "projects").resolve()
        target = (projects_root / valid_repo).resolve()
        if not target.is_relative_to(projects_root) or target == projects_root:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Project path escapes user storage boundary.",
            )
        return target

    repos_root = (storage_dir / "repositories").resolve()
    target = (repos_root / valid_repo).resolve()
    if not target.is_relative_to(repos_root) or target == repos_root:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Repository path escapes storage boundary.",
        )
    return target


def project_subpaths(project_dir: Path) -> dict[str, Path]:
    """Return structured per-project subdirectories."""
    return {
        "repository": project_dir / "repository",
        "analysis": project_dir / "analysis",
        "graphs": project_dir / "graphs",
        "quality": project_dir / "quality",
        "indexes": project_dir / "indexes",
        "temporary": project_dir / "temporary",
    }


def normalize_archive_member_path(raw_name: str) -> PurePosixPath | None:
    """Normalize and reject absolute, traversal, or control-character archive paths."""
    if not raw_name or "\x00" in raw_name:
        raise ArchiveValidationError("Archive entry contains null or empty path.")
    normalized = raw_name.replace("\\", "/").lstrip("/")
    if not normalized or normalized.endswith("/"):
        return None
    if re.match(r"^[A-Za-z]:", normalized):
        raise ArchiveValidationError(f"Drive-prefixed archive path rejected: {raw_name!r}")
    parts = [p for p in normalized.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        raise ArchiveValidationError(f"Path traversal archive entry rejected: {raw_name!r}")
    return PurePosixPath(*parts)


def _strip_single_root_folder(rel_paths: list[PurePosixPath]) -> bool:
    """Return True if all entries share a single non-empty top-level directory."""
    if not rel_paths:
        return False
    first_parts = {p.parts[0] for p in rel_paths if len(p.parts) >= 2}
    single_file_top = any(len(p.parts) == 1 for p in rel_paths)
    return len(first_parts) == 1 and not single_file_top


def safe_extract_archive(
    archive_bytes: bytes,
    filename: str,
    dest_dir: Path,
    *,
    max_archive_bytes: int = 20 * 1024 * 1024,
    max_total_bytes: int = 50 * 1024 * 1024,
    max_files: int = 5_000,
    max_file_bytes: int = 1 * 1024 * 1024,
) -> tuple[int, int]:
    """Safely extract a validated `.zip` archive without symlinks, traversal, or zip bombs.

    Returns ``(extracted_file_count, extracted_total_bytes)``.
    """
    if len(archive_bytes) == 0:
        raise ArchiveValidationError("Uploaded archive is empty.")
    if len(archive_bytes) > max_archive_bytes:
        raise ArchiveValidationError(
            f"Archive size ({len(archive_bytes)} bytes) exceeds {max_archive_bytes} byte limit."
        )

    lower_name = (filename or "").lower()
    if not lower_name.endswith(".zip"):
        raise ArchiveValidationError(
            "Only ZIP archives (.zip) are supported. Compress your project into a .zip file before uploading."
        )
    if not zipfile.is_zipfile(io.BytesIO(archive_bytes)):
        raise ArchiveValidationError(
            "Invalid or corrupted ZIP archive. Upload a valid .zip file."
        )

    dest_resolved = dest_dir.resolve()
    dest_resolved.mkdir(parents=True, exist_ok=True)

    extracted_entries: list[tuple[PurePosixPath, bytes]] = []
    running_bytes = 0

    try:
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
            infos = zf.infolist()
            if len(infos) > max_files * 2:
                raise ArchiveValidationError(
                    f"Archive entry count ({len(infos)}) exceeds safety bound."
                )
            for info in infos:
                if info.is_dir():
                    continue
                mode = (info.external_attr >> 16) & 0o170000
                if mode == stat.S_IFLNK:
                    raise ArchiveValidationError(
                        f"Symbolic link rejected in archive: {info.filename!r}"
                    )
                rel = normalize_archive_member_path(info.filename)
                if rel is None:
                    continue
                if info.file_size > max_file_bytes:
                    raise ArchiveValidationError(
                        f"File '{rel}' ({info.file_size} bytes) exceeds {max_file_bytes} byte limit."
                    )
                if (
                    info.compress_size > 0
                    and info.file_size > max(64 * 1024, info.compress_size * MAX_ARCHIVE_COMPRESSION_RATIO)
                ):
                    raise ArchiveValidationError(
                        f"Decompression ratio check triggered on '{rel}'."
                    )

                chunks: list[bytes] = []
                read_size = 0
                with zf.open(info, "r") as member_fp:
                    while True:
                        buf = member_fp.read(65536)
                        if not buf:
                            break
                        read_size += len(buf)
                        if read_size > max_file_bytes:
                            raise ArchiveValidationError(
                                f"Decompressed size of '{rel}' exceeds {max_file_bytes} bytes."
                            )
                        if running_bytes + read_size > max_total_bytes:
                            raise ArchiveValidationError(
                                f"Total extracted archive size exceeds {max_total_bytes} byte limit."
                            )
                        chunks.append(buf)
                running_bytes += read_size
                if len(extracted_entries) + 1 > max_files:
                    raise ArchiveValidationError(
                        f"Archive file count exceeds {max_files} limit."
                    )
                extracted_entries.append((rel, b"".join(chunks)))
    except zipfile.BadZipFile as exc:
        raise ArchiveValidationError(f"Invalid ZIP archive: {exc}") from exc

    if not extracted_entries:
        raise ArchiveValidationError("Archive contains no extractable files.")

    strip_root = _strip_single_root_folder([rel for rel, _ in extracted_entries])
    written_files = 0
    for rel, content in extracted_entries:
        rel_effective = PurePosixPath(*rel.parts[1:]) if strip_root else rel
        target = (dest_resolved / Path(*rel_effective.parts)).resolve()
        if not target.is_relative_to(dest_resolved):
            raise ArchiveValidationError(f"Extracted path escaped destination root: {rel_effective}")
        target.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644), "wb") as out:
            out.write(content)
        written_files += 1

    return written_files, running_bytes


class SlidingWindowRateLimiter:
    """Thread-safe sliding-window rate limiter keyed by client IP."""

    def __init__(self, max_requests: int = 30, window_seconds: float = 60.0) -> None:
        self.max_requests = max(1, max_requests)
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def check(
        self,
        request: Request,
        bucket_prefix: str = "default",
        *,
        max_requests: int | None = None,
    ) -> None:
        """Record a request timestamp or raise HTTP 429 when rate limit is exceeded."""
        limit = max(1, max_requests if max_requests is not None else self.max_requests)
        client_host = request.client.host if request.client else "unknown"
        key = f"{bucket_prefix}:{client_host}"
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            q = self._buckets.setdefault(key, deque())
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= limit:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Rate limit exceeded. Retry shortly.",
                    headers={"Retry-After": str(int(self.window_seconds))},
                )
            q.append(now)


def verify_api_token(request: Request, configured_token: str | None) -> None:
    """Require Bearer/X-API-Key authentication when CODEDNA_API_TOKEN is configured."""
    if not configured_token:
        return
    auth_header = request.headers.get("Authorization", "")
    supplied = ""
    if auth_header.lower().startswith("bearer "):
        supplied = auth_header[7:].strip()
    elif request.headers.get("X-API-Key"):
        supplied = request.headers.get("X-API-Key", "").strip()

    if not supplied or not hmac.compare_digest(supplied, configured_token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required for this CodeDNA deployment.",
            headers={"WWW-Authenticate": "Bearer"},
        )
