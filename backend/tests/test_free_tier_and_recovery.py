"""Tests for 512MB free-tier lexical retrieval, independent stages, MongoDB job recovery, and ephemeral storage recovery."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import shutil
import sys
import time
import zipfile

from fastapi.testclient import TestClient
import mongomock
import numpy as np
import pytest

from api.app import create_app
from api.config import APIConfig
from api.schemas import JobRecord, JobStageProgress, RepositoryRecord


class _FailingEmbedder:
    @property
    def model_name(self) -> str:
        return "failing-minilm"

    @property
    def model_revision(self) -> str | None:
        return "v1"

    @property
    def dimension(self) -> int:
        return 384

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        raise MemoryError("Simulated 512MB OOM during PyTorch embedding generation")

    def embed_query(self, query: str) -> np.ndarray:
        raise MemoryError("Simulated 512MB OOM")


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _wait_job(client: TestClient, job_id: str) -> dict:
    for _ in range(150):
        res = client.get(f"/api/jobs/{job_id}")
        assert res.status_code == 200
        body = res.json()
        if body["status"] in ("completed", "failed"):
            return body
        time.sleep(0.03)
    raise AssertionError(f"Job {job_id} did not finish")


def test_lexical_mode_zero_ml_imports_and_production_defaults(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Verify production config defaults cleanly to lightweight lexical mode
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("CODEDNA_RETRIEVAL_MODE", raising=False)
    monkeypatch.delenv("CODEDNA_MAX_CONCURRENT_JOBS", raising=False)
    monkeypatch.delenv("CODEDNA_MAX_CACHED_REPOS", raising=False)
    monkeypatch.setenv("STORAGE_ROOT", str(tmp_path / "prod_data"))
    prod_cfg = APIConfig.from_env(dotenv_path=tmp_path / "missing.env")
    assert prod_cfg.retrieval_mode == "lexical"
    assert prod_cfg.max_concurrent_jobs == 1
    assert prod_cfg.max_cached_repos == 1

    # Poison torch & sentence_transformers in sys.modules to guarantee lexical mode never imports them
    for heavy_mod in ("torch", "sentence_transformers", "transformers", "faiss"):
        if heavy_mod not in sys.modules:
            monkeypatch.setitem(sys.modules, heavy_mod, None)  # type: ignore[arg-type]

    cfg = APIConfig(
        storage_dir=tmp_path / "data",
        cookie_secure=False,
        retrieval_mode="lexical",
        max_cached_repos=1,
    )
    app = create_app(cfg, embedder=None, mongo_client=mongomock.MongoClient())

    # Realistic multi-file codebase archive
    sample_zip = _zip_bytes(
        {
            "app/__init__.py": b"",
            "app/auth/tokens.py": (
                b'def verify_session_hmac(token: str, secret: str) -> bool:\n'
                b'    """Verify HMAC-SHA256 session cookie token."""\n'
                b'    return bool(token and secret)\n'
            ),
            "app/services/users.py": (
                b"from app.auth.tokens import verify_session_hmac\n\n"
                b"def load_authenticated_user(tok: str) -> str:\n"
                b"    if verify_session_hmac(tok, 'sec'):\n"
                b"        return 'ok'\n"
                b"    return 'anon'\n"
            ),
            "app/routes.py": (
                b"from app.services.users import load_authenticated_user\n\n"
                b"def handle_profile(tok: str) -> str:\n"
                b"    return load_authenticated_user(tok)\n"
            ),
        }
    )

    with TestClient(app) as client:
        reg = client.post(
            "/api/auth/register",
            json={"name": "Lex User", "email": "lex@example.com", "password": "StrongPassword1!"},
        ).json()
        headers = {"X-CSRF-Token": reg["csrf_token"]}
        uid = reg["user"]["user_id"]

        up = client.post(
            "/api/repositories/upload",
            headers=headers,
            files={"file": ("app.zip", sample_zip, "application/zip")},
            data={"name": "lex_app", "auto_analyze": "true"},
        )
        assert up.status_code == 201
        repo_id = up.json()["repository"]["repo_id"]
        job_res = _wait_job(client, up.json()["job"]["job_id"])
        assert job_res["status"] == "completed"

        # Verify manifest & no embeddings.npy / index.faiss on disk
        idx_dir = cfg.storage_dir / "users" / uid / "projects" / repo_id / "indexes"
        assert (idx_dir / "manifest.json").is_file()
        assert (idx_dir / "chunks.json").is_file()
        assert not (idx_dir / "embeddings.npy").exists()
        assert not (idx_dir / "index.faiss").exists()

        ov = client.get(f"/api/repositories/{repo_id}/overview").json()
        assert ov["repository"]["stats"]["search_mode"] == "lexical_only"
        assert ov["repository"]["stats"]["indexed_chunks_count"] > 0

        # Search transparently uses lexical BM25 and omits fake semantic similarity scores
        srch = client.post(
            f"/api/repositories/{repo_id}/search",
            headers=headers,
            json={"query": "verify session hmac cookie", "mode": "hybrid", "top_k": 5},
        )
        assert srch.status_code == 200
        sbody = srch.json()
        assert sbody["search_mode"] == "lexical"
        assert sbody["index_backend"] == "lexical"
        assert sbody["results"][0]["file_path"] == "auth/tokens.py"
        assert sbody["results"][0]["semantic_similarity"] is None
        assert any("lexical" in lim.lower() for lim in sbody["limitations"])

        # RAG Ask CodeDNA works cleanly in lexical mode with citations
        ask = client.post(
            f"/api/repositories/{repo_id}/ask",
            headers=headers,
            json={"question": "How does verify_session_hmac work?", "provider": "mock"},
        )
        assert ask.status_code == 200
        assert ask.json()["status"] == "success"
        assert ask.json()["citations"]


def test_embedding_failure_does_not_block_static_analysis_and_falls_back_to_lexical(tmp_path) -> None:
    cfg = APIConfig(
        storage_dir=tmp_path / "data",
        cookie_secure=False,
        retrieval_mode="semantic",
    )
    app = create_app(cfg, embedder=_FailingEmbedder(), mongo_client=mongomock.MongoClient())

    sample_zip = _zip_bytes(
        {
            "pkg/core_logic.py": b"def compute_tax(amount: float) -> float:\n    return amount * 0.2\n",
            "pkg/billing.py": b"from core_logic import compute_tax\n\ndef invoice(x: float) -> float:\n    return compute_tax(x)\n",
        }
    )

    with TestClient(app) as client:
        reg = client.post(
            "/api/auth/register",
            json={"name": "Fallback User", "email": "fb@example.com", "password": "StrongPassword1!"},
        ).json()
        headers = {"X-CSRF-Token": reg["csrf_token"]}

        up = client.post(
            "/api/repositories/upload",
            headers=headers,
            files={"file": ("pkg.zip", sample_zip, "application/zip")},
            data={"name": "fb_pkg", "auto_analyze": "true"},
        )
        assert up.status_code == 201
        repo_id = up.json()["repository"]["repo_id"]
        job_res = _wait_job(client, up.json()["job"]["job_id"])
        assert job_res["status"] == "completed"

        repo = client.get(f"/api/repositories/{repo_id}").json()
        assert repo["status"] == "ready"
        assert repo["stats"]["search_mode"] == "lexical_fallback"
        assert any("lexical" in w.lower() for w in repo["warnings"])

        # All core static modules work independently
        assert client.get(f"/api/repositories/{repo_id}/overview").status_code == 200
        assert client.get(f"/api/repositories/{repo_id}/files").status_code == 200
        assert client.get(f"/api/repositories/{repo_id}/graph").status_code == 200
        assert client.get(f"/api/repositories/{repo_id}/quality").status_code == 200
        assert (
            client.post(
                f"/api/repositories/{repo_id}/impact",
                headers=headers,
                json={"targets": ["core_logic.py"]},
            ).status_code
            == 200
        )
        srch = client.post(
            f"/api/repositories/{repo_id}/search",
            headers=headers,
            json={"query": "compute_tax", "mode": "hybrid"},
        )
        assert srch.status_code == 200
        assert srch.json()["results"][0]["file_path"] == "core_logic.py"


def test_mongodb_job_recovery_after_ephemeral_disk_wipe_and_stale_detection(tmp_path) -> None:
    cfg = APIConfig(
        storage_dir=tmp_path / "data",
        cookie_secure=False,
        retrieval_mode="lexical",
        stale_job_seconds=120,
    )
    mongo_client = mongomock.MongoClient()
    app1 = create_app(cfg, mongo_client=mongo_client)

    with TestClient(app1) as c1:
        reg = c1.post(
            "/api/auth/register",
            json={"name": "Recovery User", "email": "rec@example.com", "password": "StrongPassword1!"},
        ).json()
        uid = reg["user"]["user_id"]

    # Insert an analyzing repo + running job belonging to crashed prior process
    now = datetime.now(timezone.utc).isoformat()
    app1.state.store.save_repository(
        RepositoryRecord(
            repo_id="crashed-repo",
            owner_id=uid,
            name="crashed-repo",
            owner="octo",
            source_type="github",
            url="https://github.com/octo/crashed-repo",
            status="analyzing",
            last_job_id="job-oom-90pct",
            created_at=now,
            updated_at=now,
        )
    )
    app1.state.store.save_job(
        JobRecord(
            job_id="job-oom-90pct",
            repo_id="crashed-repo",
            status="running",
            current_stage="indexing",
            progress_percent=90,
            stage_history=[JobStageProgress(stage="indexing", progress_percent=90, message="Indexing...")],
            created_at=now,
            heartbeat_at=now,
        ),
        uid,
        worker_instance_id="dead-worker-0001",
    )

    # Wipe entire ephemeral storage directory before restarting app2!
    shutil.rmtree(cfg.storage_dir, ignore_errors=True)
    cfg.storage_dir.mkdir(parents=True, exist_ok=True)

    app2 = create_app(cfg, mongo_client=mongo_client)
    recovered_job = app2.state.store.get_job("job-oom-90pct", uid)
    assert recovered_job.status == "failed"
    assert "interrupted" in (recovered_job.error or "").lower()

    recovered_repo = app2.state.store.get_repository("crashed-repo", uid)
    assert recovered_repo.status == "failed"

    # Also test runtime stale heartbeat detection
    old_ts = (datetime.now(timezone.utc) - timedelta(seconds=600)).isoformat()
    app2.state.store.save_job(
        JobRecord(
            job_id="job-stale-hb",
            repo_id="crashed-repo",
            status="running",
            current_stage="parsing",
            progress_percent=42,
            created_at=old_ts,
            heartbeat_at=old_ts,
        ),
        uid,
    )
    stale_job = app2.state.store.get_job("job-stale-hb", uid)
    assert stale_job.status == "failed"


def test_ephemeral_storage_recovery_for_github_and_zip_reupload(tmp_path) -> None:
    cfg = APIConfig(
        storage_dir=tmp_path / "data",
        cookie_secure=False,
        retrieval_mode="lexical",
    )
    mongo_client = mongomock.MongoClient()
    app = create_app(cfg, mongo_client=mongo_client)

    zip_v1 = _zip_bytes({"pkg/hello.py": b"def greet():\n    return 'hi'\n"})
    zip_v2 = _zip_bytes({"pkg/hello.py": b"def greet_v2():\n    return 'hello v2'\n"})

    with TestClient(app) as alice, TestClient(app) as bob:
        ra = alice.post(
            "/api/auth/register",
            json={"name": "Alice", "email": "alice.eph@example.com", "password": "StrongPassword1!"},
        ).json()
        rb = bob.post(
            "/api/auth/register",
            json={"name": "Bob", "email": "bob.eph@example.com", "password": "StrongPassword1!"},
        ).json()
        uid = ra["user"]["user_id"]
        a_hdr = {"X-CSRF-Token": ra["csrf_token"]}
        b_hdr = {"X-CSRF-Token": rb["csrf_token"]}

        up = alice.post(
            "/api/repositories/upload",
            headers=a_hdr,
            files={"file": ("v1.zip", zip_v1, "application/zip")},
            data={"name": "eph_zip", "auto_analyze": "true"},
        )
        assert up.status_code == 201
        zip_repo_id = up.json()["repository"]["repo_id"]
        assert _wait_job(alice, up.json()["job"]["job_id"])["status"] == "completed"

        # Register a 'ready' GitHub metadata record whose ephemeral files are missing
        now = datetime.now(timezone.utc).isoformat()
        app.state.store.save_repository(
            RepositoryRecord(
                repo_id="gh-wiped",
                owner_id=uid,
                name="gh-wiped",
                owner="octo",
                source_type="github",
                url="https://github.com/octo/gh-wiped",
                status="ready",
                created_at=now,
                updated_at=now,
            )
        )

        # Simulate ephemeral Render container restart wiping /app/data
        shutil.rmtree(cfg.storage_dir, ignore_errors=True)
        cfg.storage_dir.mkdir(parents=True, exist_ok=True)

        zip_meta = alice.get(f"/api/repositories/{zip_repo_id}").json()
        assert zip_meta["artifacts_available"] is False
        assert zip_meta["source_available"] is False
        assert zip_meta["recovery_action"] == "reupload_zip"

        gh_meta = alice.get("/api/repositories/gh-wiped").json()
        assert gh_meta["artifacts_available"] is False
        assert gh_meta["recovery_action"] == "reanalyze_github"

        # Attempting overview on wiped project returns clear 409 recovery guidance
        ov_wiped = alice.get(f"/api/repositories/{zip_repo_id}/overview")
        assert ov_wiped.status_code == 409
        assert "re-upload" in ov_wiped.json()["detail"].lower()

        # Attempting blind /analyze on wiped ZIP archive fails cleanly with 409
        bad_reanalyze = alice.post(f"/api/repositories/{zip_repo_id}/analyze", headers=a_hdr, json={})
        assert bad_reanalyze.status_code == 409

        # Cross-user isolation on /reupload
        bob_reup = bob.post(
            f"/api/repositories/{zip_repo_id}/reupload",
            headers=b_hdr,
            files={"file": ("v2.zip", zip_v2, "application/zip")},
        )
        assert bob_reup.status_code == 404

        # Owner re-uploads ZIP -> recovers and analyzes cleanly!
        reup = alice.post(
            f"/api/repositories/{zip_repo_id}/reupload",
            headers=a_hdr,
            files={"file": ("v2.zip", zip_v2, "application/zip")},
        )
        assert reup.status_code == 200
        assert _wait_job(alice, reup.json()["job"]["job_id"])["status"] == "completed"
        restored = alice.get(f"/api/repositories/{zip_repo_id}").json()
        assert restored["artifacts_available"] is True
        assert restored["recovery_action"] == "none"
        assert "greet_v2" in alice.get(f"/api/repositories/{zip_repo_id}/file", params={"path": "hello.py"}).json()["source_code"]
