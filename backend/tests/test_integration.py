"""End-to-end integration tests for Module 1 + Module 2 + CLI."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from core.embedding_engine import EmbeddingEngine
from core.parser import CodeParser
from core.pipeline import (
    analyze_change_impact_from_graph,
    analyze_local_change_impact,
    analyze_local_quality,
    analyze_local_repository,
    analyze_quality_from_graph,
    analyze_remote_change_impact,
    analyze_remote_quality,
    analyze_remote_repository,
    build_dependency_graph_from_json,
    build_remote_dependency_graph,
    index_remote_repository,
)
from core.scanner import RepositoryScanner
from main import main


def test_scanned_files_integrate_directly_with_code_parser(tmp_path: Path) -> None:
    repo = tmp_path / "mini_project"
    (repo / "services").mkdir(parents=True)
    (repo / "services" / "auth.py").write_text(
        "def validate_user(name: str) -> bool:\n    return bool(name)\n",
        encoding="utf-8",
    )
    (repo / "app.py").write_text(
        "from services.auth import validate_user\n\nresult = validate_user('alice')\n",
        encoding="utf-8",
    )

    scan_result = RepositoryScanner().scan_directory(repo)
    assert scan_result.status == "complete"

    batch = CodeParser().parse_files(scan_result.files)
    assert batch.total_files == 2
    assert batch.succeeded_files == 2
    assert batch.failed_files == 0

    paths = {f.file_path for f in batch.files}
    assert paths == {"app.py", "services/auth.py"}


def test_local_repository_analysis_with_valid_and_invalid_files(tmp_path: Path) -> None:
    repo = tmp_path / "sample_project"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)

    (repo / "good.py").write_text(
        "class Worker:\n    def run(self) -> int:\n        return 42\n",
        encoding="utf-8",
    )
    (repo / "broken.py").write_text("def bad(:\n    pass\n", encoding="utf-8")

    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=CodeDNA",
            "-c",
            "user.email=codedna@example.com",
            "commit",
            "-m",
            "Add test files",
        ],
        check=True,
        capture_output=True,
    )

    analysis = analyze_local_repository(repo)
    assert analysis.status == "partial"
    assert analysis.repository.name == "sample_project"
    assert analysis.repository.commit_sha is not None
    assert analysis.scan_result.collected_files == 2
    assert analysis.ast_analysis.total_files == 2
    assert analysis.ast_analysis.succeeded_files == 1
    assert analysis.ast_analysis.failed_files == 1

    # Ensure JSON serialization omits raw source code and temporary filesystem paths.
    payload = json.loads(analysis.to_json())
    assert set(payload.keys()) == {"status", "repository", "scan_summary", "ast_analysis"}
    assert payload["status"] == "partial"
    assert "content" not in json.dumps(payload["scan_summary"])
    assert str(tmp_path) not in json.dumps(payload)


def test_remote_analysis_workflow_and_temp_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("core.repository.verify_git_available", lambda: "git")
    cloned_temp_roots: list[Path] = []

    def fake_clone(cmd, **_kwargs):
        target = Path(cmd[-1])
        target.mkdir(parents=True, exist_ok=True)
        (target / "service.py").write_text(
            "import os\n\ndef ping() -> str:\n    return 'pong'\n",
            encoding="utf-8",
        )
        cloned_temp_roots.append(target.parent)
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_clone)
    monkeypatch.setattr("core.repository.extract_git_metadata", lambda _p: ("deadbeef" * 5, "main"))

    analysis = analyze_remote_repository("https://github.com/octocat/demo-repo")
    assert analysis.status == "success"
    assert analysis.repository.owner == "octocat"
    assert analysis.repository.name == "demo-repo"
    assert analysis.repository.url == "https://github.com/octocat/demo-repo"
    assert analysis.repository.commit_sha == "deadbeef" * 5
    assert analysis.repository.branch == "main"
    assert analysis.ast_analysis.succeeded_files == 1

    # Temp directory must be removed after analysis finishes.
    assert len(cloned_temp_roots) == 1
    assert not cloned_temp_roots[0].exists()


def test_cli_preserves_existing_and_supports_new_commands(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Existing default behavior (no args)
    assert main([]) == 0
    captured = capsys.readouterr()
    assert "core" in captured.out

    # Existing Module 2 demo
    assert main(["demo"]) == 0
    demo_out = json.loads(capsys.readouterr().out)
    assert demo_out["status"] == "success"

    # Existing Module 2 parse
    assert main(["parse", "tests/fixtures/sample_code.py"]) == 0
    parse_out = json.loads(capsys.readouterr().out)
    assert parse_out["file_path"] == "tests/fixtures/sample_code.py"

    # New analyze-local with --output
    local_repo = tmp_path / "cli_repo"
    local_repo.mkdir()
    (local_repo / "mod.py").write_text("def hello():\n    return 1\n", encoding="utf-8")
    out_file = tmp_path / "out" / "analysis.json"

    assert main(["analyze-local", str(local_repo), "--output", str(out_file)]) == 0
    assert out_file.exists()
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["status"] == "success"
    assert saved["ast_analysis"]["succeeded_files"] == 1

    # Invalid GitHub URL returns non-zero exit code gracefully
    assert main(["analyze", "http://github.com/user/repo"]) == 1
    err_out = capsys.readouterr().err
    assert "Error:" in err_out


def test_end_to_end_module3_integration_and_cli_graph_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 1. graph-local CLI command
    local_repo = tmp_path / "m3_repo"
    local_repo.mkdir()
    (local_repo / "helpers.py").write_text("def work() -> int:\n    return 1\n", encoding="utf-8")
    (local_repo / "main_app.py").write_text(
        "from helpers import work\n\nval = work()\n",
        encoding="utf-8",
    )
    graph_out = tmp_path / "local_graph.json"
    assert main(["graph-local", str(local_repo), "--output", str(graph_out)]) == 0
    assert graph_out.exists()
    graph_data = json.loads(graph_out.read_text(encoding="utf-8"))
    assert graph_data["graph_type"] == "directed_multigraph"
    assert graph_data["summary"]["resolved_dependencies"] == 2
    assert graph_data["file_dependencies"]["edges"][0]["source_file"] == "main_app.py"
    assert graph_data["file_dependencies"]["edges"][0]["target_file"] == "helpers.py"

    # 2. graph-from-json CLI command
    analysis_json = tmp_path / "analysis.json"
    assert main(["analyze-local", str(local_repo), "--output", str(analysis_json)]) == 0
    from_json_out = tmp_path / "from_json_graph.json"
    assert main(["graph-from-json", str(analysis_json), "--output", str(from_json_out)]) == 0
    assert json.loads(from_json_out.read_text(encoding="utf-8"))["summary"]["total_nodes"] == graph_data["summary"]["total_nodes"]

    # Invalid JSON fails cleanly with non-zero exit code
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    assert main(["graph-from-json", str(bad_json)]) == 1
    assert "Error:" in capsys.readouterr().err

    # 3. Remote graph pipeline (mocked clone + verified temp cleanup)
    monkeypatch.setattr("core.repository.verify_git_available", lambda: "git")
    cloned_roots: list[Path] = []

    def fake_clone(cmd, **_kwargs):
        target = Path(cmd[-1])
        target.mkdir(parents=True, exist_ok=True)
        (target / "mod.py").write_text("def run():\n    pass\n", encoding="utf-8")
        cloned_roots.append(target.parent)
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_clone)
    monkeypatch.setattr("core.repository.extract_git_metadata", lambda _p: ("abc123", "main"))

    remote_graph = build_remote_dependency_graph("https://github.com/octocat/m3-demo")
    assert remote_graph.get_statistics().analyzed_files == 1
    assert len(cloned_roots) == 1
    assert not cloned_roots[0].exists()

    # Direct function compatibility check
    rebuilt = build_dependency_graph_from_json(analysis_json)
    assert rebuilt.get_statistics().total_nodes == graph_data["summary"]["total_nodes"]


def test_end_to_end_module4_integration_and_cli_impact_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "impact_cli_repo"
    repo.mkdir()
    (repo / "auth.py").write_text("def validate():\n    return True\n", encoding="utf-8")
    (repo / "service.py").write_text(
        "from auth import validate\n\ndef login():\n    return validate()\n",
        encoding="utf-8",
    )
    (repo / "app.py").write_text(
        "from service import login\n\ndef main():\n    return login()\n",
        encoding="utf-8",
    )

    # 1. impact-local CLI with --output and --max-depth
    impact_out = tmp_path / "impact.json"
    assert (
        main(
            [
                "impact-local",
                str(repo),
                "--target",
                "auth.validate",
                "--max-depth",
                "5",
                "--output",
                str(impact_out),
            ]
        )
        == 0
    )
    assert impact_out.exists()
    data = json.loads(impact_out.read_text(encoding="utf-8"))
    assert data["status"] == "success"
    impacted_names = {c["qualified_name"]: c["depth"] for c in data["impacted_components"]}
    assert impacted_names["service.login"] == 1
    assert impacted_names["app.main"] == 2

    # 2. impact-from-graph CLI with multiple --target flags
    graph_file = tmp_path / "graph.json"
    assert main(["graph-local", str(repo), "--output", str(graph_file)]) == 0
    capsys.readouterr()
    assert (
        main(
            [
                "impact-from-graph",
                str(graph_file),
                "--target",
                "auth.py",
                "--target",
                "service.login",
            ]
        )
        == 0
    )
    cli_json = json.loads(capsys.readouterr().out)
    assert len(cli_json["changed_targets"]) == 2
    assert cli_json["summary"]["total_impacted_components"] >= 1

    # 3. Missing target returns non-zero exit code with helpful message
    assert main(["impact-from-graph", str(graph_file), "--target", "does.not.exist"]) == 1
    assert "Error:" in capsys.readouterr().err

    # 4. Remote impact pipeline (mocked clone + verified temp cleanup)
    monkeypatch.setattr("core.repository.verify_git_available", lambda: "git")
    cloned_roots: list[Path] = []

    def fake_clone(cmd, **_kwargs):
        target = Path(cmd[-1])
        target.mkdir(parents=True, exist_ok=True)
        (target / "core_mod.py").write_text("def core_fn():\n    return 1\n", encoding="utf-8")
        (target / "caller_mod.py").write_text(
            "from core_mod import core_fn\n\ndef entry():\n    return core_fn()\n",
            encoding="utf-8",
        )
        cloned_roots.append(target.parent)
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_clone)
    monkeypatch.setattr("core.repository.extract_git_metadata", lambda _p: ("abc123", "main"))

    remote_report = analyze_remote_change_impact(
        "https://github.com/octocat/m4-demo",
        "core_mod.core_fn",
    )
    assert remote_report.summary.direct_impacts >= 1
    assert len(cloned_roots) == 1
    assert not cloned_roots[0].exists()

    # Direct pipeline function from graph JSON
    from_graph = analyze_change_impact_from_graph(graph_file, "auth.validate")
    assert from_graph.summary.total_impacted_components >= 2


def test_end_to_end_module5_integration_and_cli_quality_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "m5_cli_repo"
    repo.mkdir()
    (repo / "mod_a.py").write_text(
        "import os\nfrom mod_b import fn_b\n\ndef fn_a(x):\n    if x and x > 1:\n        return fn_b(x)\n    return 0\n",
        encoding="utf-8",
    )
    (repo / "mod_b.py").write_text(
        "from mod_a import fn_a\n\ndef fn_b(y):\n    return y + 1\n",
        encoding="utf-8",
    )

    # 1. quality-local CLI with --max-complexity, --severity, --output
    q_out = tmp_path / "quality.json"
    assert (
        main(
            [
                "quality-local",
                str(repo),
                "--max-complexity",
                "1",
                "--severity",
                "high",
                "--output",
                str(q_out),
            ]
        )
        == 0
    )
    assert q_out.exists()
    q_data = json.loads(q_out.read_text(encoding="utf-8"))
    assert q_data["status"] == "success"
    assert q_data["coverage"]["source_quality_analysis"] == "complete"
    assert all(f["severity"] == "high" for f in q_data["findings"])

    # 2. quality-from-graph CLI
    g_out = tmp_path / "graph.json"
    assert main(["graph-local", str(repo), "--output", str(g_out)]) == 0
    capsys.readouterr()
    assert main(["quality-from-graph", str(g_out)]) == 0
    graph_q = json.loads(capsys.readouterr().out)
    assert graph_q["status"] == "partial"
    assert graph_q["coverage"]["source_quality_analysis"] == "unavailable"
    assert graph_q["summary"]["quality_score"] is None

    # 3. Remote quality pipeline (mocked clone + verified temp cleanup)
    monkeypatch.setattr("core.repository.verify_git_available", lambda: "git")
    cloned_roots: list[Path] = []

    def fake_clone(cmd, **_kwargs):
        target = Path(cmd[-1])
        target.mkdir(parents=True, exist_ok=True)
        (target / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
        cloned_roots.append(target.parent)
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_clone)
    monkeypatch.setattr("core.repository.extract_git_metadata", lambda _p: ("abc123", "main"))

    remote_q = analyze_remote_quality("https://github.com/octocat/m5-demo")
    assert remote_q.status == "success"
    assert remote_q.summary.analyzed_files == 1
    assert len(cloned_roots) == 1
    assert not cloned_roots[0].exists()


def test_end_to_end_module6_integration_and_cli_search_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import numpy as np

    class _FakeCLISentenceTransformer:
        def __init__(self) -> None:
            self.max_seq_length = 256
            self._keywords = [
                ("github", "url", "validate", "https"),
                ("circular", "cycle", "scc", "dependency"),
                ("clone", "repository", "git", "shallow"),
            ]

        def get_sentence_embedding_dimension(self) -> int:
            return len(self._keywords) + 1

        def encode(self, texts, **_kwargs):
            rows = []
            for txt in texts:
                low = txt.lower()
                vec = [float(sum(low.count(k) for k in kws)) for kws in self._keywords]
                vec.append(0.1)
                rows.append(vec)
            return np.asarray(rows, dtype=np.float32)

    fake_model = _FakeCLISentenceTransformer()

    def _fake_load(self):
        self._model = fake_model
        self._dimension = fake_model.get_sentence_embedding_dimension()
        return fake_model

    monkeypatch.setattr(EmbeddingEngine, "load_model", _fake_load)

    repo = tmp_path / "m6_cli_repo"
    repo.mkdir()
    (repo / "url_utils.py").write_text(
        'def validate_github_url(url: str) -> bool:\n    """Validate HTTPS GitHub URL format."""\n    return url.startswith("https://github.com/")\n',
        encoding="utf-8",
    )
    (repo / "cycle_check.py").write_text(
        'def detect_cycles(edges):\n    """Detect circular dependency SCC loops."""\n    return []\n',
        encoding="utf-8",
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_urls.py").write_text(
        "def test_validate_github_url():\n    assert True\n",
        encoding="utf-8",
    )

    idx_root = tmp_path / "indexes"

    # 1. index-local CLI
    assert (
        main(
            [
                "index-local",
                str(repo),
                "--name",
                "m6_demo",
                "--index-root",
                str(idx_root),
            ]
        )
        == 0
    )
    build_json = json.loads(capsys.readouterr().out)
    assert build_json["status"] == "success"
    assert build_json["total_chunks"] >= 3

    # 2. indexes list
    assert main(["indexes", "list", "--index-root", str(idx_root)]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 1
    assert listed[0]["repository_name"] == "m6_cli_repo"

    # 3. search CLI (hybrid + exclude-tests + output JSON)
    search_out = tmp_path / "search_out.json"
    assert (
        main(
            [
                "search",
                "m6_demo",
                "--query",
                "validate GitHub URL format",
                "--mode",
                "hybrid",
                "--exclude-tests",
                "--index-root",
                str(idx_root),
                "--output",
                str(search_out),
            ]
        )
        == 0
    )
    s_data = json.loads(search_out.read_text(encoding="utf-8"))
    assert s_data["status"] == "success"
    assert s_data["results"][0]["qualified_name"] == "url_utils.validate_github_url"
    assert all(not r["file_path"].startswith("tests/") for r in s_data["results"])

    # 4. evaluate-search CLI
    dataset_path = tmp_path / "eval_ds.json"
    dataset_path.write_text(
        json.dumps(
            [
                {
                    "query": "validate GitHub URL format",
                    "relevant_symbols": ["url_utils.validate_github_url"],
                },
                {
                    "query": "detect circular dependency SCC loops",
                    "relevant_symbols": ["cycle_check.detect_cycles"],
                },
            ]
        ),
        encoding="utf-8",
    )
    capsys.readouterr()
    assert (
        main(
            [
                "evaluate-search",
                "m6_demo",
                "--dataset",
                str(dataset_path),
                "--index-root",
                str(idx_root),
            ]
        )
        == 0
    )
    ev_data = json.loads(capsys.readouterr().out)
    assert ev_data["mode_metrics"]["hybrid"]["recall_at_5"] == 1.0

    # 5. Remote indexing cleans up temporary clone before returning
    monkeypatch.setattr("core.repository.verify_git_available", lambda: "git")
    cloned_roots: list[Path] = []

    def fake_clone(cmd, **_kwargs):
        target = Path(cmd[-1])
        target.mkdir(parents=True, exist_ok=True)
        (target / "remote_mod.py").write_text(
            "def shallow_clone():\n    return 'git'\n", encoding="utf-8"
        )
        cloned_roots.append(target.parent)
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_clone)
    monkeypatch.setattr("core.repository.extract_git_metadata", lambda _p: ("abc123", "main"))

    rem_res = index_remote_repository(
        "https://github.com/octocat/m6-remote",
        index_name="m6_remote",
        index_root=idx_root,
    )
    assert rem_res.total_chunks >= 1
    assert len(cloned_roots) == 1
    assert not cloned_roots[0].exists()

    # 6. indexes delete & missing index error handling
    assert (
        main(["indexes", "delete", "m6_demo", "--index-root", str(idx_root)]) == 0
    )
    assert main(["indexes", "delete", "m6_demo", "--index-root", str(idx_root)]) == 1
    assert "Error:" in capsys.readouterr().err


