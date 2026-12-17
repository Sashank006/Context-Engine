import typer
import os
import sys
import tempfile
import shutil
import subprocess
from rich.console import Console
from rich.table import Table
from context_pack.analyzer import analyze
from context_pack.llm_validator import get_api_key
from context_pack.deep_dive import start_deep_dive
from typing import Optional
from context_pack.cache import get_cached, save_cache, clear_cache
from context_pack.diff_context import get_diff, format_diff_output

app = typer.Typer()
console = Console()


def clone_repo(url: str) -> str | None:
    """Clone a GitHub repo to a temp directory. Returns the temp path or None on failure."""

    # validate URL format
    if not url.startswith(('https://', 'http://', 'git@')):
        console.print(f"[red]Invalid URL: {url}. Must start with https://, http://, or git@[/red]")
        return None

    # check git is installed
    try:
        subprocess.run(['git', '--version'], check=True, capture_output=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        console.print("[red]Git is not installed or not in PATH. Please install git first.[/red]")
        return None

    tmp_dir = tempfile.mkdtemp(prefix='contextpack_')
    console.print(f"[blue]Cloning {url}...[/blue]")
    try:
        subprocess.run(
            ['git', 'clone', '--depth=1', url, tmp_dir],
            check=True,
            capture_output=True,
            timeout=120
        )
        console.print(f"[green]Cloned successfully.[/green]")
        return tmp_dir
    except subprocess.TimeoutExpired:
        console.print("[red]Clone timed out after 2 minutes. The repo may be too large or your connection is slow.[/red]")
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return None
    except subprocess.CalledProcessError as e:
        error_msg = e.stderr.decode().strip()
        if 'not found' in error_msg.lower() or '404' in error_msg:
            console.print("[red]Repository not found. Check the URL or make sure it is a public repo.[/red]")
        elif 'authentication' in error_msg.lower() or '403' in error_msg:
            console.print("[red]Authentication failed. ContextPack only supports public repositories.[/red]")
        else:
            console.print(f"[red]Failed to clone repo: {error_msg}[/red]")
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return None


def format_as_markdown(context: str) -> str:
    """Convert raw context output into clean markdown with tables and code blocks."""
    lines = context.split('\n')
    md = []
    i = 0

    md.append("# ContextPack — Project Summary\n")

    while i < len(lines):
        line = lines[i]

        # metadata section
        if line.strip() == '=== PROJECT SUMMARY ===':
            md.append("## Metadata\n")
            md.append("| Field | Value |")
            md.append("|-------|-------|")
            i += 1
            while i < len(lines) and not lines[i].startswith('==='):
                meta_line = lines[i].strip()
                if ': ' in meta_line:
                    key, val = meta_line.split(': ', 1)
                    md.append(f"| {key} | {val} |")
                i += 1
            md.append("")

        # key files section
        elif line.strip() == '=== KEY FILES ===':
            md.append("## Key Files\n")
            i += 1

        # file header
        elif line.startswith('--- ') and line.endswith(' ---'):
            filepath = line[4:-4].strip()
            ext = os.path.splitext(filepath)[1].lstrip('.')
            lang_map = {
                'py': 'python', 'js': 'javascript', 'ts': 'typescript',
                'c': 'c', 'cpp': 'cpp', 'h': 'c', 'java': 'java',
                'go': 'go', 'rs': 'rust', 'rb': 'ruby', 'lua': 'lua',
                'sh': 'bash', 'cs': 'csharp', 'kt': 'kotlin',
            }
            lang = lang_map.get(ext, '')
            md.append(f"### `{filepath}`")
            md.append(f"```{lang}")
            i += 1
            # collect code lines until next file or section
            while i < len(lines):
                next_line = lines[i]
                if (next_line.startswith('--- ') and next_line.endswith(' ---')) or next_line.startswith('===') or 'Token budget reached' in next_line:
                    break
                md.append(next_line)
                i += 1
            md.append("```\n")

        # token estimate line
        elif line.startswith('=== Token estimate'):
            md.append(f"\n---\n_{line.strip('=').strip()}_")
            i += 1

        # token budget message
        elif 'Token budget reached' in line:
            md.append(f"\n> {line.strip()}")
            i += 1

        else:
            i += 1

    return '\n'.join(md)


def save_output(context: str, output_path: str):
    """Save context to .md or .txt file."""
    ext = os.path.splitext(output_path)[1].lower()

    # validate extension
    if ext not in ('.md', '.txt', ''):
        console.print(f"[red]Unsupported output format: {ext}. Use .md or .txt[/red]")
        return

    # create parent directory if it doesn't exist
    parent_dir = os.path.dirname(os.path.abspath(output_path))
    if not os.path.exists(parent_dir):
        try:
            os.makedirs(parent_dir, exist_ok=True)
        except OSError as e:
            console.print(f"[red]Could not create output directory: {e}[/red]")
            return

    if ext == '.md':
        content = format_as_markdown(context)
    else:
        content = context

    try:
        with open(output_path, 'w', encoding='utf-8') as f:
            f.write(content)
        console.print(f"[green]Context saved to: {output_path}[/green]")
    except PermissionError:
        console.print(f"[red]Permission denied: cannot write to {output_path}[/red]")
    except OSError as e:
        if e.errno == 28:  # ENOSPC - no space left on device
            console.print("[red]Disk full: not enough space to save the file.[/red]")
        else:
            console.print(f"[red]Could not save file: {e}[/red]")


@app.command()
def scan(
    target_path: Optional[str] = typer.Argument(None, help="Directory to scan (optional; alternative to --path)"),
    path: str = typer.Option(".", "--path", help="Directory path to scan"),
    url: Optional[str] = typer.Option(None, "--url", "-u", help="GitHub URL to clone and analyze"),
    budget: int = typer.Option(2000, "--budget", "-b", help="Max token budget for context output (default: 2000)"),
    llm: Optional[str] = typer.Option(None, "--llm", help="LLM provider: gemini, openai, anthropic"),
    deep_dive: bool = typer.Option(False, "--deep-dive", "-d", help="Start interactive Deep Dive mode after analysis"),
    no_snippets: bool = typer.Option(False, "--no-snippets", help="Show only file names and descriptions, no code snippets"),
    top: int = typer.Option(None, "--top", help="Show only top N key files (e.g. --top 5)"),
    output: Optional[str] = typer.Option(None, "--output", "-o", help="Save context to file e.g. context.md or context.txt"),
    clear_cache_flag: bool = typer.Option(False, "--clear-cache", help="Clear cached result for this path and re-analyze"),
    show_diff: bool = typer.Option(False, "--diff", help="Show unstaged changes"),
    diff_target: Optional[str] = typer.Option(None, "--diff-target", help="Diff against a commit or branch e.g. HEAD or main"),
    no_redact: bool = typer.Option(False, "--no-redact", help="Disable default secret redaction in context and diff output"),
):
    """Scan a directory or GitHub URL and generate LLM-ready context."""

    if target_path is not None:
        path = target_path

    tmp_dir = None
    redact = not no_redact

    # --- GITHUB URL MODE ---
    if url:
        tmp_dir = clone_repo(url)
        if tmp_dir is None:
            return
        path = tmp_dir

    # --- CACHE CHECK ---
    if clear_cache_flag:
        clear_cache(path)
        console.print(f"[yellow]Cache cleared for: {path}[/yellow]")
        return

    cache_budget = 2000 if budget <= 0 else budget
    cached = get_cached(path, budget=cache_budget, no_snippets=no_snippets, top=top, redact=redact)

    # --- DIFF MODE ---
    if show_diff or diff_target:
        console.print(f"[blue]Running diff on: {path}[/blue]")
        result = analyze(path, max_tokens=budget, redact=redact)
        diff_result = get_diff(path, target=diff_target if diff_target else None, redact=redact)
        if diff_result is None:
            console.print("[red]Could not run git diff. Is this a git repository?[/red]")
            return
        output_text = format_diff_output(diff_result, result['ranked_files'], redact=redact)
        console.print(output_text)
        if output:
            save_output(output_text, output)
        return

    # --- DEEP DIVE MODE (use cache if available, skip all output) ---
    if deep_dive:
        if not llm:
            console.print("[red]Deep Dive requires --llm. Example: --llm gemini[/red]")
            if tmp_dir:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            return
        api_key = get_api_key(llm)
        if not api_key:
            console.print(f"[red]No API key found for {llm}. Set {llm.upper()}_API_KEY environment variable.[/red]")
            if tmp_dir:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            return
        if not cached:
            # only scan if no cache
            result = analyze(path, max_tokens=budget, llm_provider=None, skip_validation=True, redact=redact)
            save_cache(path, result['context'], budget=cache_budget, no_snippets=no_snippets, top=top, redact=redact)
        else:
            result = analyze(path, max_tokens=budget, llm_provider=None, skip_validation=True, redact=redact)
        start_deep_dive(result["context"], llm, api_key, result["ranked_files"], result.get("file_descriptions", {}))
        if tmp_dir:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        return

    # --- NORMAL SCAN MODE ---
    if cached:
        console.print(f"[green]Using cached result (repo unchanged). Use --clear-cache to force re-analysis.[/green]")
        console.print(cached, markup=False)
        if output:
            save_output(cached, output)
        return

    console.print(f"[blue]Scanning: {path}[/blue]")
    # validate budget
    if budget <= 0:
        console.print("[red]Invalid budget: must be a positive number. Using default of 2000.[/red]")
        budget = 2000
    elif budget < 500:
        console.print(f"[yellow]Warning: budget of {budget} tokens is very low and may produce incomplete output.[/yellow]")
    if budget != 2000:
        console.print(f"[yellow]Token budget set to: {budget}[/yellow]")
    if llm:
        console.print(f"[yellow]LLM validation enabled: {llm}[/yellow]")

    result = analyze(path, max_tokens=budget, llm_provider=llm, skip_validation=False, no_snippets=no_snippets, top=top, redact=redact)

    table = Table(title="Code Files")
    table.add_column("File", style="cyan")

    for f in result['files'][:20]:
        try:
            display = os.path.relpath(f, path)
        except ValueError:
            display = f
        table.add_row(display)

    if len(result['files']) > 20:
        table.add_row(f"... and {len(result['files']) - 20} more")

    console.print(f"[green]Found {len(result['files'])} files[/green]\n")
    console.print(table)

    if not output:
        console.print(result['context'], markup=False)

    # --- SAVE TO CACHE ---
    save_cache(path, result['context'], budget=budget, no_snippets=no_snippets, top=top, redact=redact)

    # --- SAVE OUTPUT ---
    if output:
        save_output(result['context'], output)

    # --- CLEANUP TEMP DIR ---
    if tmp_dir:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        console.print(f"[blue]Cleaned up temp directory.[/blue]")


def main(argv: list[str] | None = None):
    """CLI entrypoint: dispatches `mcp` to stdio server, otherwise runs Typer app."""
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] == "mcp":
        if any(flag in args[1:] for flag in ("-h", "--help")):
            typer.echo("Usage: context-engine mcp\n\nStart the read-only Context-Engine MCP server over stdio.")
            return
        from context_pack.mcp_server import run_mcp_server
        run_mcp_server()
        return

    if argv is not None:
        app(args=argv)
    else:
        app()


if __name__ == "__main__":
    main()