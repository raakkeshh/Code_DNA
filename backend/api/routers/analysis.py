"""Dependency Graph (M3), Change Impact Analysis (M4), and Code Quality (M5) endpoints."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from api.deps import get_current_user_id, get_rate_limiter, get_store, require_auth
from api.schemas import GraphViewResponse, ImpactRequest
from api.security import SlidingWindowRateLimiter
from api.storage import RepositoryStore
from core.impact_analyzer import (
    AmbiguousTargetError,
    ImpactAnalysisError,
    ImpactAnalyzer,
    ImpactConfig,
    TargetNotFoundError,
)

router = APIRouter(tags=["analysis"], dependencies=[Depends(require_auth)])


@router.get("/repositories/{repo_id}/graph", response_model=GraphViewResponse)
def get_dependency_graph_view(
    repo_id: str,
    view: Literal["file", "symbol"] = Query(default="file"),
    relationships: str = Query(default="IMPORTS,CALLS,INHERITS"),
    include_containment: bool = Query(default=False),
    include_external: bool = Query(default=False),
    search: str = Query(default="", max_length=200),
    focus_node_id: str | None = Query(default=None, max_length=260),
    max_nodes: int = Query(default=160, ge=10, le=500),
    owner_id: str = Depends(get_current_user_id),
    store: RepositoryStore = Depends(get_store),
) -> GraphViewResponse:
    """Return a bounded, Cytoscape-ready dependency graph or focused subgraph."""
    _rec, _pr, graph, quality_report, _se = store.load_artifacts(repo_id, owner_id)
    stats = graph.get_statistics()

    allowed_rels = {
        r.strip().upper()
        for r in relationships.split(",")
        if r.strip()
    }
    if include_containment:
        allowed_rels.add("CONTAINS")
    else:
        allowed_rels.discard("CONTAINS")

    cycle_node_ids: set[str] = set()
    if quality_report is not None:
        for cyc in quality_report.circular_dependencies:
            for cid in cyc.component_ids:
                cycle_node_ids.add(cid)

    if view == "file":
        file_nodes = [
            dict(attrs)
            for _nid, attrs in graph.nx_graph.nodes(data=True)
            if attrs.get("type") == "file" and attrs.get("is_internal", True)
        ]
        file_nodes.sort(key=lambda n: str(n.get("file_path") or n.get("id")))
        file_id_by_path = {
            str(n.get("file_path")): n["id"]
            for n in file_nodes
            if n.get("file_path")
        }

        q_low = search.strip().lower()
        proj_result = graph.project_file_dependencies()
        raw_proj_edges = proj_result.get("edges", []) if isinstance(proj_result, dict) else []
        kind_to_rel = {
            "direct_import": "IMPORTS",
            "inferred_call": "CALLS",
            "inferred_inheritance": "INHERITS",
        }
        normalized_proj_edges: list[dict] = []
        for raw_e in raw_proj_edges:
            src_id = file_id_by_path.get(str(raw_e.get("source_file", "")))
            tgt_id = file_id_by_path.get(str(raw_e.get("target_file", "")))
            if not src_id or not tgt_id:
                continue
            mapped_rels = [
                kind_to_rel.get(str(k), str(k).upper())
                for k in raw_e.get("dependency_kinds", [])
            ]
            normalized_proj_edges.append(
                {
                    "source": src_id,
                    "target": tgt_id,
                    "relationships": mapped_rels or ["IMPORTS"],
                    "edge_count": int(raw_e.get("total_relationships", 1)),
                    "evidence": list(raw_e.get("evidence", [])),
                }
            )

        if focus_node_id and focus_node_id in graph.nx_graph:
            keep_ids = {focus_node_id}
            for e in normalized_proj_edges:
                if e["source"] == focus_node_id or e["target"] == focus_node_id:
                    keep_ids.add(e["source"])
                    keep_ids.add(e["target"])
            selected_nodes = [n for n in file_nodes if n["id"] in keep_ids][:max_nodes]
        elif q_low:
            matched_ids = {
                n["id"]
                for n in file_nodes
                if q_low in str(n.get("file_path", "")).lower()
                or q_low in str(n.get("name", "")).lower()
            }
            keep_ids = set(matched_ids)
            for e in normalized_proj_edges:
                if e["source"] in matched_ids or e["target"] in matched_ids:
                    keep_ids.add(e["source"])
                    keep_ids.add(e["target"])
            selected_nodes = [n for n in file_nodes if n["id"] in keep_ids][:max_nodes]
        else:
            selected_nodes = file_nodes[:max_nodes]

        kept_id_set = {n["id"] for n in selected_nodes}
        out_edges: list[dict] = []
        for idx, edge in enumerate(normalized_proj_edges):
            if edge["source"] not in kept_id_set or edge["target"] not in kept_id_set:
                continue
            rel_list = [r for r in edge.get("relationships", []) if r in allowed_rels]
            if not rel_list and allowed_rels:
                continue
            primary_rel = rel_list[0] if rel_list else "IMPORTS"
            out_edges.append(
                {
                    "id": f"fedge:{idx}",
                    "source": edge["source"],
                    "target": edge["target"],
                    "relationship": primary_rel,
                    "relationships": rel_list,
                    "edge_count": edge.get("edge_count", 1),
                    "resolution_status": "resolved",
                    "in_cycle": (
                        edge["source"] in cycle_node_ids and edge["target"] in cycle_node_ids
                    ),
                }
            )

        out_nodes = [
            {
                **n,
                "in_cycle": n["id"] in cycle_node_ids,
                "degree": graph.nx_graph.degree(n["id"]),
            }
            for n in selected_nodes
        ]
        return GraphViewResponse(
            repo_id=repo_id,
            view_mode="file",
            total_graph_nodes=stats.total_nodes,
            total_graph_edges=stats.total_edges,
            returned_nodes=len(out_nodes),
            returned_edges=len(out_edges),
            truncated=len(file_nodes) > len(out_nodes),
            nodes=out_nodes,
            edges=out_edges,
            cycle_node_ids=sorted(cycle_node_ids & kept_id_set),
            summary=stats.to_dict(),
        )

    # Symbol-level bounded subgraph view
    eligible_nodes: list[dict] = []
    for nid, attrs in graph.nx_graph.nodes(data=True):
        if attrs.get("type") == "repository":
            continue
        if not include_external and not attrs.get("is_internal", True):
            continue
        eligible_nodes.append(dict(attrs))

    q_low = search.strip().lower()
    if focus_node_id and focus_node_id in graph.nx_graph:
        seed_ids = {focus_node_id}
    elif q_low:
        seed_ids = {
            n["id"]
            for n in eligible_nodes
            if q_low in str(n.get("qualified_name", "")).lower()
            or q_low in str(n.get("file_path") or "").lower()
            or q_low in str(n.get("name", "")).lower()
        }
    else:
        # Prioritize most connected non-file symbols first so large repos stay meaningful
        ranked = sorted(
            eligible_nodes,
            key=lambda n: (
                0 if n.get("type") != "file" else 1,
                -graph.nx_graph.degree(n["id"]),
                str(n.get("qualified_name") or n["id"]),
            ),
        )
        seed_ids = {n["id"] for n in ranked[: max(10, min(35, max_nodes // 3))]}

    eligible_id_set = {n["id"] for n in eligible_nodes}
    keep_ids: set[str] = {sid for sid in seed_ids if sid in eligible_id_set}

    # Expand 1-hop dependencies/dependents cleanly up to max_nodes
    for sid in list(keep_ids):
        if len(keep_ids) >= max_nodes:
            break
        for u, v, _k, attrs in graph.nx_graph.edges(sid, keys=True, data=True):
            if attrs.get("relationship") in allowed_rels and v in eligible_id_set:
                keep_ids.add(v)
                if len(keep_ids) >= max_nodes:
                    break
        if len(keep_ids) >= max_nodes:
            break
        for u, v, _k, attrs in graph.nx_graph.in_edges(sid, keys=True, data=True):
            if attrs.get("relationship") in allowed_rels and u in eligible_id_set:
                keep_ids.add(u)
                if len(keep_ids) >= max_nodes:
                    break

    out_nodes = []
    for nid in sorted(keep_ids):
        attrs = dict(graph.nx_graph.nodes[nid])
        attrs["in_cycle"] = nid in cycle_node_ids
        attrs["degree"] = graph.nx_graph.degree(nid)
        out_nodes.append(attrs)

    out_edges = []
    seen_edge_keys: set[tuple[str, str, str]] = set()
    for idx, (u, v, _k, attrs) in enumerate(graph.nx_graph.edges(keys=True, data=True)):
        if u not in keep_ids or v not in keep_ids:
            continue
        rel = str(attrs.get("relationship", ""))
        if rel not in allowed_rels:
            continue
        ekey = (u, v, rel)
        if ekey in seen_edge_keys:
            continue
        seen_edge_keys.add(ekey)
        out_edges.append(
            {
                "id": f"sedge:{idx}",
                "source": u,
                "target": v,
                "relationship": rel,
                "resolution_status": attrs.get("resolution_status", "resolved"),
                "confidence_category": attrs.get("confidence_category", "resolved"),
                "occurrence_count": attrs.get("occurrence_count", 1),
                "line_numbers": attrs.get("line_numbers", []),
                "in_cycle": u in cycle_node_ids and v in cycle_node_ids,
            }
        )

    return GraphViewResponse(
        repo_id=repo_id,
        view_mode="symbol",
        total_graph_nodes=stats.total_nodes,
        total_graph_edges=stats.total_edges,
        returned_nodes=len(out_nodes),
        returned_edges=len(out_edges),
        truncated=len(eligible_nodes) > len(out_nodes),
        nodes=out_nodes,
        edges=out_edges,
        cycle_node_ids=sorted(cycle_node_ids & keep_ids),
        summary=stats.to_dict(),
    )


@router.post("/repositories/{repo_id}/impact")
def run_change_impact_analysis(
    repo_id: str,
    payload: ImpactRequest,
    request: Request,
    owner_id: str = Depends(get_current_user_id),
    store: RepositoryStore = Depends(get_store),
    rate_limiter: SlidingWindowRateLimiter = Depends(get_rate_limiter),
) -> dict:
    """Execute deterministic Module 4 reverse-BFS change impact analysis and subgraph extraction."""
    rate_limiter.check(request, bucket_prefix="impact")
    _rec, _pr, graph, _qr, _se = store.load_artifacts(repo_id, owner_id)

    cfg = ImpactConfig(
        max_depth=payload.max_depth,
        include_heuristic=payload.include_heuristic,
        expand_container_targets=payload.expand_container_targets,
    )
    analyzer = ImpactAnalyzer(config=cfg)
    try:
        impact_result = analyzer.analyze(graph, payload.targets)
    except AmbiguousTargetError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except TargetNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ImpactAnalysisError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    # Build Cytoscape subgraph for changed targets + impacted nodes
    target_ids = {t.node_id for t in impact_result.changed_targets}
    depth_by_id: dict[str, int] = {tid: 0 for tid in target_ids}
    for comp in impact_result.impacted_components:
        depth_by_id[comp.node_id] = min(depth_by_id.get(comp.node_id, comp.depth), comp.depth)

    subgraph_ids = set(depth_by_id.keys())
    sub_nodes: list[dict] = []
    for nid in sorted(subgraph_ids):
        if nid not in graph.nx_graph:
            continue
        attrs = dict(graph.nx_graph.nodes[nid])
        depth = depth_by_id[nid]
        attrs["impact_depth"] = depth
        attrs["impact_role"] = "target" if depth == 0 else ("direct" if depth == 1 else "indirect")
        sub_nodes.append(attrs)

    sub_edges: list[dict] = []
    for idx, (u, v, _k, attrs) in enumerate(graph.nx_graph.edges(keys=True, data=True)):
        rel = str(attrs.get("relationship", ""))
        if rel == "CONTAINS":
            continue
        if u in subgraph_ids and v in subgraph_ids:
            sub_edges.append(
                {
                    "id": f"imp:{idx}",
                    "source": u,
                    "target": v,
                    "relationship": rel,
                    "resolution_status": attrs.get("resolution_status", "resolved"),
                }
            )

    result_dict = impact_result.to_dict()
    affected_file_paths = sorted(
        {
            str(comp["file_path"])
            for comp in result_dict.get("impacted_components", [])
            if comp.get("file_path")
        }
    )
    summary = dict(result_dict.get("summary") or {})
    summary["affected_file_paths"] = affected_file_paths
    result_dict["summary"] = summary

    risk_assessment = dict(result_dict.get("risk_assessment") or {})
    risk_assessment.setdefault(
        "disclaimer",
        "Structural risk indicators and blast-share percentages reflect static dependency paths, not runtime failure probabilities.",
    )
    result_dict["risk_assessment"] = risk_assessment

    result_dict["subgraph"] = {
        "nodes": sub_nodes,
        "edges": sub_edges,
    }
    return result_dict


@router.get("/repositories/{repo_id}/quality")
def get_code_quality_report(
    repo_id: str,
    severity: str | None = Query(default=None),
    category: str | None = Query(default=None),
    search: str = Query(default="", max_length=200),
    sort_by: Literal["severity", "complexity", "file_path"] = Query(default="severity"),
    sort_dir: Literal["asc", "desc"] = Query(default="desc"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    owner_id: str = Depends(get_current_user_id),
    store: RepositoryStore = Depends(get_store),
) -> dict:
    """Return Module 5 architecture, complexity, coupling, cycle, and smell findings."""
    store.require_ready_repo(repo_id, owner_id)
    quality_payload = store.load_quality_payload(repo_id, owner_id)

    q_low = search.strip().lower()
    sev_rank = {"critical": 4, "high": 3, "medium": 2, "low": 1}

    findings = list(quality_payload.get("findings") or [])
    if severity:
        findings = [f for f in findings if f.get("severity") == severity]
    if category:
        findings = [f for f in findings if f.get("category") == category]
    if q_low:
        findings = [
            f
            for f in findings
            if q_low in str(f.get("qualified_name", "")).lower()
            or q_low in str(f.get("file_path") or "").lower()
            or q_low in str(f.get("message", "")).lower()
            or q_low in str(f.get("rule_id", "")).lower()
        ]

    findings.sort(
        key=lambda f: (
            sev_rank.get(str(f.get("severity", "low")), 0)
            if sort_by == "severity"
            else str(f.get("file_path") or "")
        ),
        reverse=(sort_dir == "desc"),
    )

    complexity = list(quality_payload.get("complexity_metrics") or [])
    if q_low:
        complexity = [
            c
            for c in complexity
            if q_low in str(c.get("qualified_name", "")).lower()
            or q_low in str(c.get("file_path", "")).lower()
        ]
    complexity.sort(
        key=lambda c: (
            int(c.get("cyclomatic_complexity", 1))
            if sort_by in ("complexity", "severity")
            else str(c.get("file_path", ""))
        ),
        reverse=(sort_dir == "desc"),
    )

    return {
        "schema_version": quality_payload.get("schema_version", "1.0.0"),
        "status": quality_payload.get("status", "success"),
        "coverage": quality_payload.get("coverage", {}),
        "summary": quality_payload.get("summary", {}),
        "quality_score_breakdown": quality_payload.get("quality_score_breakdown", {}),
        "circular_dependencies": quality_payload.get("circular_dependencies", []),
        "coupling_metrics": quality_payload.get("coupling_metrics", []),
        "architecture_hotspots": quality_payload.get("architecture_hotspots", []),
        "class_metrics": quality_payload.get("class_metrics", []),
        "complexity_metrics": complexity[offset : offset + limit],
        "complexity_total": len(complexity),
        "findings": findings[offset : offset + limit],
        "findings_total": len(findings),
        "warnings": quality_payload.get("warnings", []),
        "limitations": quality_payload.get("limitations", []),
    }
