# CodeDNA REST API Reference (Module 8)

FastAPI interactive documentation is automatically served at `/docs` (Swagger UI), `/redoc` (ReDoc), and `/openapi.json` when the backend runs.

All endpoints except `/api/health` and `/api/ready` enforce Bearer / `X-API-Key` authentication when `CODEDNA_API_TOKEN` is configured.

---

## Health & Provider Status

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/health` | Container/process liveness probe (`{"status": "ok"}`) |
| `GET` | `/api/ready` | Storage writability + LLM/embedding readiness probe |
| `GET` | `/api/providers/status` | Active provider, Ollama reachability, remote opt-in state (no secrets returned) |

## Repository Management & Async Jobs

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/repositories` | List persisted repositories ordered by update time |
| `POST` | `/api/repositories/github` | Validate HTTPS GitHub URL (`validate_github_url`) and optionally queue analysis |
| `POST` | `/api/repositories/upload` | Safe `.zip`/`.tar.gz`/`.tgz` upload (traversal, symlink, size, zip-bomb checks) |
| `POST` | `/api/repositories/sample` | Load curated read-only fixture (`search_project`, `impact_project`, `quality_project`) |
| `GET` | `/api/repositories/{repo_id}` | Repository metadata and aggregated static statistics |
| `POST` | `/api/repositories/{repo_id}/analyze` | Trigger Modules 1–6 background analysis + indexing job |
| `DELETE` | `/api/repositories/{repo_id}` | Permanently delete isolated artifacts, vector index, and job logs |
| `GET` | `/api/repositories/{repo_id}/jobs` | Job history for a repository |
| `GET` | `/api/jobs/{job_id}` | Poll stage progression (`cloning -> scanning -> parsing -> graph_construction -> quality_analysis -> indexing -> ready`) |

## Overview & AST Code Explorer

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/repositories/{repo_id}/overview` | Overview stats, complexity distribution buckets, component counts, hotspots, jobs |
| `GET` | `/api/repositories/{repo_id}/reports` | Combined M2 AST, M3 graph, M5 quality summary, and M6 manifest |
| `GET` | `/api/repositories/{repo_id}/files` | Scanned Python file list with AST function/class/import counts |
| `GET` | `/api/repositories/{repo_id}/file?path=...` | Read-only file text, AST metadata, and incoming/outgoing Module 3 edges |
| `GET` | `/api/repositories/{repo_id}/symbols` | Searchable, paginated (`limit`, `offset`) internal AST/graph symbols |

## Dependency Graph, Change Impact & Code Quality

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/repositories/{repo_id}/graph` | Bounded Cytoscape-ready file/symbol subgraph (`view`, `relationships`, `search`, `focus_node_id`, `max_nodes`) |
| `POST` | `/api/repositories/{repo_id}/impact` | Run Module 4 reverse-BFS impact analysis (`targets`, `max_depth`, `include_heuristic`, `expand_container_targets`) + subgraph |
| `GET` | `/api/repositories/{repo_id}/quality` | Paginated Module 5 complexity metrics, cycles, coupling, hotspots, and findings (`severity`, `search`, `sort_by`, `sort_dir`) |

## Semantic Search & AI Assistant

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/repositories/{repo_id}/search` | Run Module 6 `hybrid` (RRF), `semantic`, or `lexical` (BM25) search |
| `POST` | `/api/repositories/{repo_id}/ask` | Run Module 7 RAG grounded in M2–M6 artifacts (`mock`, `retrieval_only`, `ollama`, opt-in `openai_compatible`) |

---

## Security & Resource Guards

- **No arbitrary filesystem access**: Repository IDs and file paths are strictly confined inside `CODEDNA_STORAGE_DIR/repositories/<repo_id>/`.
- **Rate limiting**: Ingest, reanalysis, impact, search, and RAG endpoints enforce sliding-window rate limits returning HTTP `429` (`CODEDNA_RATE_LIMIT_EXPENSIVE_PER_MIN`).
- **Remote LLM opt-in**: Requests targeting `openai_compatible` return HTTP `403` unless the backend explicitly enables `CODEDNA_ALLOW_REMOTE=true` and supplies `CODEDNA_LLM_API_KEY`.
