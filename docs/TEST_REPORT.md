# CodeDNA Verification & Test Report

All results below were measured directly after the final code edits.

---

## 1. Backend Automated Test Suite (`pytest`)

- **Command**:
  ```powershell
  Set-Location backend
  .\.venv\Scripts\python.exe -m pytest -p no:faulthandler -v
  ```
- **Result**: **176 passed, 0 failed, 0 skipped** in **41.96s**.
- **Scope & New Regression Coverage**:
  - Modules 1–7 unit & integration suites (`repository`, `scanner`, `parser`, `symbol_resolver`, `graph_builder`, `impact_analyzer`, `risk_analyzer`, `complexity_analyzer`, `architecture_analyzer`, `quality_analyzer`, `code_chunker`, `embedding_engine`, `vector_store`, `semantic_search`, `query_analyzer`, `context_builder`, `llm_provider`, `response_validator`, `rag_evaluator`, `rag_engine`).
  - `tests/test_llm_provider.py::test_providers_block_http_redirects`: Verifies HTTP 3xx redirects fail closed across Ollama and OpenAI-compatible adapters on Windows without socket errors.
  - `tests/test_symbol_resolver.py::test_monorepo_source_root_imports_resolve_cleanly`: Verifies `backend/app/services/storage_service.py` imports and calls resolve inside monorepo folders lacking root `__init__.py`.
  - `tests/test_impact_analyzer.py::test_monorepo_subfolder_impact_and_exact_blast_share`: Verifies non-zero direct/indirect impacts, exact `blast_radius_percentage` & `blast_radius_denominator`, stripped path suffix matching, and dotted method matching (`StorageService.save_file`).
  - `tests/test_api_integration.py::test_duplicate_github_url_job_recovery_embedder_cache_monorepo_impact_and_streaming`: Verifies singleton embedder caching, startup recovery of interrupted `running` jobs, `HTTP 409` on duplicate GitHub URLs, monorepo `/impact` response fields (`blast_radius_percentage`, `affected_file_paths`, `disclaimer`), `/ask/stream` NDJSON validation events, and explicit `provider_metadata.error` when Ollama is offline.

---

## 2. Live Uvicorn FastAPI End-to-End Smoke Verification

- **Command**: Live FastAPI server (`uvicorn api.app:app --host 127.0.0.1 --port 8765`) initialized against an isolated temporary `CODEDNA_STORAGE_DIR` with real `sentence-transformers/all-MiniLM-L6-v2` embeddings and `impact_project`.
- **Observed Output**:
  ```text
  LIVE_SMOKE_OK health=ok default_provider=mock direct=5 blast_pct=52.94 ask_status=success
  ```
- **Verified Stages**: `/api/health` -> `/api/providers/status` -> `POST /api/repositories/sample?fixture=impact_project` -> background job completion (`completed`) -> `POST /impact` (`direct_impacts=5`, `blast_radius_percentage=52.94`) -> `POST /ask` (`status=success`) -> `DELETE` cleanup.

---

## 3. Frontend Automated Tests & Production Build

- **Test Command**: `Set-Location frontend; npm run test` (`vitest run`)
  - **Result**: **1 test file passed, 3/3 tests passed** in **5.89s**:
    1. Empty repository workspace rendering.
    2. Overview telemetry, Semantic Search query, AI Assistant NDJSON streaming + Mock notice + Copy response button, and Impact Analysis (`25.0%`, `1 / 4 eligible`, `api.login`).
    3. `ErrorBoundary` fallback recovery and `resolveApiBaseUrl()` default resolution.
- **Type Check & Production Build Command**: `Set-Location frontend; npm run build` (`tsc -b && vite build`)
  - **Result**: Exited `0` (**built in 9.23s**, `2193` modules transformed):
    - `dist/index.html` (`0.81 kB`)
    - `dist/assets/index-BJKrx6sg.css` (`21.31 kB`)
    - `dist/assets/index-DEg0_or1.js` (`1,117.52 kB`)
- **ESLint Note**: `eslint` is not installed in `frontend/package.json`; strict type verification was enforced via `tsc -b`.

---

## 4. Configuration Syntax & Runtime Environment Limitations Observed

- **YAML/JSON Config Validation**: Verified `docker-compose.yml`, `render.yaml`, and `frontend/vercel.json` parse cleanly (`YAML/JSON configs valid`).
- **Docker / Live Ollama / Chrome Browser Subagent**:
  - Host Docker Compose CLI (`docker compose`) was blocked inside the terminal sandbox (`Access is denied` on `.docker/config.json`) and Docker Desktop daemon was unavailable earlier, so container image builds were not executed in this session.
  - Local `ollama` binary is not installed/running on this host; Ollama offline error reporting was verified against live HTTP failures, and streaming/RAG were verified using `MockLLMProvider` + live HTTP redirect/error servers. Remote hosted LLMs (OpenAI / Groq / OpenRouter) require user-supplied `CODEDNA_LLM_API_KEY` at deploy time.
