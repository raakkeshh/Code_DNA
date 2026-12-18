# CodeDNA Bug Fix & Stabilization Report

This document records the confirmed root causes, modified files, and verification results from the full-stack audit and stabilization pass.

---

## 1. Change Impact Analysis Returning `0` Direct/Indirect Impacts & `N/A` Blast Share

- **Symptoms**:
  - `ImpactAnalysisPage.tsx` previously crashed with `TypeError: Cannot read properties of undefined (reading 'toFixed')` when accessing `result.summary.affected_component_percentage`.
  - After defensive checks, inspecting files inside monorepo/subfolder source layouts (such as `backend/app/services/storage_service.py`) returned `direct_impacts = 0`, `indirect_impacts = 0`, `risk_assessment.level = "unknown"`, `blast_share = N/A`, and a single-node subgraph.
- **Root Causes**:
  1. **Backend-to-Frontend Schema Mismatch**: `ImpactSummary` in [models.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/core/models.py) outputs `blast_radius_percentage`, `blast_radius_denominator`, and `eligible_internal_components` — while [api.ts](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/types/api.ts) and [ImpactAnalysisPage.tsx](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/pages/ImpactAnalysisPage.tsx) expected nonexistent `summary.affected_component_percentage`, `summary.affected_file_paths`, and `risk_assessment.disclaimer`.
  2. **Monorepo Source-Root Import Misses**: `SymbolTable.resolve_module_files()` in [symbol_resolver.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/core/symbol_resolver.py) previously checked only exact `modules_by_name` and `src.<module_name>`. Repositories nesting packages under a source-root directory without `__init__.py` (e.g., `backend/app/services/storage_service.py` imported as `from app.services.storage_service import ...`) were misclassified as external third-party imports, producing zero incoming dependency edges. With zero incoming edges and non-zero graph uncertainty, `RiskAnalyzer.assess()` in [risk_analyzer.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/core/risk_analyzer.py) returned `level="unknown", score=0`.
  3. **Partial Target Lookup Gap**: `ImpactAnalyzer.resolve_target()` in [impact_analyzer.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/core/impact_analyzer.py) did not match unique stripped file suffixes (e.g., `app/services/storage_service.py`) or unique dotted method suffixes (e.g., `StorageService.save_file`).
- **Fixes Applied**:
  - Updated `SymbolTable._build_index`, `_index_source_root_variants`, and `resolve_module_files(..., caller_file=...)` in [symbol_resolver.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/core/symbol_resolver.py) to index non-package parent source roots (`backend/`, `src/`, `server/`, `api/`, `app/`, etc.), preferring same-root matches cleanly as `resolved`.
  - Extended `ImpactAnalyzer.resolve_target()` in [impact_analyzer.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/core/impact_analyzer.py) to resolve unambiguous `.py` path suffixes and dotted `qualified_name` suffixes while still raising `AmbiguousTargetError` if multiple nodes match.
  - Updated `run_change_impact_analysis()` in [analysis.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/api/routers/analysis.py) to emit `summary.affected_file_paths` and `risk_assessment.disclaimer` alongside `blast_radius_percentage` and `blast_radius_denominator`.
  - Aligned [api.ts](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/types/api.ts) and [ImpactAnalysisPage.tsx](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/pages/ImpactAnalysisPage.tsx) to read `blast_radius_percentage`, render the denominator (`total_impacted_components / blast_radius_denominator eligible`), include repository files in the searchable datalist, link affected files and tests to Code Explorer, and safely handle empty states.
- **Blast Share Formula Documented**:
  - `denominator = max(0, eligible_internal_components - expanded_seeds_count)`
  - `blast_radius_percentage = round((total_impacted_components / denominator) * 100.0, 2)` (or `0.0` when `denominator <= 0`).

---

## 2. LLM Provider Windows Socket Failure & AI Assistant Upgrade

- **Root Cause**:
  - `tests/test_llm_provider.py::test_providers_block_http_redirects` failed on Windows with `ConnectionAbortedError: [WinError 10053]` because the test's `_RedirectHandler.do_POST` closed after returning `302` without draining `Content-Length`, and `_post_json` / `stream_generate` in [llm_provider.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/core/llm_provider.py) did not catch raw `OSError` / `http.client.HTTPException` outside `URLError`.
  - `OpenAICompatibleLLMProvider.stream_generate` previously buffered single-shot `generate()` instead of parsing SSE `data:` chunks.
  - In the API & UI, `/api/repositories/{repo_id}/ask` lacked a streaming endpoint, ignored configured `default_llm_model` for non-OpenAI `openai_compatible` endpoints, and [AIAssistantPage.tsx](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/pages/AIAssistantPage.tsx) initialized `provider` before `providerStatus` loaded and lacked conversational thread history, formatted code blocks, Copy button, Retry button, or dedicated provider error alerts.
- **Fixes Applied**:
  - Added `(OSError, HTTPException)` retry and explicit `LLMConnectionError` handling plus real SSE `stream=True` parsing in [llm_provider.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/core/llm_provider.py), and drained POST bodies in `_RedirectHandler.do_POST` inside [test_llm_provider.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/tests/test_llm_provider.py).
  - Added `POST /api/repositories/{repo_id}/ask/stream` (NDJSON streaming with final citation validation trailer) and honored configured `default_llm_model` in [intelligence.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/api/routers/intelligence.py).
  - Added `askAssistantStream` in [client.ts](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/api/client.ts) and upgraded [AIAssistantPage.tsx](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/pages/AIAssistantPage.tsx) with provider auto-sync, multi-turn history cards, Python syntax-highlighted code blocks, Copy response button, streaming preview banner, Retry action, and explicit provider error banners (never falling back to mock LLM on real provider failure).

---

## 3. Repository Ingestion, Duplicate URLs, Startup Crash Recovery & Embedder Caching

- **Root Causes**:
  - `validate_github_url()` callers in [repositories.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/api/routers/repositories.py) had already been updated to unpack `ValidatedGitHubURL` attributes (`.owner`, `.name`, `.normalized_url`), but submitting the same normalized GitHub URL silently created duplicate `-2`, `-3` repository directories.
  - `RepositoryStore.get_embedder()` in [storage.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/api/storage.py) constructed a new `EmbeddingEngine` instance on every call instead of reusing a thread-safe cached singleton.
  - Unexpected server restarts left `queued` / `running` jobs and `analyzing` repositories stuck permanently.
- **Fixes Applied**:
  - Added `find_repository_by_url()` and `recover_interrupted_jobs()` in [storage.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/api/storage.py), wired startup job recovery into `create_app()` in [app.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/api/app.py), cached the embedder singleton under `self._lock`, and guarded duplicate GitHub registrations with `HTTP 409 Conflict` in [repositories.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/api/routers/repositories.py).

---

## 4. Cytoscape Warning, Error Boundaries, Code Explorer & Split Deployment Prep

- **Fixes Applied**:
  - Replaced deprecated `'width': 'label'` in [CytoscapeCanvas.tsx](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/components/CytoscapeCanvas.tsx) (which also replaced invalid `cy.once` with `cy.one`), added subtle folder-based muted tinting, improved `cose`/`breadthfirst`/`concentric` spacing, and added auto-fit on `layoutstop`.
  - Added [ErrorBoundary.tsx](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/components/ErrorBoundary.tsx) wrapping the application root in [App.tsx](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/App.tsx).
  - Added automatic smooth line scrolling (`scrollIntoView`) and long-symbol truncation tooltips in [CodeExplorerPage.tsx](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/pages/CodeExplorerPage.tsx), plus a heuristic indicator notice in [CodeQualityPage.tsx](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/pages/CodeQualityPage.tsx).
  - Configured environment-aware `resolveApiBaseUrl()` (`VITE_API_BASE_URL` or `/api` default) in [client.ts](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/api/client.ts) + [vite-env.d.ts](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/vite-env.d.ts), added `proxy_buffering off;` in [nginx.conf](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/nginx.conf), and added root [.gitignore](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/.gitignore), [.env.example](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/.env.example), [docker-compose.yml](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/docker-compose.yml), [render.yaml](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/render.yaml), [vercel.json](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/vercel.json), and [frontend/.env.example](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/.env.example).
