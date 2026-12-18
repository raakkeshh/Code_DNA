"""Comprehensive tests for authentication, CSRF, rate limiting, per-user isolation, ZIP validation, deletion, and legacy migration."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
import zipfile

from fastapi.testclient import TestClient
import mongomock
import numpy as np
from pymongo.errors import PyMongoError
import pytest

from api.app import create_app
from api.auth import hash_session_token
from api.config import APIConfig
from api.database import MongoDatabaseManager
from migrate_legacy_projects import list_legacy_projects, migrate_project


class _AuthTestEmbedder:
    @property
    def model_name(self) -> str:
        return "mock-auth-embedder"

    @property
    def model_revision(self) -> str | None:
        return "v1"

    @property
    def dimension(self) -> int:
        return 4

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 4), dtype=np.float32)
        return np.tile(np.array([0.5, 0.5, 0.5, 0.5], dtype=np.float32), (len(texts), 1))

    def embed_query(self, query: str) -> np.ndarray:
        return np.array([0.5, 0.5, 0.5, 0.5], dtype=np.float32)


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _wait_job(client: TestClient, job_id: str) -> dict:
    import time

    for _ in range(150):
        res = client.get(f"/api/jobs/{job_id}")
        assert res.status_code == 200
        body = res.json()
        if body["status"] in ("completed", "failed"):
            return body
        time.sleep(0.03)
    raise AssertionError(f"Timed out waiting for {job_id}")


def test_registration_argon2id_login_logout_csrf_expiry_and_rate_limit(tmp_path) -> None:
    cfg = APIConfig(
        storage_dir=tmp_path / "data",
        cookie_secure=False,
        session_secret="test-session-secret-0123456789",
        rate_limit_auth_per_min=5,
    )
    mongo_client = mongomock.MongoClient()
    app = create_app(cfg, embedder=_AuthTestEmbedder(), mongo_client=mongo_client)
    db: MongoDatabaseManager = app.state.db

    with TestClient(app) as client:
        # Weak password & invalid email rejected
        assert (
            client.post(
                "/api/auth/register",
                json={"name": "Alice", "email": "not-an-email", "password": "StrongPassword1!"},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/auth/register",
                json={"name": "Alice", "email": "alice@example.com", "password": "short"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/auth/register",
                json={"name": "Alice", "email": "alice@example.com", "password": "alllowercase"},
            ).status_code
            == 400
        )

        # Register normalizes email + stores Argon2id hash (never plaintext)
        reg = client.post(
            "/api/auth/register",
            json={"name": "  Alice   Dev ", "email": " Alice@Example.COM ", "password": "StrongPassword1!"},
        )
        assert reg.status_code == 201
        reg_body = reg.json()
        assert reg_body["user"]["name"] == "Alice Dev"
        assert reg_body["user"]["email"] == "alice@example.com"
        csrf = reg_body["csrf_token"]
        assert csrf

        user_doc = db.users.find_one({"email": "alice@example.com"})
        assert user_doc is not None
        assert str(user_doc["password_hash"]).startswith("$argon2id$")
        assert "StrongPassword1!" not in str(user_doc["password_hash"])

        # Duplicate email normalized fails with 409
        dup = client.post(
            "/api/auth/register",
            json={"name": "Alice Two", "email": "ALICE@example.com", "password": "StrongPassword1!"},
        )
        assert dup.status_code == 409

        # Authenticated GET /api/auth/me works
        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["user"]["email"] == "alice@example.com"

        # CSRF required on mutating session requests
        bad_logout = client.post("/api/auth/logout")
        assert bad_logout.status_code == 403

        # Logout invalidates server session and clears cookies
        ok_logout = client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
        assert ok_logout.status_code == 200
        assert client.get("/api/auth/me").status_code == 401

        # Expired session rejected cleanly
        raw_session = "expired_session_token_value"
        db.sessions.insert_one(
            {
                "_id": "sess-expired",
                "token_hash": hash_session_token(raw_session, cfg.session_secret),
                "user_id": str(user_doc["_id"]),
                "csrf_token": "csrf-exp",
                "created_at": (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat(),
                "expires_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
            }
        )
        client.cookies.set("codedna_session", raw_session)
        assert client.get("/api/auth/me").status_code == 401
        client.cookies.clear()

        # Login rate limiting triggers HTTP 429 cleanly
        for _ in range(5):
            bad_login = client.post(
                "/api/auth/login",
                json={"email": "alice@example.com", "password": "WrongPassword1!"},
            )
            assert bad_login.status_code == 401
        rate_limited = client.post(
            "/api/auth/login",
            json={"email": "alice@example.com", "password": "WrongPassword1!"},
        )
        assert rate_limited.status_code == 429


def test_profile_update_password_change_invalidates_other_sessions_and_db_outage_503(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = APIConfig(storage_dir=tmp_path / "data", cookie_secure=False, rate_limit_auth_per_min=30)
    mongo_client = mongomock.MongoClient()
    app = create_app(cfg, embedder=_AuthTestEmbedder(), mongo_client=mongo_client)

    with TestClient(app) as c1, TestClient(app) as c2:
        r1 = c1.post(
            "/api/auth/register",
            json={"name": "User One", "email": "one@example.com", "password": "InitialPass123!"},
        )
        assert r1.status_code == 201
        csrf1 = r1.json()["csrf_token"]

        # Second session on c2
        r2 = c2.post(
            "/api/auth/login",
            json={"email": "one@example.com", "password": "InitialPass123!"},
        )
        assert r2.status_code == 200
        assert c2.get("/api/auth/me").status_code == 200

        # Profile update + preference save
        prof = c1.patch(
            "/api/auth/profile",
            headers={"X-CSRF-Token": csrf1},
            json={"name": "Updated Name"},
        )
        assert prof.status_code == 200
        assert prof.json()["name"] == "Updated Name"

        # Wrong current password rejected
        wrong_pw = c1.post(
            "/api/auth/change-password",
            headers={"X-CSRF-Token": csrf1},
            json={"current_password": "WrongPass123!", "new_password": "NewStrongPass456!"},
        )
        assert wrong_pw.status_code == 400

        # Valid password change keeps c1 valid and invalidates c2
        ok_pw = c1.post(
            "/api/auth/change-password",
            headers={"X-CSRF-Token": csrf1},
            json={"current_password": "InitialPass123!", "new_password": "NewStrongPass456!"},
        )
        assert ok_pw.status_code == 200
        assert c1.get("/api/auth/me").status_code == 200
        assert c2.get("/api/auth/me").status_code == 401

        # Simulate DB outage -> 503 sanitized error
        class _OutageCollection:
            def find_one(self, *args, **kwargs):
                raise PyMongoError("connection refused: secret_internal_host")

        monkeypatch.setattr(app.state.db, "_db", {"users": _OutageCollection(), "sessions": app.state.db.sessions, "projects": app.state.db.projects, "preferences": app.state.db.preferences})
        monkeypatch.setattr(type(app.state.db), "users", property(lambda self: _OutageCollection()))
        outage = c1.post(
            "/api/auth/login",
            json={"email": "one@example.com", "password": "NewStrongPass456!"},
        )
        assert outage.status_code == 503
        assert "unavailable" in outage.json()["detail"].lower()
        assert "secret_internal_host" not in outage.text


def test_cross_user_isolation_zip_only_storage_summary_and_complete_deletion(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = APIConfig(storage_dir=tmp_path / "data", cookie_secure=False, rate_limit_auth_per_min=50)
    mongo_client = mongomock.MongoClient()
    app = create_app(cfg, embedder=_AuthTestEmbedder(), mongo_client=mongo_client)

    zip_payload = _zip_bytes(
        {
            "pkg/core_mod.py": (
                b"def calc_value(x: int) -> int:\n"
                b"    return x * 2\n"
            ),
            "pkg/caller.py": (
                b"from core_mod import calc_value\n\n"
                b"def run_flow() -> int:\n"
                b"    return calc_value(5)\n"
            ),
        }
    )

    with TestClient(app) as alice, TestClient(app) as bob:
        ra = alice.post(
            "/api/auth/register",
            json={"name": "Alice", "email": "alice.iso@example.com", "password": "StrongPassword1!"},
        ).json()
        rb = bob.post(
            "/api/auth/register",
            json={"name": "Bob", "email": "bob.iso@example.com", "password": "StrongPassword1!"},
        ).json()
        a_uid = ra["user"]["user_id"]
        a_headers = {"X-CSRF-Token": ra["csrf_token"]}
        b_headers = {"X-CSRF-Token": rb["csrf_token"]}

        # Non-ZIP uploads rejected with clean 400 and no leftover files
        bad_py = alice.post(
            "/api/repositories/upload",
            headers=a_headers,
            files={"file": ("script.py", b"print('hi')", "text/x-python")},
            data={"name": "bad_py"},
        )
        assert bad_py.status_code == 400
        bad_corrupt = alice.post(
            "/api/repositories/upload",
            headers=a_headers,
            files={"file": ("fake.zip", b"not actually a zip archive", "application/zip")},
            data={"name": "bad_zip"},
        )
        assert bad_corrupt.status_code == 400

        # Empty storage summary before upload
        empty_sum = alice.get("/api/auth/storage-summary").json()
        assert empty_sum["total_projects"] == 0
        assert empty_sum["total_storage_bytes"] == 0

        # Alice uploads project
        up_a = alice.post(
            "/api/repositories/upload",
            headers=a_headers,
            files={"file": ("my_pkg.zip", zip_payload, "application/zip")},
            data={"name": "shared_name", "auto_analyze": "true"},
        )
        assert up_a.status_code == 201
        a_repo_id = up_a.json()["repository"]["repo_id"]
        a_job_id = up_a.json()["job"]["job_id"]
        assert up_a.json()["repository"]["owner_id"] == a_uid
        assert f"users/{a_uid}/projects/{a_repo_id}" == up_a.json()["repository"]["storage_reference"]
        assert _wait_job(alice, a_job_id)["status"] == "completed"

        # Verify structured per-user storage layout on disk
        pdir = cfg.storage_dir / "users" / a_uid / "projects" / a_repo_id
        for expected_sub in ("repository", "analysis", "graphs", "quality", "indexes", "temporary"):
            assert (pdir / expected_sub).is_dir()

        # Real storage summary reflects Alice's project
        sum_a = alice.get("/api/auth/storage-summary").json()
        assert sum_a["total_projects"] == 1
        assert sum_a["total_analyzed_files"] == 2
        assert sum_a["total_storage_bytes"] > 0

        # Bob has empty project list and 0 storage
        assert bob.get("/api/repositories").json()["repositories"] == []
        assert bob.get("/api/auth/storage-summary").json()["total_projects"] == 0

        # Bob gets 404 across EVERY endpoint targeting Alice's project or job
        assert bob.get(f"/api/repositories/{a_repo_id}").status_code == 404
        assert bob.get(f"/api/repositories/{a_repo_id}/overview").status_code == 404
        assert bob.get(f"/api/repositories/{a_repo_id}/files").status_code == 404
        assert bob.get(f"/api/repositories/{a_repo_id}/file", params={"path": "core_mod.py"}).status_code == 404
        assert bob.get(f"/api/repositories/{a_repo_id}/symbols").status_code == 404
        assert bob.get(f"/api/repositories/{a_repo_id}/graph").status_code == 404
        assert (
            bob.post(
                f"/api/repositories/{a_repo_id}/impact",
                headers=b_headers,
                json={"targets": ["core_mod.py"]},
            ).status_code
            == 404
        )
        assert bob.get(f"/api/repositories/{a_repo_id}/quality").status_code == 404
        assert (
            bob.post(
                f"/api/repositories/{a_repo_id}/search",
                headers=b_headers,
                json={"query": "calc_value"},
            ).status_code
            == 404
        )
        assert (
            bob.post(
                f"/api/repositories/{a_repo_id}/ask",
                headers=b_headers,
                json={"question": "What does calc_value do?", "provider": "mock"},
            ).status_code
            == 404
        )
        assert bob.get(f"/api/jobs/{a_job_id}").status_code == 404
        assert bob.post(f"/api/repositories/{a_repo_id}/analyze", headers=b_headers, json={}).status_code == 404
        assert bob.delete(f"/api/repositories/{a_repo_id}", headers=b_headers).status_code == 404

        # Simulate retryable filesystem failure during deletion, then succeed cleanly
        import shutil

        real_rmtree = shutil.rmtree
        calls = {"n": 0}

        def _flaky_rmtree(path, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("temporary lock")
            return real_rmtree(path, *args, **kwargs)

        monkeypatch.setattr(shutil, "rmtree", _flaky_rmtree)
        fail_del = alice.delete(f"/api/repositories/{a_repo_id}", headers=a_headers)
        assert fail_del.status_code == 500
        # Hidden from active project listing while deleting, retryable to finish cleanup
        ok_del = alice.delete(f"/api/repositories/{a_repo_id}", headers=a_headers)
        assert ok_del.status_code == 200
        assert not pdir.exists()
        assert alice.get(f"/api/repositories/{a_repo_id}").status_code == 404
        assert alice.get("/api/auth/storage-summary").json()["total_projects"] == 0


def test_legacy_project_is_unowned_until_deliberate_cli_migration(tmp_path) -> None:
    cfg = APIConfig(storage_dir=tmp_path / "data", cookie_secure=False)
    mongo_client = mongomock.MongoClient()
    app = create_app(cfg, embedder=_AuthTestEmbedder(), mongo_client=mongo_client)

    legacy_dir = cfg.storage_dir / "repositories" / "legacy-demo"
    (legacy_dir / "source").mkdir(parents=True)
    (legacy_dir / "source" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    (legacy_dir / "metadata.json").write_text(
        json.dumps(
            {
                "repo_id": "legacy-demo",
                "name": "legacy-demo",
                "owner": "octo",
                "source_type": "github",
                "url": "https://github.com/octo/legacy-demo",
                "status": "ready",
            }
        ),
        encoding="utf-8",
    )

    assert list_legacy_projects(cfg.storage_dir) == ["legacy-demo"]

    with TestClient(app) as client:
        reg = client.post(
            "/api/auth/register",
            json={"name": "Owner", "email": "owner@example.com", "password": "StrongPassword1!"},
        ).json()
        # Legacy directory is NEVER auto-assigned to newly registered users
        assert client.get("/api/repositories").json()["repositories"] == []

        msg = migrate_project(
            config=cfg,
            db=app.state.db,
            project_id="legacy-demo",
            owner_email="owner@example.com",
        )
        assert "Migrated 'legacy-demo'" in msg
        assert list_legacy_projects(cfg.storage_dir) == []

        repos = client.get("/api/repositories").json()["repositories"]
        assert len(repos) == 1
        assert repos[0]["repo_id"] == "legacy-demo"
        assert repos[0]["owner_id"] == reg["user"]["user_id"]


def test_unified_spa_serving_and_production_samesite_lax_cookies(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dist_dir = tmp_path / "frontend_dist"
    (dist_dir / "assets").mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html><body>CodeDNA SPA</body></html>", encoding="utf-8")
    (dist_dir / "favicon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'></svg>", encoding="utf-8")
    (dist_dir / "assets" / "app.js").write_text("console.log('codedna');", encoding="utf-8")

    # Verify ENVIRONMENT=production defaults to Secure + SameSite=lax + single concurrent job
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("COOKIE_SECURE", raising=False)
    monkeypatch.delenv("COOKIE_SAMESITE", raising=False)
    monkeypatch.delenv("CODEDNA_MAX_CONCURRENT_JOBS", raising=False)
    monkeypatch.setenv("FRONTEND_DIST_DIR", str(dist_dir))
    monkeypatch.setenv("STORAGE_ROOT", str(tmp_path / "data"))
    prod_cfg = APIConfig.from_env(dotenv_path=tmp_path / "nonexistent.env")
    assert prod_cfg.cookie_secure is True
    assert prod_cfg.cookie_samesite == "lax"
    assert prod_cfg.max_concurrent_jobs == 1
    assert prod_cfg.frontend_dist_dir == dist_dir.resolve()

    app = create_app(prod_cfg, embedder=_AuthTestEmbedder(), mongo_client=mongomock.MongoClient())

    # HTTPS base_url ensures Secure cookies are stored and re-sent over same origin
    with TestClient(app, base_url="https://codedna.onrender.com") as client:
        # 1. API health, readiness, OpenAPI, Swagger UI, and JSON 404 remain unaffected
        assert client.get("/api/health").json()["status"] == "ok"
        assert client.get("/api/ready").json()["database_connected"] is True
        assert client.get("/openapi.json").status_code == 200
        assert "swagger-ui" in client.get("/docs").text.lower()
        api_404 = client.get("/api/does-not-exist")
        assert api_404.status_code == 404
        assert api_404.json()["detail"] == "Not Found"

        # 2. SPA entry, React Router deep-link refreshes, assets, and favicon work cleanly
        for route in ("/", "/login", "/signup", "/repositories", "/impact", "/explorer", "/assistant"):
            res = client.get(route)
            assert res.status_code == 200
            assert "CodeDNA SPA" in res.text

        fav = client.get("/favicon.svg")
        assert fav.status_code == 200
        assert "<svg" in fav.text

        js = client.get("/assets/app.js")
        assert js.status_code == 200
        assert "codedna" in js.text

        # Path traversal stays confined inside frontend_dist
        trav = client.get("/../../etc/passwd")
        assert "root:" not in trav.text

        # 3. Registration/login issues Secure + HttpOnly + SameSite=lax cookies and preserves session
        reg = client.post(
            "/api/auth/register",
            json={"name": "Prod User", "email": "prod@example.com", "password": "ProdPassword123!"},
        )
        assert reg.status_code == 201
        set_cookies = reg.headers.get_list("set-cookie")
        session_cookie = next(c for c in set_cookies if c.startswith("codedna_session="))
        csrf_cookie = next(c for c in set_cookies if c.startswith("codedna_csrf="))
        assert "httponly" in session_cookie.lower()
        assert "secure" in session_cookie.lower()
        assert "samesite=lax" in session_cookie.lower()
        assert "samesite=lax" in csrf_cookie.lower()

        # Subsequent protected requests succeed with same-origin cookie
        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["user"]["email"] == "prod@example.com"
        assert client.get("/api/repositories").status_code == 200
