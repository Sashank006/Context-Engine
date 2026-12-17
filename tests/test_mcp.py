import asyncio
import os
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from context_pack import cache as cache_mod
from context_pack.cli import app, main
from context_pack.context_assembler import estimate_tokens
from context_pack.mcp_server import (
    MAX_GRAPH_RESULTS,
    get_context,
    get_diff_context,
    get_impact_graph,
    mcp,
    repo_map,
)


@pytest.fixture()
def sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "sample_repo"
    (repo / "src").mkdir(parents=True)
    (repo / "requirements.txt").write_text("fastapi==0.115.0\nuvicorn==0.32.0\n", encoding="utf-8")
    (repo / ".contextignore").write_text("ignored_dir\n", encoding="utf-8")

    (repo / "src" / "core.py").write_text(
        "def compute(x: int) -> int:\n    return x * 2\n",
        encoding="utf-8",
    )
    (repo / "src" / "service.py").write_text(
        "from src.core import compute\n\ndef handle(x: int) -> int:\n    return compute(x)\n",
        encoding="utf-8",
    )
    (repo / "main.py").write_text(
        "from src.service import handle\n\nif __name__ == \"__main__\":\n    print(handle(3))\n",
        encoding="utf-8",
    )
    return repo


# ─── Tool Registration & Read-Only Annotations ──────────────────────────────

def test_mcp_tools_registered_and_read_only():
    tools = asyncio.run(mcp.list_tools())
    by_name = {t.name: t for t in tools}

    expected = {"repo_map", "get_context", "get_diff_context", "get_impact_graph"}
    assert expected.issubset(by_name.keys())

    for name in expected:
        ann = by_name[name].annotations
        assert ann is not None, f"{name} missing ToolAnnotations"
        assert ann.read_only_hint is True
        assert ann.destructive_hint is False
        assert ann.idempotent_hint is True
        assert ann.open_world_hint is False


# ─── Deterministic Offline Outputs & Parameter Bounds ────────────────────────

def test_repo_map_deterministic_and_clamped(sample_repo: Path):
    r1 = repo_map(str(sample_repo), top=500)
    r2 = repo_map(str(sample_repo), top=500)
    assert r1 == r2
    assert r1["language"] == "Python"
    assert r1["framework"] == "FastAPI"
    assert r1["total_files"] == 3
    assert len(r1["top_files"]) == 3

    r_low = repo_map(str(sample_repo), top=0)
    assert len(r_low["top_files"]) == 1


def test_get_context_deterministic_offline(sample_repo: Path, monkeypatch):
    # Ensure no LLM keys exist in environment
    for key in ("GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(key, raising=False)

    c1 = get_context(str(sample_repo), budget=2000, no_snippets=False, top=10)
    c2 = get_context(str(sample_repo), budget=2000, no_snippets=False, top=10)
    assert c1 == c2
    assert "PROJECT SUMMARY" in c1
    assert "Language: Python" in c1

    # Budget lower bound clamping (budget=10 -> clamped to 500)
    c_small = get_context(str(sample_repo), budget=10, no_snippets=True)
    assert "PROJECT SUMMARY" in c_small


def test_get_diff_context_non_git_and_git_budget(sample_repo: Path):
    # Non-git repo returns deterministic message without error
    non_git = get_diff_context(str(sample_repo))
    assert "DIFF SUMMARY" in non_git
    assert "not a git repository" in non_git

    # Initialize git repo, commit, then make a large unstaged change
    subprocess.run(["git", "init"], cwd=sample_repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=sample_repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=sample_repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=sample_repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=sample_repo, check=True, capture_output=True)

    large_addition = "\n".join([f"def extra_fn_{i}():\n    return {i} * 12345" for i in range(250)])
    (sample_repo / "src" / "core.py").write_text(
        f"def compute(x: int) -> int:\n    return x * 2\n{large_addition}\n",
        encoding="utf-8",
    )

    d1 = get_diff_context(str(sample_repo), budget=500)
    d2 = get_diff_context(str(sample_repo), budget=500)
    assert d1 == d2
    assert "WHAT CHANGED" in d1
    assert "src/core.py" in d1
    assert estimate_tokens(d1) <= 500


def test_get_impact_graph_callers_deps_and_hubs(sample_repo: Path):
    hubs = get_impact_graph(str(sample_repo), target_file=None, depth=2)
    assert hubs["total_nodes"] == 3
    assert hubs["total_edges"] >= 2
    assert hubs["truncated"] is False

    impact = get_impact_graph(str(sample_repo), target_file="src/core.py", depth=2)
    assert impact["target_file"] == "src/core.py"
    caller_paths = [c["path"] for c in impact["callers"]]
    assert "src/service.py" in caller_paths
    assert "main.py" in caller_paths
    assert impact["blast_radius"] == len(impact["callers"])


# ─── Cycle Handling, Capping & Path Traversal Rejection ──────────────────────

def test_get_impact_graph_handles_cycles(tmp_path: Path):
    repo = tmp_path / "cycle_repo"
    repo.mkdir()
    (repo / "alpha.py").write_text("import beta\n", encoding="utf-8")
    (repo / "beta.py").write_text("import gamma\n", encoding="utf-8")
    (repo / "gamma.py").write_text("import alpha\n", encoding="utf-8")

    res = get_impact_graph(str(repo), target_file="alpha.py", depth=10)
    assert res["depth"] == 5  # clamped to max 5
    caller_paths = [c["path"] for c in res["callers"]]
    dep_paths = [d["path"] for d in res["dependencies"]]
    assert len(caller_paths) == len(set(caller_paths))
    assert len(dep_paths) == len(set(dep_paths))
    assert "alpha.py" not in caller_paths
    assert "alpha.py" not in dep_paths
    assert set(caller_paths) == {"beta.py", "gamma.py"}
    assert set(dep_paths) == {"beta.py", "gamma.py"}


def test_get_impact_graph_caps_at_50_with_truncated_flag(tmp_path: Path):
    repo = tmp_path / "fanin_repo"
    repo.mkdir()
    (repo / "shared_hub.py").write_text("VALUE = 1\n", encoding="utf-8")
    for i in range(60):
        (repo / f"consumer_{i:02d}.py").write_text("import shared_hub\n", encoding="utf-8")

    res = get_impact_graph(str(repo), target_file="shared_hub.py", depth=1)
    assert len(res["callers"]) == MAX_GRAPH_RESULTS
    assert res["callers_truncated"] is True
    assert res["truncated"] is True


def test_get_impact_graph_rejects_path_traversal(sample_repo: Path, tmp_path: Path):
    outside = tmp_path / "secret.py"
    outside.write_text("SECRET = '123'\n", encoding="utf-8")

    with pytest.raises(ValueError, match="escapes repository root"):
        get_impact_graph(str(sample_repo), target_file="../secret.py")

    with pytest.raises(ValueError, match="escapes repository root"):
        get_impact_graph(str(sample_repo), target_file=str(outside))


# ─── Cache Isolation Across Budgets & Options ────────────────────────────────

def test_cache_isolation_across_budgets_and_options(sample_repo: Path, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(cache_mod, "CACHE_DIR", str(tmp_path / "cache"))

    cache_mod.save_cache(str(sample_repo), "ctx-1000", budget=1000, no_snippets=False, top=None)
    cache_mod.save_cache(str(sample_repo), "ctx-4000", budget=4000, no_snippets=False, top=None)
    cache_mod.save_cache(str(sample_repo), "ctx-1000-nosnip", budget=1000, no_snippets=True, top=None)
    cache_mod.save_cache(str(sample_repo), "ctx-1000-top2", budget=1000, no_snippets=False, top=2)

    assert cache_mod.get_cached(str(sample_repo), budget=1000, no_snippets=False, top=None) == "ctx-1000"
    assert cache_mod.get_cached(str(sample_repo), budget=4000, no_snippets=False, top=None) == "ctx-4000"
    assert cache_mod.get_cached(str(sample_repo), budget=1000, no_snippets=True, top=None) == "ctx-1000-nosnip"
    assert cache_mod.get_cached(str(sample_repo), budget=1000, no_snippets=False, top=2) == "ctx-1000-top2"

    cache_mod.clear_cache(str(sample_repo))
    assert cache_mod.get_cached(str(sample_repo), budget=1000, no_snippets=False, top=None) is None
    assert cache_mod.get_cached(str(sample_repo), budget=4000, no_snippets=False, top=None) is None


def test_cli_cache_isolation_different_budgets(sample_repo: Path, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(cache_mod, "CACHE_DIR", str(tmp_path / "cli_cache"))
    runner = CliRunner()

    r1 = runner.invoke(app, ["--path", str(sample_repo), "--budget", "1200"])
    assert r1.exit_code == 0
    assert "/ 2000 ===" in r1.output or "Token estimate:" in r1.output

    r2 = runner.invoke(app, ["--path", str(sample_repo), "--budget", "4000"])
    assert r2.exit_code == 0
    assert "Using cached result" not in r2.output
    assert "/ 4000 ===" in r2.output


# ─── Zero Stdout Pollution During MCP Tool Calls ─────────────────────────────

def test_zero_stdout_pollution_across_all_tools(sample_repo: Path, capsys, monkeypatch):
    # Force the >20000 files warning branch to verify non_interactive + stderr routing
    monkeypatch.setattr("context_pack.scanner._estimate_directory_size", lambda _: 25000)

    repo_map(str(sample_repo))
    get_context(str(sample_repo), budget=2000)
    get_diff_context(str(sample_repo))
    get_impact_graph(str(sample_repo), target_file="src/core.py")

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "25000+" in captured.err
    assert ".contextignore" in captured.err


# ─── CLI Backward Compatibility & mcp Subcommand Dispatch ────────────────────

def test_cli_flags_backward_compatible(sample_repo: Path, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(cache_mod, "CACHE_DIR", str(tmp_path / "compat_cache"))
    runner = CliRunner()
    res = runner.invoke(
        app,
        ["--path", str(sample_repo), "--no-snippets", "--top", "2", "--budget", "2500"],
    )
    assert res.exit_code == 0
    assert "PROJECT SUMMARY" in res.output
    assert "Language: Python" in res.output

    res_pos = runner.invoke(
        app,
        [str(sample_repo), "--no-snippets", "--top", "2", "--budget", "2500"],
    )
    assert res_pos.exit_code == 0
    assert "PROJECT SUMMARY" in res_pos.output


def test_cli_main_dispatches_mcp_and_preserves_flags(sample_repo: Path, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(cache_mod, "CACHE_DIR", str(tmp_path / "main_cache"))
    called = []
    monkeypatch.setattr("context_pack.mcp_server.run_mcp_server", lambda: called.append(True))

    main(["mcp"])
    assert called == [True]

    # Non-mcp invocation still routes to Typer app
    runner = CliRunner()
    out_file = tmp_path / "out.md"
    res = runner.invoke(app, ["--path", str(sample_repo), "--output", str(out_file)])
    assert res.exit_code == 0
    assert out_file.exists()
