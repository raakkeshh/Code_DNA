"""Integration, security, and background job tests for CodeDNA Module 8 FastAPI API."""

from __future__ import annotations

import io
import time
import zipfile

from fastapi.testclient import TestClient
import mongomock
import numpy as np

from api.app import create_app
from api.config import APIConfig


def _register_auth(
    client: TestClient,
    *,
    name: str = "Test Engineer",
    email: str = "engineer@example.com",
    password: str = "StrongPass123!",
    extra_headers: dict[str, str] | None = None,
) -> tuple[str, dict[str, str]]:
    res = client.post(
        "/api/auth/register",
        headers=extra_headers or {},
        json={"name": name, "email": email, "password": password},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    headers = dict(extra_headers or {})
    headers["X-CSRF-Token"] = body["csrf_token"]
    return body["user"]["user_id"], headers


class _APIMockEmbedder:
    _TERMS = [
        ("validate", "token", "hmac", "signature"),
        ("authenticate", "login", "session"),
        ("cycle", "circular", "dependency"),
        ("complexity", "cyclomatic", "branch"),
    ]

    @property
    def model_name(self) -> str:
        return "mock-api-minilm"

    @property
    def model_revision(self) -> str | None:
        return "v1"

    @property
    def dimension(self) -> int:
        return len(self._TERMS) + 1

    def _encode(self, text: str) -> np.ndarray:
        low = text.lower()
        vec = np.asarray(
            [float(sum(low.count(t) for t in grp)) for grp in self._TERMS] + [0.05],
            dtype=np.float32,
        )
        return vec / float(np.linalg.norm(vec))

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dimension), dtype=np.float32)
        return np.vstack([self._encode(t) for t in texts]).astype(np.float32)

    def embed_query(self, query: str) -> np.ndarray:
        return self._encode(query)


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _wait_for_job(
    client: TestClient,
    job_id: str,
    timeout: float = 15.0,
    headers: dict[str, str] | None = None,
) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = client.get(f"/api/jobs/{job_id}", headers=headers or {})
        assert res.status_code == 200
        body = res.json()
        if body["status"] in ("completed", "failed"):
            return body
        time.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not complete within {timeout}s")


def test_api_health_readiness_openapi_and_providers(tmp_path) -> None:
    cfg = APIConfig(storage_dir=tmp_path / "data", cookie_secure=False)
    app = create_app(cfg, embedder=_APIMockEmbedder(), mongo_client=mongomock.MongoClient())
    with TestClient(app) as client:
        assert client.get("/api/health").json()["status"] == "ok"
        ready = client.get("/api/ready")
        assert ready.status_code == 200
        assert ready.json()["storage_writable"] is True
        assert ready.json()["database_connected"] is True

        assert client.get("/api/providers/status").status_code == 401
        _register_auth(client, email="providers@example.com")
        prov = client.get("/api/providers/status")
        assert prov.status_code == 200
        assert prov.json()["allow_remote_llm"] is False
        assert "CODEDNA_LLM_API_KEY" not in prov.text

        schema = client.get("/openapi.json")
        assert schema.status_code == 200
        assert "/api/repositories/{repo_id}/impact" in schema.json()["paths"]
        assert "/api/auth/register" in schema.json()["paths"]


def test_end_to_end_upload_job_explorer_graph_impact_quality_search_rag_and_delete(tmp_path) -> None:
    cfg = APIConfig(storage_dir=tmp_path / "data", cookie_secure=False)
    app = create_app(cfg, embedder=_APIMockEmbedder(), mongo_client=mongomock.MongoClient())

    zip_bytes = _make_zip_bytes(
        {
            "demo_pkg/auth.py": (
                b'def validate_token(tok: str) -> bool:\n'
                b'    """Validate token string."""\n'
                b'    if not tok:\n'
                b'        return False\n'
                b'    return len(tok) > 3\n'
            ),
            "demo_pkg/service.py": (
                b"from auth import validate_token\n\n"
                b'def authenticate_user(tok: str) -> bool:\n'
                b'    """Login helper calling validate_token."""\n'
                b"    return validate_token(tok)\n"
            ),
            "demo_pkg/tests/test_auth.py": (
                b"from auth import validate_token\n\n"
                b"def test_ok():\n    assert validate_token('abcd')\n"
            ),
        }
    )

    with TestClient(app) as client:
        _uid, headers = _register_auth(client)
        up = client.post(
            "/api/repositories/upload",
            headers=headers,
            files={"file": ("demo_pkg.zip", zip_bytes, "application/zip")},
            data={"name": "demo_pkg", "auto_analyze": "true"},
        )
        assert up.status_code == 201
        repo = up.json()["repository"]
        job = up.json()["job"]
        repo_id = repo["repo_id"]
        assert job is not None

        final_job = _wait_for_job(client, job["job_id"])
        assert final_job["status"] == "completed"
        stages = [s["stage"] for s in final_job["stage_history"]]
        assert "cloning" in stages and "scanning" in stages and "parsing" in stages
        assert "graph_construction" in stages and "quality_analysis" in stages
        assert "indexing" in stages and "ready" in stages

        # Overview
        ov = client.get(f"/api/repositories/{repo_id}/overview")
        assert ov.status_code == 200
        assert ov.json()["repository"]["stats"]["total_python_files"] == 3
        assert ov.json()["repository"]["stats"]["indexed_chunks_count"] > 0

        # Code Explorer files & detail
        files_res = client.get(f"/api/repositories/{repo_id}/files")
        assert files_res.status_code == 200
        assert files_res.json()["total_files"] == 3

        fdetail = client.get(f"/api/repositories/{repo_id}/file", params={"path": "auth.py"})
        assert fdetail.status_code == 200
        assert "def validate_token" in fdetail.json()["source_code"]
        assert len(fdetail.json()["functions"]) == 1

        # Symbol directory
        syms = client.get(f"/api/repositories/{repo_id}/symbols", params={"search": "validate"})
        assert syms.status_code == 200
        assert any("validate_token" in s["qualified_name"] for s in syms.json()["symbols"])

        # Dependency Graph (file & symbol view)
        fg = client.get(f"/api/repositories/{repo_id}/graph", params={"view": "file"})
        assert fg.status_code == 200
        assert fg.json()["returned_nodes"] == 3
        assert fg.json()["returned_edges"] >= 1

        sg = client.get(f"/api/repositories/{repo_id}/graph", params={"view": "symbol"})
        assert sg.status_code == 200
        assert sg.json()["returned_nodes"] >= 2

        # Impact Analysis (M4)
        imp = client.post(
            f"/api/repositories/{repo_id}/impact",
            headers=headers,
            json={"targets": ["auth.validate_token"]},
        )
        assert imp.status_code == 200
        assert imp.json()["summary"]["direct_impacts"] >= 1
        assert len(imp.json()["subgraph"]["nodes"]) >= 2

        # Code Quality (M5)
        qual = client.get(f"/api/repositories/{repo_id}/quality")
        assert qual.status_code == 200
        assert qual.json()["summary"]["quality_score"] is not None

        # Semantic Search (M6)
        srch = client.post(
            f"/api/repositories/{repo_id}/search",
            headers=headers,
            json={
                "query": "validate token signature",
                "mode": "hybrid",
                "exclude_tests": True,
                "top_k": 5,
            },
        )
        assert srch.status_code == 200
        assert srch.json()["results"][0]["file_path"] == "auth.py"

        # RAG AI Assistant (M7 — verifies module2_ast AND all sources available!)
        ask = client.post(
            f"/api/repositories/{repo_id}/ask",
            headers=headers,
            json={"question": "What happens if auth.validate_token changes?", "provider": "mock"},
        )
        assert ask.status_code == 200
        ask_body = ask.json()
        assert ask_body["status"] == "success"
        assert "module2_ast" in ask_body["available_sources"]
        assert "module2_ast" not in ask_body["missing_sources"]
        assert ask_body["citations"]

        # Delete repository cleanly
        del_res = client.delete(f"/api/repositories/{repo_id}", headers=headers)
        assert del_res.status_code == 200
        assert client.get(f"/api/repositories/{repo_id}").status_code == 404


def test_api_security_isolation_traversal_zip_bomb_auth_and_rate_limit(tmp_path) -> None:
    cfg = APIConfig(
        storage_dir=tmp_path / "data",
        api_token="top-secret-token",
        rate_limit_expensive_per_min=3,
        max_extract_bytes=1024,
        allow_remote_llm=False,
        cookie_secure=False,
    )
    app = create_app(cfg, embedder=_APIMockEmbedder(), mongo_client=mongomock.MongoClient())

    with TestClient(app) as client:
        # Unauthenticated requests fail closed while /api/health stays open for probes
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/repositories").status_code == 401

        bearer = {"Authorization": "Bearer top-secret-token"}
        _uid, headers = _register_auth(client, extra_headers=bearer)

        # Reject invalid GitHub URL
        bad_url = client.post(
            "/api/repositories/github",
            headers=headers,
            json={"github_url": "http://evil.example.com/org/repo"},
        )
        assert bad_url.status_code == 400

        # Reject zip path traversal
        trav_zip = _make_zip_bytes({"../../evil.py": b"print('boom')"})
        bad_trav = client.post(
            "/api/repositories/upload",
            headers=headers,
            files={"file": ("trav.zip", trav_zip, "application/zip")},
        )
        assert bad_trav.status_code == 400
        assert "traversal" in bad_trav.json()["detail"].lower()

        # Reject oversized uncompressed payload (decompression bomb guard)
        bomb_zip = _make_zip_bytes({"a.py": b"x = 1\n" * 500})  # > 1024 bytes
        bad_bomb = client.post(
            "/api/repositories/upload",
            headers=headers,
            files={"file": ("bomb.zip", bomb_zip, "application/zip")},
        )
        assert bad_bomb.status_code == 400

        # Repository isolation + remote LLM opt-in check
        cfg.rate_limit_expensive_per_min = 10
        app.state.rate_limiter.max_requests = 10
        s1 = client.post(
            "/api/repositories/sample",
            headers=headers,
            params={"fixture": "search_project"},
        )
        assert s1.status_code == 201
        r1 = s1.json()["repository"]["repo_id"]
        _wait_for_job(client, s1.json()["job"]["job_id"], headers=headers)

        # Path traversal attempt in /file query parameter rejected
        assert (
            client.get(
                f"/api/repositories/{r1}/file",
                headers=headers,
                params={"path": "../../etc/passwd"},
            ).status_code
            == 400
        )

        # Remote OpenAI-compatible blocked unless backend sets CODEDNA_ALLOW_REMOTE=true
        remote_block = client.post(
            f"/api/repositories/{r1}/ask",
            headers=headers,
            json={"question": "Explain verify_token_signature", "provider": "openai_compatible"},
        )
        assert remote_block.status_code == 403

        # Rate limit triggers HTTP 429 cleanly after max_requests=2 on rag bucket
        app.state.rate_limiter.max_requests = 2
        for _ in range(2):
            ok_rag = client.post(
                f"/api/repositories/{r1}/ask",
                headers=headers,
                json={"question": "Explain verify_token_signature", "provider": "mock"},
            )
            assert ok_rag.status_code == 200
        limited = client.post(
            f"/api/repositories/{r1}/ask",
            headers=headers,
            json={"question": "Explain verify_token_signature", "provider": "mock"},
        )
        assert limited.status_code == 429


def test_zip_only_upload_and_multi_repository_isolation(tmp_path) -> None:
    import tarfile

    cfg = APIConfig(storage_dir=tmp_path / "data", cookie_secure=False)
    app = create_app(cfg, embedder=_APIMockEmbedder(), mongo_client=mongomock.MongoClient())

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        data = b"def isolated_alpha():\n    return 'alpha'\n"
        info = tarfile.TarInfo("pkg_alpha/alpha.py")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))

    zip_alpha = _make_zip_bytes(
        {"pkg_alpha/alpha.py": b"def isolated_alpha():\n    return 'alpha'\n"}
    )
    zip_beta = _make_zip_bytes(
        {"pkg_beta/beta.py": b"def isolated_beta():\n    return 'beta'\n"}
    )

    with TestClient(app) as client:
        _uid, headers = _register_auth(client)

        rejected = client.post(
            "/api/repositories/upload",
            headers=headers,
            files={"file": ("pkg_alpha.tar.gz", buf.getvalue(), "application/gzip")},
            data={"name": "alpha_repo"},
        )
        assert rejected.status_code == 400
        assert ".zip" in rejected.json()["detail"].lower()

        r_alpha = client.post(
            "/api/repositories/upload",
            headers=headers,
            files={"file": ("pkg_alpha.zip", zip_alpha, "application/zip")},
            data={"name": "alpha_repo"},
        )
        assert r_alpha.status_code == 201
        alpha_id = r_alpha.json()["repository"]["repo_id"]
        assert _wait_for_job(client, r_alpha.json()["job"]["job_id"])["status"] == "completed"

        r_beta = client.post(
            "/api/repositories/upload",
            headers=headers,
            files={"file": ("pkg_beta.zip", zip_beta, "application/zip")},
            data={"name": "beta_repo"},
        )
        assert r_beta.status_code == 201
        beta_id = r_beta.json()["repository"]["repo_id"]
        assert _wait_for_job(client, r_beta.json()["job"]["job_id"])["status"] == "completed"

        # Alpha artifacts must NEVER contain Beta files/symbols and vice versa
        alpha_files = [f["file_path"] for f in client.get(f"/api/repositories/{alpha_id}/files").json()["files"]]
        beta_files = [f["file_path"] for f in client.get(f"/api/repositories/{beta_id}/files").json()["files"]]
        assert alpha_files == ["alpha.py"]
        assert beta_files == ["beta.py"]
        assert client.get(f"/api/repositories/{alpha_id}/file", params={"path": "beta.py"}).status_code == 404
        assert client.get(f"/api/repositories/{beta_id}/file", params={"path": "alpha.py"}).status_code == 404


def test_duplicate_github_url_job_recovery_embedder_cache_monorepo_impact_and_streaming(
    tmp_path,
    monkeypatch,
) -> None:
    import json
    from api.schemas import JobRecord, JobStageProgress, RepositoryRecord

    cfg = APIConfig(storage_dir=tmp_path / "data", cookie_secure=False)
    mongo_client = mongomock.MongoClient()
    app = create_app(cfg, embedder=_APIMockEmbedder(), mongo_client=mongo_client)
    store = app.state.store

    # 1. Singleton embedder cache check
    assert store.get_embedder() is store.get_embedder()

    with TestClient(app) as bootstrap_client:
        owner_id, _ = _register_auth(bootstrap_client, email="recovery@example.com")

    # 2. Interrupted job startup recovery check
    stuck_repo = RepositoryRecord(
        repo_id="stuck-repo",
        owner_id=owner_id,
        name="stuck",
        owner="local",
        source_type="archive",
        url="archive://stuck-repo",
        status="analyzing",
        last_job_id="job-stuck1",
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
    )
    stuck_job = JobRecord(
        job_id="job-stuck1",
        repo_id="stuck-repo",
        status="running",
        current_stage="parsing",
        progress_percent=42,
        stage_history=[JobStageProgress(stage="parsing", progress_percent=42, message="Parsing...")],
        created_at="2026-01-01T00:00:00+00:00",
    )
    store.save_repository(stuck_repo)
    store.save_job(stuck_job, owner_id)
    recovered_app = create_app(cfg, embedder=_APIMockEmbedder(), mongo_client=mongo_client)
    assert recovered_app.state.store.get_job("job-stuck1", owner_id).status == "failed"
    assert recovered_app.state.store.get_repository("stuck-repo", owner_id).status == "failed"

    # 3. Duplicate GitHub registration conflict + Monorepo Impact + NDJSON streaming RAG
    mono_zip = _make_zip_bytes(
        {
            "repo/backend/app/__init__.py": b"",
            "repo/backend/app/services/__init__.py": b"",
            "repo/backend/app/services/storage_service.py": (
                b"class StorageService:\n"
                b"    def save_file(self, path: str) -> str:\n"
                b"        return path\n"
            ),
            "repo/backend/app/routers/files.py": (
                b"from app.services.storage_service import StorageService\n\n"
                b"def upload_route(path: str) -> str:\n"
                b"    svc = StorageService()\n"
                b"    return svc.save_file(path)\n"
            ),
            "repo/backend/app/main.py": (
                b"from app.routers.files import upload_route\n\n"
                b"def entry() -> str:\n"
                b"    return upload_route('demo.py')\n"
            ),
        }
    )

    with TestClient(recovered_app) as client:
        _uid, headers = _register_auth(client, email="monorepo@example.com")
        # Duplicate GitHub registration check (auto_analyze=False avoids network clone)
        g1 = client.post(
            "/api/repositories/github",
            headers=headers,
            json={"github_url": "https://github.com/octocat/Hello-World", "auto_analyze": False},
        )
        assert g1.status_code == 201
        g2 = client.post(
            "/api/repositories/github",
            headers=headers,
            json={"github_url": "https://github.com/octocat/Hello-World.git", "auto_analyze": False},
        )
        assert g2.status_code == 409
        assert "already in your projects" in g2.json()["detail"].lower()

        # Upload monorepo archive and verify non-zero Impact Analysis + exact schema fields
        up = client.post(
            "/api/repositories/upload",
            headers=headers,
            files={"file": ("monorepo.zip", mono_zip, "application/zip")},
            data={"name": "monorepo", "auto_analyze": "true"},
        )
        assert up.status_code == 201
        repo_id = up.json()["repository"]["repo_id"]
        assert _wait_for_job(client, up.json()["job"]["job_id"])["status"] == "completed"

        imp = client.post(
            f"/api/repositories/{repo_id}/impact",
            headers=headers,
            json={"targets": ["backend/app/services/storage_service.py"]},
        )
        assert imp.status_code == 200
        imp_body = imp.json()
        assert imp_body["summary"]["direct_impacts"] >= 1
        assert imp_body["summary"]["indirect_impacts"] >= 1
        assert imp_body["summary"]["blast_radius_denominator"] > 0
        assert imp_body["summary"]["blast_radius_percentage"] > 0
        assert "backend/app/routers/files.py" in imp_body["summary"]["affected_file_paths"]
        assert imp_body["risk_assessment"]["level"] != "unknown"
        assert "disclaimer" in imp_body["risk_assessment"]

        # NDJSON streaming RAG endpoint
        stream_res = client.post(
            f"/api/repositories/{repo_id}/ask/stream",
            headers=headers,
            json={"question": "How does StorageService save files?", "provider": "mock"},
        )
        assert stream_res.status_code == 200
        events = [json.loads(line) for line in stream_res.text.splitlines() if line.strip()]
        assert any(ev["type"] == "chunk" for ev in events)
        finals = [ev["response"] for ev in events if ev["type"] == "final"]
        assert len(finals) == 1
        assert finals[0]["status"] in ("success", "partial")
        assert finals[0]["citations"]

        # Unreachable real Ollama reports explicit provider error (never fake mock success)
        offline_ollama = client.post(
            f"/api/repositories/{repo_id}/ask",
            headers=headers,
            json={"question": "Explain StorageService.save_file", "provider": "ollama"},
        )
        assert offline_ollama.status_code == 200
        ol_body = offline_ollama.json()
        assert ol_body["provider_metadata"]["provider"] == "ollama"
        assert ol_body["provider_metadata"]["error"] is not None

        # Greeting responds conversationally without insufficient-evidence rejection
        greet = client.post(
            f"/api/repositories/{repo_id}/ask",
            headers=headers,
            json={"question": "Hello!", "provider": "mock"},
        )
        assert greet.status_code == 200
        assert greet.json()["status"] == "success"
        assert greet.json()["detected_intent"] == "greeting"

        # Server-locked LLM enforcement ignores user provider/model overrides
        cfg_locked = APIConfig(
            storage_dir=tmp_path / "locked_data",
            default_llm_provider="retrieval_only",
            default_llm_model="none",
            enforce_server_llm=True,
            cookie_secure=False,
        )
        locked_app = create_app(cfg_locked, embedder=_APIMockEmbedder(), mongo_client=mongomock.MongoClient())
        with TestClient(locked_app) as locked_client:
            _luid, lheaders = _register_auth(locked_client, email="locked@example.com")
            up_l = locked_client.post(
                "/api/repositories/upload",
                headers=lheaders,
                files={"file": ("monorepo.zip", mono_zip, "application/zip")},
                data={"name": "locked_repo", "auto_analyze": "true"},
            )
            assert up_l.status_code == 201
            l_repo = up_l.json()["repository"]["repo_id"]
            assert _wait_for_job(locked_client, up_l.json()["job"]["job_id"])["status"] == "completed"
            forced = locked_client.post(
                f"/api/repositories/{l_repo}/ask",
                headers=lheaders,
                json={
                    "question": "How does StorageService save files?",
                    "provider": "mock",
                    "model_name": "override-attempt",
                },
            )
            assert forced.status_code == 200
            assert forced.json()["provider_metadata"]["provider"] == "retrieval_only"

        # 1) APIConfig.from_env defaults permanently enforce Groq openai/gpt-oss-120b
        monkeypatch.delenv("CODEDNA_DEFAULT_LLM_PROVIDER", raising=False)
        monkeypatch.delenv("CODEDNA_LLM_PROVIDER", raising=False)
        monkeypatch.delenv("CODEDNA_LLM_MODEL", raising=False)
        monkeypatch.delenv("CODEDNA_OPENAI_BASE_URL", raising=False)
        monkeypatch.delenv("CODEDNA_ENFORCE_SERVER_LLM", raising=False)
        monkeypatch.delenv("CODEDNA_ALLOW_REMOTE", raising=False)
        default_cfg = APIConfig.from_env()
        assert default_cfg.default_llm_provider == "openai_compatible"
        assert default_cfg.default_llm_model == "openai/gpt-oss-120b"
        assert default_cfg.openai_base_url == "https://api.groq.com/openai/v1"
        assert default_cfg.enforce_server_llm is True
        assert default_cfg.allow_remote_llm is True

        # 2) /ask and /ask/stream under enforced Groq without API key return friendly 503 (never fake mock)
        cfg_enforced_no_key = APIConfig(
            storage_dir=tmp_path / "enforced_nokey_data",
            dotenv_path=tmp_path / "missing.env",
            default_llm_provider="openai_compatible",
            default_llm_model="openai/gpt-oss-120b",
            openai_base_url="https://api.groq.com/openai/v1",
            allow_remote_llm=True,
            enforce_server_llm=True,
            cookie_secure=False,
        )
        enforced_app = create_app(cfg_enforced_no_key, embedder=_APIMockEmbedder(), mongo_client=mongomock.MongoClient())
        with TestClient(enforced_app) as e_client:
            _euid, eheaders = _register_auth(e_client, email="enforced@example.com")
            up_e = e_client.post(
                "/api/repositories/upload",
                headers=eheaders,
                files={"file": ("monorepo.zip", mono_zip, "application/zip")},
                data={"name": "enforced_repo", "auto_analyze": "true"},
            )
            assert up_e.status_code == 201
            e_repo = up_e.json()["repository"]["repo_id"]
            assert _wait_for_job(e_client, up_e.json()["job"]["job_id"])["status"] == "completed"
            monkeypatch.delenv("CODEDNA_LLM_API_KEY", raising=False)
            monkeypatch.delenv("OPENAI_API_KEY", raising=False)
            monkeypatch.delenv("GROQ_API_KEY", raising=False)
            for ep in ("ask", "ask/stream"):
                r_err = e_client.post(
                    f"/api/repositories/{e_repo}/{ep}",
                    headers=eheaders,
                    json={"question": "Hello!", "provider": "mock", "model_name": "override"},
                )
                assert r_err.status_code == 503
                assert r_err.json()["detail"] == "The assistant is temporarily unavailable."
