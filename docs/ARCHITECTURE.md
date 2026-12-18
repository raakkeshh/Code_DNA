# CodeDNA System Architecture (Modules 1–8)

CodeDNA is a static codebase intelligence platform for Python repositories. It never executes, imports, or installs target repository code.

```text
GitHub URL / Safe Archive Upload
        │
        ▼
[M1] RepositoryManager & RepositoryScanner (shallow clone + traversal/size guards)
        │  ScannedFile[] + snapshot_hash
        ▼
[M2] CodeParser (Python 3.11 ast.NodeVisitor -> BatchParseResult)
        │  functions, classes, methods, imports, calls, variables, docstrings
        ▼
[M3] SymbolTable + SymbolResolver + DependencyGraphBuilder (NetworkX MultiDiGraph)
        │  edges: Dependent ──IMPORTS | CALLS | INHERITS──▶ Dependency (+ CONTAINS)
        ├───────────────────────────────────────────────────────────┐
        ▼                                                           ▼
[M4] ImpactAnalyzer & RiskAnalyzer                    [M5] QualityAnalyzer & ComplexityAnalyzer
  - Reverse BFS from changed targets                    - McCabe cyclomatic complexity + nesting
  - Heuristic filtering & shortest paths                - SCC circular dependencies & coupling
  - Blast radius & rule-based risk score                - Architecture hotspots & quality score
        │                                                           │
        └──────────────────────────┬────────────────────────────────┘
                                   ▼
[M6] ASTCodeChunker + EmbeddingEngine (MiniLM) + HybridVectorStore (FAISS + BM25 RRF)
                                   │
                                   ▼
[M7] QueryAnalyzer + ContextBuilder + PromptBuilder + RAGEngine + ResponseValidator
  - Providers: Mock | Retrieval-Only | Ollama (/api/chat) | OpenAI-Compatible (opt-in HTTPS)
  - Strict [E#] citation provenance validation & streaming NDJSON verification
                                   │
                                   ▼
[M8] FastAPI REST API + React/TypeScript/Tailwind/Cytoscape/Recharts Workspace
```

---

## Core Architectural Decisions & Guarantees

1. **Graph Edge Direction & Reverse-BFS (`M3` & `M4`)**:
   - Stored dependency edges point **`Dependent -> Dependency`**.
   - Change impact propagation in [impact_analyzer.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/core/impact_analyzer.py) traverses incoming edges via reverse BFS (`collections.deque`), classifying `depth=1` as direct impact and `depth>=2` as indirect impact while keeping `CONTAINS` separate from functional traversal.
   - Monorepo/subfolder layouts without top-level `__init__.py` (e.g., `backend/app/...`, `src/...`) are resolved via `SymbolTable._index_source_root_variants()` in [symbol_resolver.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/core/symbol_resolver.py).

2. **Isolated Persistence & Startup Recovery (`M8 Backend`)**:
   - [storage.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/api/storage.py) isolates every repository under `CODEDNA_STORAGE_DIR/repositories/<repo_id>/`, caches a single lazy `EmbeddingEngine` instance per server process, prevents path traversal (`api/security.py`), and calls `recover_interrupted_jobs()` on startup in [app.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/api/app.py) so crashes cannot leave jobs permanently stuck.
   - [job_manager.py](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/backend/api/job_manager.py) runs Modules 1–6 sequentially in a bounded `ThreadPoolExecutor` with wall-clock timeouts (`queued -> cloning -> scanning -> parsing -> graph_construction -> quality_analysis -> indexing -> ready`).

3. **Workspace UI & Secret Isolation (`M8 Frontend`)**:
   - React + TypeScript workspace ([App.tsx](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/App.tsx)) wraps routes in [ErrorBoundary.tsx](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/components/ErrorBoundary.tsx), visualizes graphs in [CytoscapeCanvas.tsx](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/components/CytoscapeCanvas.tsx), renders static source read-only in [CodeExplorerPage.tsx](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/pages/CodeExplorerPage.tsx), and streams citation-verified RAG answers via `/api/repositories/{id}/ask/stream` in [AIAssistantPage.tsx](file:///c:/Users/reddy/OneDrive/Desktop/CodeDNA/frontend/src/pages/AIAssistantPage.tsx).
   - Server secrets (`CODEDNA_LLM_API_KEY`, `CODEDNA_API_TOKEN`) remain strictly server-side; `/api/providers/status` returns only boolean availability and non-secret metadata.
