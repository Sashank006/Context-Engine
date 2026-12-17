import json
import os
import platform
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from context_pack.analyzer import analyze
from context_pack.cache import clear_cache
from context_pack.context_assembler import estimate_tokens
from context_pack.scanner import scan_directory

REPOS = {
    "fastapi": "https://github.com/fastapi/fastapi.git",
    "httpx": "https://github.com/encode/httpx.git",
    "flask": "https://github.com/pallets/flask.git",
}

REPOS_DIR = Path(__file__).resolve().parent / ".repos"
RESULTS_PATH = Path(__file__).resolve().parent / "results.json"
BUDGETS = (8000, 16000, 32000)
TARGET_COMMITS = 20
HEADER_RE = re.compile(r"^--- (.+) ---$")


def _run_git(args: list[str], cwd: Path | None = None) -> str:
    cmd = ["git", *args]
    res = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if res.returncode != 0 and "SEC_E_UNTRUSTED_ROOT" in res.stderr:
        # Windows Schannel may fail on machines lacking root CA updates; retry with Git's OpenSSL CA bundle
        res = subprocess.run(
            ["git", "-c", "http.sslBackend=openssl", *args],
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    if res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed ({res.returncode}): {res.stderr.strip()}")
    return res.stdout


def ensure_repo(name: str, url: str) -> Path:
    REPOS_DIR.mkdir(parents=True, exist_ok=True)
    repo_dir = REPOS_DIR / name
    if not (repo_dir / ".git").exists():
        print(f"Cloning {name} from {url}...", file=sys.stderr)
        _run_git(["clone", "--depth=150", url, str(repo_dir)])
    return repo_dir


def extract_recent_source_commits(
    repo_dir: Path,
    scanned_rel_files: set[str],
    target_count: int = TARGET_COMMITS,
) -> list[dict]:
    """Return up to target_count recent commits modifying >= 1 non-test scanned source file."""
    for deepen in (0, 150, 150):
        if deepen > 0:
            _run_git(["fetch", f"--deepen={deepen}"], cwd=repo_dir)

        raw = _run_git(["log", "--name-only", "--pretty=format:__COMMIT__:%H"], cwd=repo_dir)
        commits: list[dict] = []
        current_sha: str | None = None
        current_files: set[str] = set()

        def _flush():
            if current_sha and current_files:
                commits.append({"sha": current_sha, "files": sorted(current_files)})

        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("__COMMIT__:"):
                _flush()
                if len(commits) >= target_count:
                    break
                current_sha = line.split(":", 1)[1].strip()
                current_files = set()
            else:
                norm = line.replace("\\", "/").lstrip("./")
                if norm in scanned_rel_files:
                    current_files.add(norm)
        else:
            _flush()

        if len(commits) >= target_count:
            return commits[:target_count]

    return commits[:target_count]


def compute_baseline_tokens(file_paths: list[str]) -> int:
    total = 0
    for fp in file_paths:
        try:
            with open(fp, encoding="utf-8", errors="replace") as f:
                total += estimate_tokens(f.read())
        except OSError:
            continue
    return total


def extract_packed_files(context_text: str) -> set[str]:
    packed: set[str] = set()
    for line in context_text.splitlines():
        m = HEADER_RE.match(line.strip())
        if m:
            packed.add(m.group(1).strip().replace("\\", "/"))
    return packed


def benchmark_repo(name: str, url: str) -> dict:
    repo_dir = ensure_repo(name, url)
    commit_sha = _run_git(["rev-parse", "HEAD"], cwd=repo_dir).strip()

    scanned_files, _ = scan_directory(str(repo_dir), non_interactive=True, quiet=True)
    scanned_rel = {
        os.path.relpath(fp, repo_dir).replace("\\", "/")
        for fp in scanned_files
    }
    baseline_tokens = compute_baseline_tokens(scanned_files)
    commits = extract_recent_source_commits(repo_dir, scanned_rel, TARGET_COMMITS)
    total_gt_files = sum(len(c["files"]) for c in commits)

    budget_results = {}
    for budget in BUDGETS:
        clear_cache(str(repo_dir))
        t0 = time.perf_counter()
        analysis = analyze(
            str(repo_dir),
            max_tokens=budget,
            llm_provider=None,
            skip_validation=True,
            non_interactive=True,
            quiet=True,
            redact=True,
        )
        runtime_sec = round(time.perf_counter() - t0, 3)

        context_text = analysis["context"]
        packed_tokens = estimate_tokens(context_text)
        packed_files = extract_packed_files(context_text)

        tokens_saved_pct = (
            round(((baseline_tokens - packed_tokens) / baseline_tokens) * 100.0, 2)
            if baseline_tokens > 0
            else 0.0
        )

        total_hits = sum(len(set(c["files"]) & packed_files) for c in commits)
        any_hit_commits = sum(1 for c in commits if set(c["files"]) & packed_files)
        per_commit_recalls = [
            len(set(c["files"]) & packed_files) / len(c["files"])
            for c in commits
            if c["files"]
        ]

        file_recall_pct = round((total_hits / total_gt_files) * 100.0, 2) if total_gt_files > 0 else 0.0
        macro_recall_pct = (
            round((sum(per_commit_recalls) / len(per_commit_recalls)) * 100.0, 2)
            if per_commit_recalls
            else 0.0
        )

        budget_results[str(budget)] = {
            "budget": budget,
            "runtime_sec": runtime_sec,
            "packed_tokens": packed_tokens,
            "tokens_saved_pct": tokens_saved_pct,
            "packed_file_count": len(packed_files),
            "gt_file_hits": total_hits,
            "gt_file_total": total_gt_files,
            "file_recall_pct": file_recall_pct,
            "macro_commit_recall_pct": macro_recall_pct,
            "commits_with_any_hit": any_hit_commits,
            "commits_evaluated": len(commits),
        }

    return {
        "repo": name,
        "url": url,
        "commit_sha": commit_sha,
        "scanned_files": len(scanned_files),
        "baseline_tokens": baseline_tokens,
        "commits_evaluated": len(commits),
        "gt_file_total": total_gt_files,
        "budgets": budget_results,
    }


def format_markdown_table(repos_data: list[dict]) -> str:
    lines = [
        "| Repo | Scanned Files | Baseline Tokens | Budget | Cold Runtime (s) | Packed Tokens | Tokens Saved | File Recall (20 commits) |",
        "|------|--------------:|----------------:|-------:|-----------------:|--------------:|-------------:|-------------------------:|",
    ]
    for repo in repos_data:
        for b_key in [str(b) for b in BUDGETS]:
            b = repo["budgets"][b_key]
            lines.append(
                f"| {repo['repo']} | {repo['scanned_files']:,} | {repo['baseline_tokens']:,} | "
                f"{b['budget']:,} | {b['runtime_sec']:.3f} | {b['packed_tokens']:,} | "
                f"{b['tokens_saved_pct']:.2f}% | {b['file_recall_pct']:.2f}% ({b['gt_file_hits']}/{b['gt_file_total']}) |"
            )
    return "\n".join(lines)


def main():
    repos_data = [benchmark_repo(name, url) for name, url in REPOS.items()]
    payload = {
        "environment": {
            "python_version": platform.python_version(),
            "os": platform.platform(),
            "machine": platform.machine(),
            "processor": platform.processor(),
        },
        "repos": repos_data,
    }

    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(RESULTS_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)

    print(format_markdown_table(repos_data))


if __name__ == "__main__":
    main()
