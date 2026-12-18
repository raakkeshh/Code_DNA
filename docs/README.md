# CodeDNA

**CodeDNA** is a static codebase analysis and change-impact prediction system for Python repositories. It extracts software components, builds dependency graphs, and surfaces structural insights without executing target code.

---

## Project Structure

```text
CodeDNA/
├── backend/
│   ├── api/                        # Module 8: FastAPI REST API, security, storage & background jobs
│   │   ├── app.py
│   │   ├── config.py
│   │   ├── deps.py
│   │   ├── job_manager.py
│   │   ├── schemas.py
│   │   ├── security.py
│   │   ├── storage.py
│   │   └── routers/
│   │       ├── analysis.py         # M3 graph, M4 impact & M5 quality endpoints
│   │       ├── code.py             # Overview, file tree, AST code explorer & symbols
│   │       ├── health.py           # Liveness, readiness & provider status
│   │       ├── intelligence.py     # M6 semantic search & M7 RAG endpoints
│   │       └── repositories.py     # GitHub URL, archive upload, jobs & deletion
│   ├── core/
│   │   ├── __init__.py
│   │   ├── architecture_analyzer.py # Module 5: SCC cycles, coupling, centrality & unreferenced checks
│   │   ├── code_chunker.py          # Module 6: AST-aware chunking, splitting & identifier normalization
│   │   ├── complexity_analyzer.py   # Module 5: Cyclomatic complexity, size, nesting & unused imports
│   │   ├── context_builder.py       # Module 7: Multi-source M2-M6 retriever, snapshots & budgeting
│   │   ├── embedding_engine.py      # Module 6: Lazy SentenceTransformer embeddings & L2 normalization
│   │   ├── graph_builder.py         # Module 3: NetworkX MultiDiGraph builder, loader & query API
│   │   ├── impact_analyzer.py       # Module 4: Reverse-BFS change impact & path explainer
│   │   ├── llm_provider.py          # Module 7: Mock, local Ollama & opt-in OpenAI-compatible adapters
│   │   ├── models.py                # Modules 1-7: JSON-serializable dataclasses
│   │   ├── parser.py                # Module 2: AST-based static Python parser
│   │   ├── pipeline.py              # End-to-end orchestration (Modules 1 -> 2 -> 3 -> 4 -> 5 -> 6 -> 7)
│   │   ├── prompt_builder.py        # Module 7: Intent-specific, injection-safe prompt builder
│   │   ├── quality_analyzer.py      # Module 5: Code smells, hotspots & normalized quality score
│   │   ├── query_analyzer.py        # Module 7: Deterministic intent & entity extraction
│   │   ├── rag_engine.py            # Module 7: Grounded RAG orchestrator, sufficiency & history
│   │   ├── rag_evaluator.py         # Module 7: Deterministic retrieval, citation & sufficiency metrics
│   │   ├── repository.py            # Module 1: GitHub URL validator, cloner & Git metadata
│   │   ├── response_validator.py    # Module 7: Provenance verification of [E#] citations & files
│   │   ├── risk_analyzer.py         # Module 4: Rule-based risk, blast radius & test finder
│   │   ├── scanner.py               # Module 1: Recursive Python file scanner & security filter
│   │   ├── semantic_search.py       # Module 6: Semantic, BM25 lexical, RRF hybrid search & evaluation
│   │   ├── symbol_resolver.py       # Module 3: Repository symbol table & conservative resolver
│   │   └── vector_store.py          # Module 6: Exact FAISS IndexFlatIP / NumPy index & safe persistence
│   ├── tests/                       # 173 automated backend unit & API integration tests
│   ├── Dockerfile
│   ├── .dockerignore
│   ├── main.py                      # CLI entry point (Modules 1-7)
│   └── requirements.txt
├── frontend/                        # Module 8: React + TypeScript + Tailwind + Cytoscape.js UI
│   ├── src/
│   │   ├── api/client.ts
│   │   ├── components/              # Layout shell, CodeDNA wordmark, CytoscapeCanvas, StatusBadge
│   │   ├── context/WorkspaceContext.tsx
│   │   ├── pages/                   # Overview, Repositories, CodeExplorer, Graph, Impact, Quality, Search, Assistant, Settings
│   │   ├── types/api.ts
│   │   └── utils/pythonHighlight.tsx
│   ├── Dockerfile
│   ├── nginx.conf
│   ├── package.json
│   └── vite.config.ts
├── docs/
│   ├── API.md
│   ├── DEPLOYMENT.md
│   ├── README.md
│   ├── .env.example
│   └── .gitignore
├── .env.example
├── docker-compose.yml
└── README.md
```

---

## Module 1 — Repository Ingestion Engine

### Overview

Module 1 validates public HTTPS GitHub repository URLs, safely shallow-clones repositories into isolated temporary directories, extracts Git metadata, recursively discovers Python source files with strict filtering and resource limits, and passes extracted `ScannedFile` objects directly into Module 2 (`CodeParser.parse_files()`).

### Ingestion Architecture

1. **`core/repository.py`**:
   - `validate_github_url()`: Strictly validates HTTPS `github.com/<owner>/<repo>` URLs using `urllib.parse.urlsplit` (distinct from remote existence checks).
   - `RepositoryManager`: Uses `subprocess.run(..., shell=False)` with argument lists, sanitized environment variables, disabled hooks/LFS/symlinks, shallow cloning (`--depth 1`), and `temporary_clone()` context manager cleanup (including Windows read-only `.git` object handling).
   - `extract_git_metadata()`: Extracts HEAD commit SHA and branch name via `git rev-parse`.
2. **`core/scanner.py`**:
   - `RepositoryScanner`: Walks repositories via `os.walk(..., followlinks=False)` in deterministic sorted order, pruning excluded directories and symlinks/junctions before traversal.
   - Extracts `ScannedFile` objects (`file_name`, `relative_path`, `extension`, `size_bytes`, `content`, `line_count`, `sha256`, `encoding`) with PEP 263 encoding support via `tokenize.detect_encoding`.
3. **`core/pipeline.py`**:
   - `scan_remote_repository()`, `analyze_remote_repository()`, and `analyze_local_repository()` connect Module 1 and Module 2 and ensure temporary directories are deleted after analysis.

### Input & Output Specifications (Module 1 + Module 2)

**Inputs:**
- Remote: Public HTTPS GitHub repository URL (`https://github.com/<owner>/<repo>[.git]`).
- Local: Local directory path (`analyze-local` works offline).

**Combined Output (`RepositoryAnalysisResult.to_dict()` / `.to_json()`):**
- `status`: `"success"` or `"partial"` (when files are skipped, limits are hit, or AST errors occur).
- `repository`: `name`, `owner`, `url`, `commit_sha`, `branch`, `ingested_at`, `scanned_file_count`, `total_source_bytes`, `language`. (No temporary paths are persisted.)
- `scan_summary`: `total_python_files`, `collected_files`, `skipped_files`, `total_source_bytes`, `status`, `warnings`, `errors`, `files_metadata` (raw source `content` is omitted).
- `ast_analysis`: Structured Module 2 `BatchParseResult`.

### File Scanning & Filtering Workflow

- **Default Excluded Directories**: `.git`, `.venv`, `venv`, `env`, `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.tox`, `node_modules`, `build`, `dist`, `site-packages` (pruned before descending).
- **Legitimate Source Preserved**: `tests/` and nested Python packages are scanned unless excluded via `excluded_patterns`.
- **Skipped Unsafe/Non-Source Entries**: Non-`.py` files, binary files (null bytes), unsupported encodings, symbolic links, Windows NTFS junctions (`FILE_ATTRIBUTE_REPARSE_POINT`), and sensitive files (`.env`, `.git/config`).

### Security Measures

- **Command Injection Prevention**: `subprocess.run(..., shell=False)` with explicit argument lists and `--` option terminator.
- **Git Hardening**: `GIT_TERMINAL_PROMPT=0`, `GIT_LFS_SKIP_SMUDGE=1`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=os.devnull`, `-c core.hooksPath=<devnull>`, `-c core.symlinks=false`, `-c credential.helper=`, and secret-stripped environment allowlist.
- **Path Containment**: `RepositoryScanner` and `CodeParser.parse_file(..., root_dir=...)` both verify resolved paths stay inside `root_dir`, rejecting traversal (`../`) and escaping symlinks.
- **No Code Execution**: Target repositories are never imported, installed, or passed to `eval()` / `exec()`.

### Configurable Resource Limits

| Limit | Default | Enforcement |
| :--- | :--- | :--- |
| Max individual file size | `1 MiB` (`1,048,576` bytes) | Direct pre-read & post-read check (`RepositoryScanner` & `CodeParser`) |
| Max Python files | `5,000` | Direct count cap; marks scan `"partial"` with warning |
| Max collected source size | `50 MiB` | Direct byte accumulator; marks scan `"partial"` with warning |
| Max traversal depth | `50` levels | Direct directory pruning with warning |
| Max scan duration | `60.0` seconds | Direct monotonic clock check between files |
| Git clone timeout | `120` seconds | Subprocess timeout (`RepositoryManager`) |
| Post-clone disk check | `200 MiB` | Soft post-clone check (true hard disk/CPU/network caps during cloning require OS/container isolation) |

### CLI Usage Examples

```powershell
# Scan a public GitHub repository (Module 1 only)
.\.venv\Scripts\python.exe main.py scan https://github.com/username/repository

# Full Module 1 + Module 2 analysis on a public GitHub repository
.\.venv\Scripts\python.exe main.py analyze https://github.com/username/repository

# Save combined analysis JSON to a file
.\.venv\Scripts\python.exe main.py analyze https://github.com/username/repository --output analysis.json

# Offline analysis of a local Python repository
.\.venv\Scripts\python.exe main.py analyze-local ./sample_project --output analysis.json
```

### Known Limitations (Module 1)

- **Python Only**: Only `.py` files are extracted in v1.
- **Host Isolation Boundary**: Application-level limits and Git flags do not replace OS/container sandboxing (Docker, cgroups, network egress rules) for untrusted public multi-tenant hosting.
- **Post-Clone Disk Check**: Disk size of a cloned repo is measured after `git clone --depth 1` completes; hard real-time disk quotas require OS/filesystem limits.

---

## Module 2 — AST-Based Code Parsing

### Overview

Module 2 converts raw Python source code into structured, JSON-serializable entities using Python 3.11's built-in `ast` module. It performs **pure static analysis**: target repository files are never executed (`eval`/`exec`) or imported.

Extracted entities:
- **Functions** (sync, `async`, nested, decorators, parameter kinds/types/defaults, return annotations, docstrings, method kind)
- **Classes** (base classes, decorators, method qualified names, class attributes, docstrings)
- **Imports** (`import`, `from ... import ...`, aliases, relative import levels)
- **Function & Method Calls** (caller scope, syntactic callee name, call type, explicit `unresolved` / `dynamic` status)
- **Variables** (module, class, instance `self.*`, function locals, constants, type-annotated assignments)
- **File-level Parse Errors** (syntax, encoding, size, and AST complexity errors isolated per file)

---

### AST Fundamentals

An **Abstract Syntax Tree (AST)** is a tree representation of syntactic structure produced by `ast.parse(source)`. Each Python construct (`FunctionDef`, `ClassDef`, `ImportFrom`, `Call`, `Assign`) becomes a typed node with source line ranges (`lineno`, `end_lineno`) and child nodes.

Module 2 uses `ast.NodeVisitor` to traverse this tree in depth-first order:
- Python dispatches `visit_<NodeType>` automatically as it walks the AST.
- `ast.unparse()` converts type annotations, decorators, base classes, and default values back into readable Python strings without evaluating expressions.
- `ast.get_docstring()` extracts cleaned module, class, and function docstrings safely.

---

### Parser Architecture

1. **`core/models.py`**: Defines typed `@dataclass(slots=True)` models (`ParameterInfo`, `FunctionInfo`, `ClassInfo`, `ImportInfo`, `FunctionCallInfo`, `VariableInfo`, `ParseErrorInfo`, `ParsedFileResult`, `BatchParseResult`) with `.to_dict()` and `.to_json()`.
2. **`core/parser.py`**:
   - `CodeParser`: Public API exposing `parse_source()`, `parse_file()`, and `parse_files()`.
   - `_check_ast_limits()`: Iterative stack-based guard verifying `max_ast_nodes` and `max_ast_depth` before traversal to prevent `RecursionError` on pathological inputs.
   - `_PythonASTVisitor`: Single-pass `ast.NodeVisitor` that maintains a lexical scope stack and records entities into `ParsedFileResult`.

---

### Input & Output Specifications

**Input (`CodeParser.parse_source` / `parse_file`):**
- `source: str` — UTF-8 Python source text (or disk path via `parse_file`).
- `file_path: str` — Relative path within the repository (e.g., `"services/auth.py"`).

**Output (`ParsedFileResult.to_dict()` / `.to_json()`):**

```json
{
  "file_path": "services/auth.py",
  "module_name": "services.auth",
  "status": "success",
  "functions": [
    {
      "name": "validate_user",
      "qualified_name": "services.auth.validate_user",
      "file_path": "services/auth.py",
      "start_line": 5,
      "end_line": 12,
      "parameters": [
        {
          "name": "username",
          "type_annotation": "str",
          "default_value": null,
          "kind": "positional_or_keyword"
        }
      ],
      "return_type": "bool",
      "decorators": [],
      "docstring": "Validate user credentials.",
      "parent_scope": "services.auth",
      "is_async": false,
      "method_kind": null
    }
  ],
  "classes": [],
  "imports": [],
  "function_calls": [],
  "variables": [],
  "errors": []
}
```

---

### Implementation Workflow

1. **Path & Module Normalization**: Convert `file_path` to forward slashes and derive `module_name` (e.g., `core/scanner.py` -> `core.scanner`, `core/__init__.py` -> `core`).
2. **Pre-Parse Guard**: Enforce `max_file_size_bytes` (default 1 MiB) and handle empty/comment-only files immediately.
3. **Safe AST Construction**: Parse with `ast.parse(..., type_comments=False)` catching `SyntaxError` and `ValueError`.
4. **Complexity Guard**: Iteratively check `max_ast_nodes` (default `100,000`) and `max_ast_depth` (default `300`).
5. **Single-Pass Traversal**: Walk the AST with `_PythonASTVisitor`, updating the scope stack and collecting functions, classes, imports, calls, and variables.
6. **Serialization**: Return `ParsedFileResult` ready for JSON export or direct consumption by Module 3.

---

### Scope Tracking

`_PythonASTVisitor` uses an explicit stack of `_ScopeFrame(scope_type, name, qualified_name)` initialized with the module frame:

- Entering `ClassDef`: pushes `("class", cls_name, f"{parent}.{cls_name}")`.
- Entering `FunctionDef` / `AsyncFunctionDef`: pushes `("function", fn_name, f"{parent}.{fn_name}")`.
- **Enclosing scope semantics**: Decorators, base classes, and default argument values are visited *before* pushing the new scope, so calls inside `@route("/")` or `def f(x=get_default())` are attributed to the enclosing scope.
- Exiting a class or function uses `try ... finally` to pop the scope stack cleanly.
- Assignments to `self.<attr>` inside a class method resolve to the nearest enclosing class with `scope_type="instance"`.

---

### How to Run the Parser

Activate or invoke the project virtual environment:

```powershell
# Run the built-in Module 2 demonstration on tests/fixtures/sample_code.py
.\.venv\Scripts\python.exe main.py demo

# Parse any Python file and output JSON
.\.venv\Scripts\python.exe main.py parse core/parser.py

# Original workspace listing behavior (no arguments)
.\.venv\Scripts\python.exe main.py
```

Programmatic usage:

```python
from core.parser import CodeParser

parser = CodeParser()
result = parser.parse_file("tests/fixtures/sample_code.py", root_dir=".")
print(result.to_json())
```

---

### How to Run Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

---

### Connecting Module 1, Module 2, Module 3, and Module 4

```text
[Module 1: Ingestion] ---> [Module 2: AST Parser] ---> [Module 3: Dependency Graph] ---> [Module 4: Impact Analysis]
 (repository/scanner)            (parser.py)            (symbol_resolver/graph_builder)     (impact/risk_analyzer)
```

- **Module 1 -> Module 2 Integration** (`core/pipeline.py`):
  `RepositoryScanner.scan_directory()` produces `ScannedFile` objects (`relative_path`, `content`, plus metadata) that are passed directly into `CodeParser().parse_files(scan_result.files)`.
- **Module 2 -> Module 3 Integration** (`core/pipeline.py`):
  `DependencyGraphBuilder.build_from_analysis()` constructs a repository-wide `SymbolTable`, resolves imports, inheritance, and calls conservatively via `SymbolResolver`, and outputs a queryable `DependencyGraph`.
- **Module 3 -> Module 4 Integration** (`core/pipeline.py` & `core/impact_analyzer.py`):
  `ImpactAnalyzer.analyze()` consumes a `DependencyGraph` (built live or reloaded via `load_graph_from_json_file()`) and runs reverse-BFS over incoming dependency edges without reversing the stored graph direction.

---

## Module 3 — Dependency Graph Engine

### Overview

Module 3 transforms Module 2's per-file AST extractions into a repository-wide directed multigraph (`networkx.MultiDiGraph`). It links files, classes, functions, methods, nested functions, and external libraries while separating confirmed matches from heuristic, ambiguous, unresolved, and dynamic expressions.

### Dependency Graph Architecture

1. **`core/symbol_resolver.py`**:
   - `SymbolTable`: Indexes modules, files, classes, functions, methods, nested functions, module variables, and typed locals with collision-free deterministic node IDs (`class:<file>:<qname>@L<line>`, `func:<file>:<qname>@L<line>`).
   - `SymbolResolver`: Resolves internal absolute/relative imports, stdlib (`sys.stdlib_module_names`) vs. third-party externals, class inheritance, `self.method()`/`cls.method()` calls, and bare/attribute function calls conservatively (accounting for local variable/parameter shadowing).
2. **`core/graph_builder.py`**:
   - `DependencyGraphBuilder`: Builds the `networkx.MultiDiGraph`, enforces configurable `max_nodes` (`50,000`), `max_edges` (`200,000`), `max_candidates` (`25`), and `max_json_bytes` (`50 MiB`), and aggregates repeated call sites (`occurrence_count`, `line_numbers`).
   - `DependencyGraph`: Exposes reusable query methods, `project_file_dependencies()`, `get_statistics()`, and deterministic JSON serialization (`schema_version = "1.0.0"`).

### Edge Direction & Relationships

All dependency edges follow **`Dependent component -> Dependency`**:
- `IMPORTS`: File/scope imports a module or symbol.
- `CALLS`: Function, method, or module-level scope calls another callable.
- `INHERITS`: Subclass inherits a base class.
- `CONTAINS`: Structural ownership (`repository -> file -> class/function -> method/nested_function`), strictly separated from dependency queries (`include_containment=False` by default).

### Resolution Statuses & Confidence Categories

- **Statuses**: `resolved`, `heuristic`, `external`, `unresolved`, `dynamic`, `ambiguous`.
- **Evidence-Based Confidence Categories** (no fabricated probabilities): `exact_ast_match`, `lexical_scope_match`, `import_binding_match`, `class_hierarchy_match`, `external_stdlib`, `external_third_party`, `ambiguous_candidates`, `unresolved_static`, `dynamic_expression`.

### CLI Usage (Module 3)

```powershell
# Build a dependency graph from a public GitHub repository
.\.venv\Scripts\python.exe main.py graph https://github.com/username/repository --output graph.json

# Build a dependency graph from a local Python repository (offline)
.\.venv\Scripts\python.exe main.py graph-local . --output local_graph.json

# Build a dependency graph from existing Module 2 / Module 1+2 JSON
.\.venv\Scripts\python.exe main.py graph-from-json analysis.json --output graph.json
```

### Known Limitations (Module 3)

- **Package-Root Assumption**: Repository root is assumed to be the Python import root (with `src.` fallback marked `heuristic`). Running `graph-local ./subpkg` instead of `.` shifts import resolution root to `subpkg/`.
- **Dynamic & Duck-Typed Calls**: Expressions like `handlers[key]()`, `getattr(obj, m)()`, `factory().run()`, or untyped `obj.method()` are recorded transparently as `dynamic` or `unresolved` rather than guessed.
- **Wildcard Imports**: `from mod import *` only resolves conservatively when a single unambiguous internal target exists.

---

## Module 4 — Change Impact Analysis Engine

### Overview

Module 4 identifies direct and indirect structural dependents when a developer modifies one or more files, classes, functions, or methods. It explains each impact with shortest dependency paths, computes blast radius and rule-based risk levels, and suggests relevant Python tests without executing repository code or tests.

### Change Impact Architecture

1. **`core/impact_analyzer.py`**:
   - `ImpactAnalyzer`: Resolves targets unambiguously (rejecting missing or ambiguous queries), optionally expands `file`/`class` targets to their `CONTAINS`-owned Depth-0 seeds (`expand_container_targets=True`), runs cycle-safe reverse BFS with `collections.deque`, reconstructs bounded shortest paths, and separates unresolved/dynamic/heuristic uncertainties into `limitations`.
   - `ImpactConfig`: Configures `max_depth` (`50`), `max_impacted_nodes` (`10,000`), `max_paths_per_component` (`3`), `max_duration_seconds` (`30.0`), `allowed_relationships` (`IMPORTS`, `CALLS`, `INHERITS`), `include_heuristic` (`False`), and `expand_container_targets` (`True`).
2. **`core/risk_analyzer.py`**:
   - `compute_impact_summary()`: Calculates direct (`depth == 1`), indirect (`depth >= 2`), affected files/functions/classes/methods, and blast radius percentage against `(eligible_internal_components - len(seed_ids))`.
   - `RiskAnalyzer` & `RiskThresholds`: Deterministic, transparent rule-based scoring (`low`, `medium`, `high`, `critical`, `unknown`) with human-readable `reasons`.
   - `identify_relevant_tests()`: Prioritizes graph-backed test paths (`graph_dependency_path`) followed by filename heuristics (`naming_heuristic`).
3. **`core/graph_builder.py`**:
   - `load_graph_payload()` / `load_graph_from_json_file()`: Validates `schema_version`, `graph_type`, `edge_direction`, unique node IDs, valid edge endpoints/relationships/statuses, and resource limits (`50 MiB` JSON limit) while recomputing summary counts directly from graph content.

### Reverse BFS & Impact Classification

- **Depth 0**: Changed target(s) plus optional conservative containment seeds (`file_containment` / `class_containment`).
- **Depth 1 (Direct Impact)**: Internal components with an incoming `IMPORTS`, `CALLS`, or `INHERITS` edge pointing to a Depth-0 seed.
- **Depth >= 2 (Indirect Impact)**: Transitive internal dependents discovered layer by layer via `collections.deque` and a `dist` / visited map (safely terminating on circular dependencies).
- **Paths**: Reconstructed in `dependent -> dependency` order (e.g., `crawler.crawl -> crawler.fetch_page -> crawler.fetch_with_requests`) and marked `heuristic_path` if any edge on the path is `heuristic`.

### Risk Assessment Rules

When `total_impacted_components == 0`, risk is `unknown` if the analysis was partial or uncertainty records exist, otherwise `low`. For nonzero impacts, points accumulate from configurable thresholds (`RiskThresholds`):
- Direct impacts: `>=1` (+1), `>=4` (+2), `>=10` (+3)
- Total impacted components: `>=3` (+1), `>=8` (+2), `>=20` (+3)
- Affected files: `>=2` (+1), `>=4` (+2), `>=8` (+3)
- Max depth: `>=2` (+1), `>=4` (+2)
- Blast radius %: `>=15%` (+1), `>=40%` (+2)
- High hub fan-in (`>=10` incoming edges): +1
- No relevant tests identified: +1

Mapping: `0–1` = `low`, `2–4` = `medium`, `5–7` = `high`, `>=8` = `critical`.

### CLI Usage (Module 4)

```powershell
# Analyze impact on a remote GitHub repository
.\.venv\Scripts\python.exe main.py impact https://github.com/username/repository --target auth.validate_user

# Analyze impact on a local repository
.\.venv\Scripts\python.exe main.py impact-local . --target core.parser.CodeParser.parse_source --output local_impact_report.json

# Analyze impact using an existing Module 3 graph JSON
.\.venv\Scripts\python.exe main.py impact-from-graph shl_graph.json --target crawler.fetch_with_requests --output shl_impact_report.json

# Analyze multiple targets with depth limit
.\.venv\Scripts\python.exe main.py impact-local . --target core/parser.py --target core/scanner.py --max-depth 5
```

### Known Limitations of Static Impact Analysis

- **Potential vs. Runtime Impact**: Graph paths indicate *structural* dependency possibilities, not guaranteed runtime failures.
- **Unresolved & Dynamic Edges**: Unresolved attribute calls (`r.raise_for_status()`), dynamic dispatch (`handlers[key]()`), and reflection are excluded from confirmed impacts and reported under `limitations`.
- **Heuristic Test Matching**: Filename-matched test suggestions (`naming_heuristic`) do not guarantee test execution coverage.

---

## Module 5 — Architecture and Code Quality Analysis Engine

### Overview

Module 5 evaluates repository architecture and code maintainability using the Module 3 dependency graph and in-memory AST source analysis. It detects circular dependencies, measures cyclomatic complexity, computes coupling and centrality metrics, detects selected code smells conservatively, ranks architectural hotspots, and computes a transparent normalized quality score (0–100) when complete source evidence is available.

### Architecture & Quality Pipeline

```text
Modules 1 & 2 (ScannedFiles + AST) ──► ComplexityAnalyzer (complexity, nesting, size, unused imports)
                                                 │
Module 3 (DependencyGraph) ───────────► ArchitectureAnalyzer (SCC cycles, coupling, centrality)
                                                 │
                                                 ▼
                                        QualityAnalyzer (smells, hotspots, normalized quality score)
```

### Circular Dependency Detection (SCC)

- Uses Tarjan's Strongly Connected Components (`nx.strongly_connected_components`) on internal file and symbol projections (`CONTAINS` and external nodes excluded; self-recursive `f -> f` excluded).
- Extracts shortest representative cycles via BFS (`cycle_path`), distinguishing `module_import_cycle` from `cross_component_cycle` and tracking `heuristic` edges separately.

### Cyclomatic Complexity Counting Rules

- Baseline = `1` per function, method, or async function (nested functions and classes are isolated and scored independently).
- Increments: `if`/`elif` (`+1`), `for`/`async for`/`while` (`+1`), conditional `IfExp` (`+1`), `BoolOp` (`+(len(values) - 1)`), `ExceptHandler` (`+1`), comprehension `if` filters (`+1` each), and non-wildcard `match`/`case` (`+1` each).
- Categories (project conventions, configurable): `1–5` (`low`), `6–10` (`moderate`), `11–20` (`high`), `>20` (`very_high`).

### Coupling, Centrality, and Hotspots

- **File Coupling (`CouplingMetric`)**: Counts *unique* neighboring dependent/dependency files (`internal_fan_in`, `internal_fan_out`, `external_fan_out`) so repeated calls between the same two files do not inflate coupling.
- **Centrality**: Computes `in_degree_centrality`, `out_degree_centrality`, pure-Python `pagerank`, and size-bounded `betweenness_centrality` (`<= 500` file nodes).
- **Hotspots (`ArchitectureHotspot`)**: Prioritizes components combining multiple distinct indicators (complexity, fan-in/centrality, fan-out coupling, circular dependencies, and bounded Module 4 impact reach on top candidates).

### Source-Based vs. Graph-Only Analysis

- **Full Mode (`quality` / `quality-local`)**: Analyzes scanned source code in memory (`coverage.source_quality_analysis = "complete"`) without persisting raw source code in the report.
- **Graph-Only Mode (`quality-from-graph`)**: Runs architecture metrics (SCC cycles, coupling, centrality, graph hotspots, unreferenced symbols) while setting `coverage.source_quality_analysis = "unavailable"`, `quality_score = null`, and `quality_score_status = "insufficient_evidence"`.

### CLI Usage (Module 5)

```powershell
# Full quality analysis on a public GitHub repository
.\.venv\Scripts\python.exe main.py quality https://github.com/username/repository --output repo_quality_report.json

# Full quality analysis on a local repository with custom complexity & severity filter
.\.venv\Scripts\python.exe main.py quality-local . --output local_quality_report.json
.\.venv\Scripts\python.exe main.py quality-local . --max-complexity 10 --severity high

# Graph-only architecture analysis from an existing Module 3 graph JSON
.\.venv\Scripts\python.exe main.py quality-from-graph shl_graph.json --output shl_architecture_report.json
```

---

## Module 6 — Semantic Code Search Engine

### Overview

Module 6 enables natural-language and hybrid code search across analyzed Python repositories without executing or importing target code. It performs AST-aware code chunking while `ScannedFile` objects are in memory, embeds code + normalized identifiers using a local `SentenceTransformer` model (`sentence-transformers/all-MiniLM-L6-v2` by default), stores L2-normalized float32 vectors in an exact FAISS `IndexFlatIP` (with exact NumPy cosine fallback), supports BM25 lexical and Reciprocal Rank Fusion (RRF) hybrid search, persists validated indexes under `indexes/<name>/`, and exports retrieval responses ready for Module 7 (RAG).

### Pipeline & Retrieval Architecture

```text
Module 1 (ScannedFile) ──► ASTCodeChunker (functions, classes, methods, nested, modules + splitting)
                                 │
                                 ▼
                           EmbeddingEngine (SentenceTransformer lazy CPU/GPU + L2 normalization)
                                 │
                                 ▼
                           VectorStore (FAISS IndexFlatIP / NumPy fallback + manifest SHA-256)
                                 │
   Natural Language Query ───────┴──► SemanticSearchEngine (semantic | BM25 lexical | RRF hybrid)
```

### Key Features

- **AST-Aware Chunking (`core/code_chunker.py`)**: Extracts logical boundaries (`function`, `async_function`, `method`, `nested_function`, `class`, `module`) linked via `graph_node_id` to Module 3, splits oversized blocks at statement boundaries with overlap, and normalizes `snake_case`/`camelCase`/`PascalCase` identifiers into searchable words without altering raw code excerpts.
- **Embeddings & Cosine Similarity (`core/embedding_engine.py`)**: Lazy-loads local `SentenceTransformer` weights (`trust_remote_code` never enabled), supports query/document prefixes, enforces query bounds, and L2-normalizes vectors so exact inner product (`IndexFlatIP`) equals cosine similarity.
- **Persistence & Incremental Caching (`core/vector_store.py`)**: Persists `manifest.json`, `chunks.json`, `embeddings.npy` (`allow_pickle=False`), and `index.faiss`. Rebuilds FAISS from validated arrays on load, checks SHA-256 integrity, enforces path containment on index names, and reuses unchanged chunk embeddings via `content_hash`.
- **Hybrid Ranking, Filtering & Evaluation (`core/semantic_search.py`)**: Combines semantic cosine ranks with Okapi BM25 identifier/token ranks via RRF (`1 / (k + rank)`), pre-filters by `file_path_prefix`, `symbol_type`, `qualified_name_prefix`, or `exclude_tests`, deduplicates split subchunks, optionally attaches Module 3/5 context, and computes Recall@1/3/5, Precision@K, MRR, and nDCG@5.

### Security & Storage Notes

- Persisted `chunks.json` stores extracted source excerpts intentionally for search/RAG; generated indexes (`indexes/`) are git-ignored by default and can be deleted via `main.py indexes delete <name>`.
- Untrusted `pickle` and arbitrary binary FAISS deserialization are never used; arrays are loaded with `np.load(..., allow_pickle=False)` and integrity-verified against `manifest.json`.

### CLI Usage (Module 6)

```powershell
# Index a local repository (offline after model is cached)
.\.venv\Scripts\python.exe main.py index-local . --name codedna

# Index a public GitHub repository (cleans up temp clone after chunking/indexing)
.\.venv\Scripts\python.exe main.py index https://github.com/raakkeshh/SHL_Final --name shl_final

# Query using hybrid (default), semantic, or lexical mode with metadata filters
.\.venv\Scripts\python.exe main.py search codedna --query "Where does the application validate GitHub URLs?" --mode hybrid --top-k 5 --exclude-tests

# Evaluate retrieval metrics against a labeled query dataset
.\.venv\Scripts\python.exe main.py evaluate-search codedna --dataset tests/fixtures/search_queries.json --output search_evaluation.json

# List or delete saved indexes
.\.venv\Scripts\python.exe main.py indexes list
.\.venv\Scripts\python.exe main.py indexes delete shl_final
```

---

## Module 7 — Retrieval-Augmented Generation (RAG) & AI-Powered Code Intelligence

### Overview

Module 7 builds an evidence-grounded AI code intelligence assistant on top of Modules 1–6. Instead of generating unverified chatbot prose, CodeDNA classifies developer intent deterministically, gathers multi-source evidence (AST signatures, NetworkX call/import/inheritance edges, reverse-BFS impact paths, cyclomatic complexity/hotspot findings, and hybrid semantic + BM25 code chunks), formats token-budgeted evidence with stable `[E1]`, `[E2]` identifiers, isolates untrusted source code from instructions, validates provenance citations, and explicitly rejects out-of-scope questions when repository evidence is insufficient.

### Architecture & RAG Workflow

```text
User Question
   │
   ▼
QueryAnalyzer (11 intents, canonical partial dotted symbol & entity extraction, ambiguity flags)
   │
   ▼
ContextBuilder (Modules 2–6 multi-source retrieval, location focus, split-neighbor expansion, snapshot hash & strict E1 budgeting)
   │
   ▼
Evidence Sufficiency Gate ──(insufficient / out-of-scope)──► Grounded Rejection Message
   │ (sufficient / partial)
   ▼
PromptBuilder (<UNTRUSTED_CODE_DATA> escaping + intent template + bounded snapshot-pinned history)
   │
   ├──► Retrieval-Only Mode (--retrieval-only) ──► Direct Traceable Evidence Response
   │
   └──► LLMProvider (mock | ollama | openai_compatible opt-in; HTTP 3xx redirects blocked)
           │
           ▼
     ResponseValidator (strict [E#] brackets, normalized paths, line ranges, dotted symbols + repair / fallback)
           │
           ▼
     Structured RAGResponse JSON (ask & validated stream_ask)
```

### Multi-Source Integration (Modules 1–6)

- **Module 2 (`--analysis`)**: AST signatures, parameters, docstrings, and imports.
- **Module 3 (`--graph`)**: Resolved callers, callees, inheritance edges, canonical node resolution (partial dotted names such as `CodeParser.parse_source` resolve without parent-class substitution), and file dependencies.
- **Module 4 (via `--graph`)**: Deterministic reverse-BFS direct/indirect impacted components, structural risk levels, and non-executed test hints.
- **Module 5 (`--quality`)**: Cyclomatic complexity, SCC circular dependency paths, coupling metrics, and ranked architectural hotspots (prioritized selectively by intent so implementation-location queries keep focus on source code).
- **Module 6 (`indexes/<name>`)**: Exact symbol lookup, hybrid FAISS/NumPy + BM25 RRF code search, pre-embedding tokenizer validation, `source_snapshot_hash` tracking (`IndexManifest` v`1.2.0`), and neighboring `#part2` implementation expansion for split functions.

### Provider Configuration & Real Local LLM Verification

Copy `.env.example` to `.env` (git-ignored) or export environment variables:

```powershell
# Default offline test/demo mode (deterministic grounded evidence synthesizer)
.\.venv\Scripts\python.exe main.py ask codedna --query "How does repository scanning work?"

# Local Ollama provider (requires Ollama installed & running at http://localhost:11434)
# Setup: install Ollama (https://ollama.com), run `ollama pull qwen2.5-coder:7b`, then run:
.\.venv\Scripts\python.exe main.py ask codedna --query "What happens if CodeParser.parse_source changes?" --graph codedna_graph.json --quality codedna_quality_report.json --provider ollama --model qwen2.5-coder:7b

# Retrieval-only mode (no LLM calls)
.\.venv\Scripts\python.exe main.py ask codedna --query "Where is cyclomatic complexity calculated?" --retrieval-only

# Optional remote OpenAI-compatible provider (explicit opt-in + API key required)
$env:CODEDNA_LLM_API_KEY="your-key"
.\.venv\Scripts\python.exe main.py ask codedna --query "What happens if CodeParser.parse_source changes?" --graph codedna_graph.json --provider openai_compatible --model gpt-4o-mini --allow-remote --output rag_response.json
```

### CLI Usage & Evaluation (Module 7)

```powershell
# Rebuild graph, quality report, and search index from current source snapshot
.\.venv\Scripts\python.exe main.py graph-local . --output codedna_graph.json
.\.venv\Scripts\python.exe main.py quality-local . --output codedna_quality_report.json
.\.venv\Scripts\python.exe main.py index-local . --name codedna --rebuild

# Grounded question with Module 3 graph + Module 5 quality context
.\.venv\Scripts\python.exe main.py ask codedna --query "What happens if CodeParser.parse_source changes?" --graph codedna_graph.json --quality codedna_quality_report.json --output rag_response.json

# Evaluate symbol/file retrieval, intent accuracy, citation validity & out-of-scope rejection across 22 questions
.\.venv\Scripts\python.exe main.py evaluate-rag codedna --dataset tests/fixtures/rag_questions.json --graph codedna_graph.json --quality codedna_quality_report.json --output rag_evaluation.json
```

### Evaluation Methodology

- **Deterministic Metrics (`RAGEvaluationResult` v`1.1.0`)**: `evaluate_rag_dataset()` reports separate **symbol-level** (`symbol_metrics`, `retrieval_symbol_metrics`) and **file-level** (`file_metrics`, `retrieval_file_metrics`) unclipped Recall@1/3/5, Precision@1/3/5, Hit Rate@1/3/5, and MRR over deduplicated targets/results; `intent_accuracy`; `citation_validity_rate`; `citation_coverage_rate` (fraction of presented `EvidenceItem` IDs validly cited); `out_of_scope_rejection_rate`; `sufficiency_accuracy`; latencies; and `provider_failure_count` (unlabeled questions and provider failures are excluded from positive denominators, and unavailable metrics report `null` / `not_applicable`).
- **Separation from Live LLM Quality**: Automated evaluation with `MockLLMProvider` verifies deterministic retrieval, provenance formatting, and sufficiency gates—never misreported as real-world LLM reasoning quality. Live Ollama verification remains pending on environments without Ollama installed locally.

### Security, Privacy & Known Limitations

- **Read-Only & Local by Default**: Repository code is never executed or imported, local providers never silently fall back to remote APIs, remote providers require explicit `--allow-remote`, HTTP 3xx redirects are blocked (`_NoRedirectHandler`) so code context and API keys cannot be redirected, and API keys are never written to JSON outputs or logs.
- **Snapshot & Budget Guarantees**: `source_snapshot_hash` detects uncommitted edits separately from Git `commit_sha`; `ContextBuilder` enforces budgets across every block including `E1` (trimming `summary_facts`, updating `end_line`, and labeling `token_count_method`); and `stream_ask()` emits `[PRELIMINARY - UNVERIFIED STREAM START]` before streaming unverified chunks and appends a final `[VALIDATION: ...]` result.
- **Prompt Injection Defense**: Analyzed source excerpts and docstrings are escaped (`</UNTRUSTED_CODE_DATA>`) and isolated inside data delimiters; LLM prompts explicitly forbid executing embedded directives.
- **Known Limitations**: Strict `[E#]` citation validation verifies bracketed provenance IDs, normalized repository-relative paths, explicit line ranges, and referenced qualified symbols rather than guaranteeing complete semantic truth of generated prose; `all-MiniLM-L6-v2` cosine similarity thresholds remain heuristic signals rather than calibrated probabilities; full M3/M4/M5 answers require passing `--graph` / `--quality` artifacts; live local LLM verification depends on an active Ollama daemon and model.

---

### Known Limitations of Static AST Analysis

- **Dynamic dispatch & reflection**: Calls via `getattr()`, `handlers[key]()`, metaclasses, or runtime monkey-patching cannot be statically resolved to exact targets (explicitly flagged `resolution_status="dynamic"`).
- **Duck typing & type inference**: Without runtime execution or full-program type inference, `obj.method()` only records `"obj.method"` as `unresolved`; cross-file symbol resolution belongs to Module 3.
- **Conditional / runtime imports**: `try/except ImportError` or `importlib.import_module("...")` dynamic imports are only captured syntactically (or as call expressions for `importlib`).
- **Same-scope redefinitions**: Conditional `if/else` function redefinitions in the same lexical scope share the same qualified name.

---

## Module 8 — Full-Stack Workspace, Visualization & Deployment

### Full-Stack System Architecture

```text
Browser (React 18 + TypeScript + Tailwind + Cytoscape.js + Recharts)
   │
   ├── Vite Dev Proxy (/api/*) or Nginx Reverse Proxy (/api/*)
   ▼
FastAPI REST API (backend/api/)
   ├── Security Guards (GitHub URL checks, ZIP/tar.gz bomb & traversal protection,
   │                    per-IP rate limiter, optional Bearer auth, CORS allow-list)
   ├── AnalysisJobManager (ThreadPoolExecutor: Cloning → Scanning → Parsing →
   │                       Graph Construction → Quality Analysis → Indexing → Ready)
   └── Core Static Intelligence Engines (Modules 1–7)
           └── Isolated Per-Repository Persistence (CODEDNA_STORAGE_DIR/repositories/<repo_id>/)
```

### Verified Implementation Highlights
- **Restrained Engineering UI**: `#F7F8F4` main canvas, `#FFFFFF` surfaces, `#DCE2DB` borders, `#526B58` primary accent, `#26332D` primary ink, `#69766D` muted text, original SVG graph wordmark, responsive desktop sidebar + mobile drawer.
- **9 Functional Views**: Overview, Repositories (GitHub HTTPS / safe `.zip` & `.tar.gz` archive upload / sample fixtures + live 7-stage progress stepper + delete confirmation), Code Explorer (directory tree, tokenized syntax-highlighted Python viewer, AST & dependency inspector), Dependency Graph (Cytoscape.js file/symbol views, relationship edge styles, cycle highlighting, subgraph zoom/PNG export), Impact Analysis (reverse-BFS blast radius, risk badge, dependency paths, subgraph), Code Quality (sortable tables & filters), Semantic Search (hybrid/semantic/lexical + click-to-open), AI Assistant (`Mock`, `Retrieval-Only`, `Ollama`, opt-in `OpenAI-Compatible`, clickable `[E#]` citations, `module2_ast`–`module6_search` provenance), and Settings.
- **Documentation Links**: See [API Reference](API.md) and [Deployment Guide](DEPLOYMENT.md) for endpoint contracts, Windows PowerShell startup commands, Docker Compose usage, and hosting resource constraints.

### Interview Demonstration Workflow
1. **Register & Index**: Load a sample fixture or upload a Python `.zip`/`.tar.gz` archive in **Repositories** and watch the 7 background stages complete.
2. **Inspect Architecture**: Open **Overview** for complexity distribution & hotspots, then switch to **Dependency Graph** (Cytoscape.js) to trace `IMPORTS`, `CALLS`, and `INHERITS` edges and highlight strongly connected cycles.
3. **Predict Change Impact**: Click any node (`Analyze Change Impact`) to traverse incoming edges via reverse BFS and inspect the depth-1/depth-2 subgraph and non-executed test hints.
4. **Search & Ask Grounded AI**: Query behavior in **Semantic Search**, jump directly into **Code Explorer** at exact line numbers, and ask **AI Assistant** to observe `[E#]` citation provenance across Modules 2–6.

### Visual & Live LLM Verification Notes
- Verified full-stack HTTP integration through the Vite proxy (`127.0.0.1:5181/api/*` → FastAPI `127.0.0.1:8011`) with real `all-MiniLM-L6-v2` embeddings and FAISS indexing, plus `npm run test` (`2 passed`) and `npm run build`.
- Chrome DevTools visual screenshots and Docker daemon container startup (`docker compose up`) remain pending on hosts where Chrome remote debugging (`DevToolsActivePort`) and the Docker Desktop Linux engine are not running. Live Ollama verification also remains pending until `ollama` and a local model are installed.

# CodeDNA — Static Codebase Intelligence & Change Impact Platform

CodeDNA analyzes Python repositories without executing target code, extracting AST structures, dependency graphs, reverse-BFS change impact paths, architecture/quality metrics, hybrid semantic+BM25 search indexes, and evidence-grounded RAG insights through both a CLI and a full-stack React + FastAPI web workspace.

## Quick Start (Windows PowerShell)

### 1. Start the Backend API
```powershell
cd backend
.\.venv\Scripts\python.exe -m uvicorn api.app:app --host 127.0.0.1 --port 8000 --reload
```

### 2. Start the Frontend Workspace
```powershell
cd frontend
npm install
npm run dev -- --host 127.0.0.1 --port 5173
```
Open `http://127.0.0.1:5173` (interactive API docs at `http://127.0.0.1:8000/docs`).

### 3. Docker Compose Deployment
```powershell
Copy-Item .env.example .env
docker compose up --build -d
```
Frontend + Nginx reverse proxy runs on `http://localhost:8080`, backed by FastAPI on `http://localhost:8000` with persistent `codedna_data` and `codedna_hf_cache` volumes.

## Automated Tests & Verified Baseline

- **Backend**: `173 passed` via `.\.venv\Scripts\python.exe -m pytest -p no:faulthandler -v` (covering Modules 1–8 including FastAPI integration, security traversal/zip-bomb/rate-limit tests, and AST evidence loading).
- **Frontend**: `2 passed` Vitest component tests + strict TypeScript compilation and Vite production bundle (`npm run test`, `npm run build`).
- **Live Proxy + Real Embedder E2E**: Verified sample fixture ingestion, background job completion, overview, file graph, impact analysis, quality report, `all-MiniLM-L6-v2` + FAISS hybrid search, mock-provider RAG (`module2_ast` through `module6_search`), and deletion through the live Vite `/api` proxy.

## Documentation

- [Complete Architecture & Modules 1–8 Guide](docs/README.md)
- [REST API Reference](docs/API.md)
- [Deployment, Docker & Security Guide](docs/DEPLOYMENT.md)

