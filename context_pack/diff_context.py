import subprocess
import os
import sys

from context_pack.redactor import redact_secrets


def _log(msg: str, quiet: bool = False):
    stream = sys.stderr if quiet else sys.stdout
    print(msg, file=stream)


def get_diff(path: str, target: str = None, quiet: bool = False, redact: bool = True) -> dict | None:
    """
    Run git diff and return structured result.
    target: None = unstaged changes, 'HEAD' = since last commit, or branch name
    Returns dict with changed files and diff summary, or None on failure.
    """
    try:
        # check git is installed
        try:
            subprocess.run(['git', '--version'], check=True, capture_output=True)
        except FileNotFoundError:
            _log("[Error] Git is not installed or not in PATH. Cannot run --diff.", quiet)
            return None

        # check if path is a git repo
        check = subprocess.run(
            ['git', '-C', path, 'rev-parse', '--is-inside-work-tree'],
            capture_output=True, text=True
        )
        if check.returncode != 0:
            _log(f"[Error] {path} is not a git repository. Cannot run --diff.", quiet)
            return None

        # build git diff command
        cmd = ['git', '-C', path, 'diff']
        if target:
            cmd.append(target)

        result = subprocess.run(cmd, capture_output=True, text=True)

        if result.returncode != 0:
            _log(f"[Error] git diff failed: {result.stderr.strip()}", quiet)
            return None

        diff_output = result.stdout
        if not diff_output.strip():
            label = "unstaged changes" if not target else f"diff with {target}"
            return {'files': [], 'diff': '', 'message': f'No {label} found.'}

        # parse changed files from diff output
        changed_files = []
        for line in diff_output.split('\n'):
            if line.startswith('diff --git'):
                # extract file path from "diff --git a/path b/path"
                parts = line.split(' b/')
                if len(parts) > 1:
                    changed_files.append(parts[1].strip())

        if redact:
            diff_output = redact_secrets(diff_output)

        return {
            'files': changed_files,
            'diff': diff_output,
            'message': None
        }

    except (subprocess.SubprocessError, FileNotFoundError):
        return None


def format_diff_output(diff_result: dict, ranked_files: list, max_diff_chars: int = 2000, redact: bool = True) -> str:
    """
    Format diff result into a clean summary.
    Highlights which changed files are important according to our ranker.
    """
    if diff_result.get('message'):
        return f"=== DIFF SUMMARY ===\n{diff_result['message']}"

    changed = diff_result['files']
    ranked_paths = [os.path.basename(fp) for fp, _ in ranked_files]

    # check which changed files are important
    important_changed = [f for f in changed if os.path.basename(f) in ranked_paths]
    other_changed = [f for f in changed if os.path.basename(f) not in ranked_paths]

    lines = ["=== WHAT CHANGED ==="]
    lines.append(f"Total files changed: {len(changed)}")

    if important_changed:
        lines.append("\nKey files modified (high importance):")
        for f in important_changed:
            lines.append(f"  * {f}")

    if other_changed:
        lines.append("\nOther files modified:")
        for f in other_changed[:10]:  # cap at 10 to avoid noise
            lines.append(f"  - {f}")
        if len(other_changed) > 10:
            lines.append(f"  ... and {len(other_changed) - 10} more")

    # include raw diff truncated to max_diff_chars
    raw_diff = diff_result['diff']
    if len(raw_diff) > max_diff_chars:
        raw_diff = raw_diff[:max_diff_chars] + '\n... [diff truncated, use Deep Dive for full details]'

    lines.append(f"\n=== RAW DIFF ===\n{raw_diff}")

    formatted = '\n'.join(lines)
    if redact:
        formatted = redact_secrets(formatted)
    return formatted