"""Overview, file tree, AST Code Explorer, and symbol directory endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status

from api.deps import get_current_user_id, get_store, require_auth
from api.schemas import (
    FileDetailResponse,
    FileTreeResponse,
    OverviewResponse,
    SymbolListResponse,
)
from api.storage import RepositoryStore
from core.parser import normalize_relative_path

router = APIRouter(tags=["explorer"], dependencies=[Depends(require_auth)])


@router.get("/repositories/{repo_id}/overview", response_model=OverviewResponse)
def get_repository_overview(
    repo_id: str,
    owner_id: str = Depends(get_current_user_id),
    store: RepositoryStore = Depends(get_store),
) -> OverviewResponse:
    """Return aggregated repository statistics, complexity buckets, and recent jobs."""
    rec = store.require_ready_repo(repo_id, owner_id)
    _rec, parse_result, graph, _qr, _se = store.load_artifacts(repo_id, owner_id)
    quality_payload = store.load_quality_payload(repo_id, owner_id)

    comp_metrics = quality_payload.get("complexity_metrics") or []
    bucket_counts = {"low": 0, "moderate": 0, "high": 0, "very_high": 0}
    for cm in comp_metrics:
        cat = str(cm.get("complexity_category", "low"))
        if cat in bucket_counts:
            bucket_counts[cat] += 1
    complexity_distribution = [
        {"category": "Low (1-5)", "key": "low", "count": bucket_counts["low"]},
        {"category": "Moderate (6-10)", "key": "moderate", "count": bucket_counts["moderate"]},
        {"category": "High (11-20)", "key": "high", "count": bucket_counts["high"]},
        {"category": "Very High (>20)", "key": "very_high", "count": bucket_counts["very_high"]},
    ]

    graph_stats = graph.get_statistics()
    nodes_by_type = graph_stats.nodes_by_type
    component_breakdown = [
        {"type": "Files", "count": nodes_by_type.get("file", 0)},
        {"type": "Classes", "count": nodes_by_type.get("class", 0)},
        {"type": "Functions", "count": nodes_by_type.get("function", 0)},
        {"type": "Methods", "count": nodes_by_type.get("method", 0)},
        {"type": "Nested Functions", "count": nodes_by_type.get("nested_function", 0)},
    ]

    top_hotspots = (quality_payload.get("architecture_hotspots") or [])[:8]
    recent_jobs = store.list_jobs_for_repo(repo_id, owner_id)[:6]

    warnings = list(dict.fromkeys(rec.warnings + (quality_payload.get("warnings") or [])))
    return OverviewResponse(
        repository=rec,
        complexity_distribution=complexity_distribution,
        component_breakdown=component_breakdown,
        top_hotspots=top_hotspots,
        recent_jobs=recent_jobs,
        warnings=warnings[:20],
    )


@router.get("/repositories/{repo_id}/reports")
def get_repository_reports(
    repo_id: str,
    owner_id: str = Depends(get_current_user_id),
    store: RepositoryStore = Depends(get_store),
) -> dict:
    """Return high-level summary metadata across M2 analysis, M3 graph, M5 quality, and M6 index."""
    rec = store.require_ready_repo(repo_id, owner_id)
    _rec, parse_result, graph, _qr, search_engine = store.load_artifacts(repo_id, owner_id)
    quality_payload = store.load_quality_payload(repo_id, owner_id)
    return {
        "repository": rec.model_dump(),
        "ast_summary": {
            "total_files": parse_result.total_files if parse_result else 0,
            "succeeded_files": parse_result.succeeded_files if parse_result else 0,
            "failed_files": parse_result.failed_files if parse_result else 0,
        },
        "graph_summary": graph.get_statistics().to_dict(),
        "quality_summary": quality_payload.get("summary", {}),
        "quality_coverage": quality_payload.get("coverage", {}),
        "search_manifest": (
            search_engine.manifest.to_dict()
            if search_engine and search_engine.manifest
            else None
        ),
    }


@router.get("/repositories/{repo_id}/files", response_model=FileTreeResponse)
def list_repository_files(
    repo_id: str,
    owner_id: str = Depends(get_current_user_id),
    store: RepositoryStore = Depends(get_store),
) -> FileTreeResponse:
    """Return repository-relative Python files and per-file AST counts."""
    store.require_ready_repo(repo_id, owner_id)
    scanned = store.load_scanned_files(repo_id, owner_id)
    analysis = store.load_analysis_payload(repo_id, owner_id)
    ast_files = (analysis.get("ast_analysis") or {}).get("files", [])
    ast_by_path = {
        str(f.get("file_path", "")).replace("\\", "/"): f
        for f in ast_files
    }

    items: list[dict] = []
    for sf in scanned:
        rel = str(sf.get("relative_path", "")).replace("\\", "/")
        parsed = ast_by_path.get(rel, {})
        items.append(
            {
                "file_path": rel,
                "file_name": sf.get("file_name", rel.rsplit("/", 1)[-1]),
                "line_count": sf.get("line_count", 0),
                "size_bytes": sf.get("size_bytes", 0),
                "sha256": sf.get("sha256", ""),
                "functions_count": len(parsed.get("functions") or []),
                "classes_count": len(parsed.get("classes") or []),
                "imports_count": len(parsed.get("imports") or []),
                "parse_status": parsed.get("status", "unknown"),
            }
        )
    items.sort(key=lambda item: item["file_path"])
    return FileTreeResponse(repo_id=repo_id, total_files=len(items), files=items)


@router.get("/repositories/{repo_id}/file", response_model=FileDetailResponse)
def get_repository_file_detail(
    repo_id: str,
    path: str = Query(..., min_length=1, max_length=400),
    owner_id: str = Depends(get_current_user_id),
    store: RepositoryStore = Depends(get_store),
) -> FileDetailResponse:
    """Return read-only Python source code (as text) + parsed AST + Module 3 edges."""
    if ".." in path or path.startswith("/") or path.startswith("\\") or "\x00" in path:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid repository-relative file path.",
        )
    norm_path = normalize_relative_path(path)
    store.require_ready_repo(repo_id, owner_id)

    scanned = store.load_scanned_files(repo_id, owner_id)
    file_entry = next(
        (sf for sf in scanned if str(sf.get("relative_path", "")).replace("\\", "/") == norm_path),
        None,
    )
    if file_entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"File '{norm_path}' not found in repository '{repo_id}'.",
        )

    analysis = store.load_analysis_payload(repo_id, owner_id)
    ast_files = (analysis.get("ast_analysis") or {}).get("files", [])
    parsed = next(
        (f for f in ast_files if str(f.get("file_path", "")).replace("\\", "/") == norm_path),
        {},
    )

    _rec, _pr, graph, _qr, _se = store.load_artifacts(repo_id, owner_id)
    incoming: list[dict] = []
    outgoing: list[dict] = []
    file_node_ids = {
        str(attrs.get("id", nid))
        for nid, attrs in graph.nx_graph.nodes(data=True)
        if str(attrs.get("file_path") or "") == norm_path
    }
    for nid in sorted(file_node_ids):
        for edge in graph.get_incoming_dependents(nid, include_containment=False):
            src_attrs = graph.get_node(edge["source"]) or {}
            incoming.append(
                {
                    **edge,
                    "source_label": src_attrs.get("qualified_name") or edge["source"],
                    "source_file": src_attrs.get("file_path"),
                }
            )
        for edge in graph.get_outgoing_dependencies(nid, include_containment=False):
            tgt_attrs = graph.get_node(edge["target"]) or {}
            outgoing.append(
                {
                    **edge,
                    "target_label": tgt_attrs.get("qualified_name") or edge["target"],
                    "target_file": tgt_attrs.get("file_path"),
                }
            )

    return FileDetailResponse(
        repo_id=repo_id,
        file_path=norm_path,
        module_name=str(parsed.get("module_name", "")),
        line_count=int(file_entry.get("line_count", 0)),
        size_bytes=int(file_entry.get("size_bytes", 0)),
        sha256=str(file_entry.get("sha256", "")),
        source_code=str(file_entry.get("content", "")),
        functions=list(parsed.get("functions") or []),
        classes=list(parsed.get("classes") or []),
        imports=list(parsed.get("imports") or []),
        variables=list(parsed.get("variables") or []),
        function_calls=list(parsed.get("function_calls") or []),
        incoming_dependencies=incoming[:100],
        outgoing_dependencies=outgoing[:100],
    )


@router.get("/repositories/{repo_id}/symbols", response_model=SymbolListResponse)
def list_repository_symbols(
    repo_id: str,
    search: str = Query(default="", max_length=200),
    symbol_type: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(get_current_user_id),
    store: RepositoryStore = Depends(get_store),
) -> SymbolListResponse:
    """Search and paginate parsed AST and graph symbols for a repository."""
    _rec, _pr, graph, _qr, _se = store.load_artifacts(repo_id, owner_id)
    q_low = search.strip().lower()
    rows: list[dict] = []

    for nid, attrs in graph.nx_graph.nodes(data=True):
        if not attrs.get("is_internal", True):
            continue
        ntype = str(attrs.get("type", ""))
        if ntype in ("repository", "file"):
            continue
        if symbol_type and ntype != symbol_type:
            continue
        qname = str(attrs.get("qualified_name") or attrs.get("name") or nid)
        fp = str(attrs.get("file_path") or "")
        if q_low and q_low not in qname.lower() and q_low not in fp.lower():
            continue
        rows.append(
            {
                "node_id": nid,
                "name": str(attrs.get("name", "")),
                "qualified_name": qname,
                "type": ntype,
                "file_path": fp,
                "start_line": attrs.get("start_line"),
                "end_line": attrs.get("end_line"),
                "parent_scope": attrs.get("parent_scope"),
            }
        )

    rows.sort(key=lambda r: (r["file_path"], r["start_line"] or 0, r["qualified_name"]))
    total = len(rows)
    return SymbolListResponse(
        repo_id=repo_id,
        total=total,
        limit=limit,
        offset=offset,
        symbols=rows[offset : offset + limit],
    )
