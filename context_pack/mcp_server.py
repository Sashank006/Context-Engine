from collections import deque
import contextlib
import os
import sys
from typing import Annotated

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from context_pack import __version__
from context_pack.analyzer import analyze
from context_pack.context_assembler import CHARS_PER_TOKEN, estimate_tokens
from context_pack.diff_context import format_diff_output, get_diff
from context_pack.entry_point_detector import detect_entry_point
from context_pack.file_ranker import build_import_graph, rank_files
from context_pack.language_detector import detect_languages, get_primary_language
from context_pack.scanner import scan_directory

MAX_GRAPH_RESULTS = 50

READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)

mcp = MCPServer("context-engine", version=__version__)


def _clamp(value: int, minimum: int, maximum: int) -> int:
    return max(minimum, min(maximum, int(value)))


def _validate_repo_path(path: str) -> str:
    if not path or not isinstance(path, str):
        raise ValueError("Repository path must be a non-empty string.")
    resolved = os.path.realpath(path)
    if not os.path.exists(resolved):
        raise ValueError(f"Path does not exist: {path}")
    if not os.path.isdir(resolved):
        raise ValueError(f"Path is not a directory: {path}")
    return resolved


def _resolve_target_file(repo_root: str, target_file: str) -> str:
    if not target_file or not isinstance(target_file, str):
        raise ValueError("target_file must be a non-empty string.")
    repo_real = os.path.realpath(repo_root)
    candidate = (
        os.path.realpath(target_file)
        if os.path.isabs(target_file)
        else os.path.realpath(os.path.join(repo_real, target_file))
    )
    try:
        common = os.path.commonpath([repo_real, candidate])
    except ValueError as exc:
        raise ValueError(f"target_file escapes repository root: {target_file}") from exc
    if common != repo_real:
        raise ValueError(f"target_file escapes repository root: {target_file}")
    if not os.path.isfile(candidate):
        raise ValueError(f"target_file does not exist: {target_file}")
    return candidate


def _rel_path(filepath: str, base_path: str) -> str:
    try:
        return os.path.relpath(os.path.realpath(filepath), os.path.realpath(base_path)).replace("\\", "/")
    except ValueError:
        return filepath.replace("\\", "/")


def _truncate_to_token_budget(text: str, budget: int) -> str:
    if estimate_tokens(text) <= budget:
        return text
    suffix = "\n... [truncated to token budget]"
    suffix_tokens = estimate_tokens(suffix)
    target_tokens = max(1, budget - suffix_tokens)
    lo, hi = 0, len(text)
    best = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        if estimate_tokens(text[:mid]) <= target_tokens:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    return text[:best].rstrip() + suffix


def _traverse_graph(
    start_fp: str,
    adjacency: dict[str, list[str]],
    max_depth: int,
    repo_root: str,
    cap: int = MAX_GRAPH_RESULTS,
) -> tuple[list[dict], bool]:
    visited = {start_fp}
    queue: deque[tuple[str, int]] = deque([(start_fp, 0)])
    results: list[dict] = []
    truncated = False

    while queue:
        current, hop = queue.popleft()
        if hop >= max_depth:
            continue
        for neighbor in adjacency.get(current, []):
            if neighbor in visited:
                continue
            visited.add(neighbor)
            if len(results) >= cap:
                truncated = True
                return results, truncated
            results.append({"path": _rel_path(neighbor, repo_root), "hop": hop + 1})
            queue.append((neighbor, hop + 1))

    return results, truncated


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
def repo_map(
    path: Annotated[str, Field(description="Path to the repository root directory")] = ".",
    top: Annotated[int, Field(description="Maximum number of top-ranked files to return (clamped to 1..100)")] = 15,
) -> dict:
    """Return a deterministic structural map of a repository: language, framework, patterns, entry point, dependencies, and top-ranked files."""
    with contextlib.redirect_stdout(sys.stderr):
        repo_root = _validate_repo_path(path)
        clamped_top = _clamp(top, 1, 100)
        result = analyze(
            repo_root,
            max_tokens=2000,
            llm_provider=None,
            skip_validation=True,
            no_snippets=True,
            top=clamped_top,
            non_interactive=True,
            quiet=True,
        )
        entry_point = result.get("entry_point")
        if entry_point and entry_point != "Unknown":
            entry_display = _rel_path(entry_point, repo_root)
        else:
            entry_display = entry_point or "Unknown"

        all_deps = result.get("dependencies", [])
        descriptions = result.get("file_descriptions", {})
        top_files = [
            {
                "path": _rel_path(fp, repo_root),
                "score": score,
                "description": descriptions.get(fp, ""),
            }
            for fp, score in result.get("ranked_files", [])[:clamped_top]
        ]
        return {
            "path": repo_root,
            "language": result["language"],
            "secondary_languages": sorted(result.get("secondary", {}).keys()),
            "framework": result["framework"],
            "patterns": result["patterns"],
            "entry_point": entry_display,
            "total_files": len(result["files"]),
            "dependencies": [d["name"] for d in all_deps if not d.get("dev", False)][:25],
            "dev_dependencies": [d["name"] for d in all_deps if d.get("dev", False)][:15],
            "top_files": top_files,
        }


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
def get_context(
    path: Annotated[str, Field(description="Path to the repository root directory")] = ".",
    budget: Annotated[int, Field(description="Maximum token budget (clamped to 500..64000)")] = 2000,
    no_snippets: Annotated[bool, Field(description="Return only file names and descriptions without code snippets")] = False,
    top: Annotated[int | None, Field(description="Limit output to top N key files (clamped to 1..200)")] = None,
) -> str:
    """Generate deterministic, offline, token-budgeted codebase context without any LLM calls."""
    with contextlib.redirect_stdout(sys.stderr):
        repo_root = _validate_repo_path(path)
        clamped_budget = _clamp(budget, 500, 64000)
        clamped_top = _clamp(top, 1, 200) if top is not None else None
        result = analyze(
            repo_root,
            max_tokens=clamped_budget,
            llm_provider=None,
            skip_validation=True,
            no_snippets=no_snippets,
            top=clamped_top,
            non_interactive=True,
            quiet=True,
            redact=True,
        )
        return result["context"]


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
def get_diff_context(
    path: Annotated[str, Field(description="Path to the git repository root directory")] = ".",
    target: Annotated[str | None, Field(description="Optional git ref/commit/branch to diff against (None for unstaged changes)")] = None,
    budget: Annotated[int, Field(description="Maximum token budget for diff output (clamped to 500..32000)")] = 4000,
) -> str:
    """Return deterministic git diff summary prioritized by static file importance within a token budget."""
    with contextlib.redirect_stdout(sys.stderr):
        repo_root = _validate_repo_path(path)
        clamped_budget = _clamp(budget, 500, 32000)
        diff_result = get_diff(repo_root, target=target, quiet=True, redact=True)
        if diff_result is None:
            return "=== DIFF SUMMARY ===\nCould not run git diff (not a git repository or git unavailable)."

        files, _ = scan_directory(repo_root, non_interactive=True, quiet=True)
        if files:
            lang = get_primary_language(detect_languages(files))["primary"]
            entry_point = detect_entry_point(files, lang)
            ranked_files = rank_files(files, entry_point)
        else:
            ranked_files = []

        max_diff_chars = max(2000, (clamped_budget * CHARS_PER_TOKEN) - 800)
        output = format_diff_output(diff_result, ranked_files, max_diff_chars=max_diff_chars, redact=True)
        return _truncate_to_token_budget(output, clamped_budget)


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
def get_impact_graph(
    path: Annotated[str, Field(description="Path to the repository root directory")] = ".",
    target_file: Annotated[str | None, Field(description="Optional file path within repo to inspect inbound callers and outbound dependencies")] = None,
    depth: Annotated[int, Field(description="Traversal hop depth (clamped to 1..5)")] = 2,
) -> dict:
    """Inspect static import dependencies and reverse-caller blast radius in the repository."""
    with contextlib.redirect_stdout(sys.stderr):
        repo_root = _validate_repo_path(path)
        clamped_depth = _clamp(depth, 1, 5)
        files, _ = scan_directory(repo_root, non_interactive=True, quiet=True)
        outgoing, incoming, _, _ = build_import_graph(files)

        if target_file is not None:
            resolved_target = _resolve_target_file(repo_root, target_file)
            real_to_key = {os.path.realpath(fp): fp for fp in files}
            key = real_to_key.get(resolved_target)
            if key is None:
                # Target exists inside repo_root (e.g. skipped/non-code or outside MAX_FILES)
                return {
                    "path": repo_root,
                    "target_file": _rel_path(resolved_target, repo_root),
                    "depth": clamped_depth,
                    "direct_in_degree": 0,
                    "direct_out_degree": 0,
                    "callers": [],
                    "callers_truncated": False,
                    "dependencies": [],
                    "dependencies_truncated": False,
                    "truncated": False,
                    "blast_radius": 0,
                }

            callers, callers_truncated = _traverse_graph(key, incoming, clamped_depth, repo_root)
            dependencies, deps_truncated = _traverse_graph(key, outgoing, clamped_depth, repo_root)
            return {
                "path": repo_root,
                "target_file": _rel_path(key, repo_root),
                "depth": clamped_depth,
                "direct_in_degree": len(incoming.get(key, [])),
                "direct_out_degree": len(outgoing.get(key, [])),
                "callers": callers,
                "callers_truncated": callers_truncated,
                "dependencies": dependencies,
                "dependencies_truncated": deps_truncated,
                "truncated": callers_truncated or deps_truncated,
                "blast_radius": len(callers),
            }

        hubs_all = sorted(
            files,
            key=lambda fp: (-len(incoming.get(fp, [])), -len(outgoing.get(fp, [])), _rel_path(fp, repo_root)),
        )
        truncated = len(hubs_all) > MAX_GRAPH_RESULTS
        hubs = [
            {
                "path": _rel_path(fp, repo_root),
                "in_degree": len(incoming.get(fp, [])),
                "out_degree": len(outgoing.get(fp, [])),
            }
            for fp in hubs_all[:MAX_GRAPH_RESULTS]
        ]
        return {
            "path": repo_root,
            "target_file": None,
            "depth": clamped_depth,
            "total_nodes": len(files),
            "total_edges": sum(len(v) for v in outgoing.values()),
            "hubs": hubs,
            "truncated": truncated,
        }


def run_mcp_server():
    """Start the Context-Engine MCP server over stdio."""
    mcp.run(transport="stdio")
