# Context-Engine

Deterministic, offline, token-budgeted codebase context for coding agents and local LLMs. Zero LLM calls, zero embeddings, zero vector DBs, zero background daemons.

Most repo packers dump your entire codebase into a 200k-token blob. Most "context engines" spin up a daemon, download an embedding model, and index into a vector database. Context-Engine builds a static import-dependency graph using Tree-sitter ASTs (Python, JS/TS, Go, Rust) plus fast static fallbacks across 40+ languages, ranks files by structural centrality and content signals, redacts secrets by default, and packs the highest-signal snippets strictly inside your token budget.

<!-- Replace with a 30-second terminal GIF showing: `context-engine . --budget 8000` and an MCP tool call in Claude Code / Cursor -->
<p align="center">
  <img src="demo.gif" alt="Context-Engine Demo" width="720" />
</p>

---

## Quick Start

```bash
pip install context-engine-cli
```

Run from any repository root:

```bash
# Pack ranked context strictly within an 8k token budget (secrets redacted by default)
context-engine . --budget 8000

# Diff-only context for PR reviews or pre-commit checks
context-engine . --diff

# Run as a read-only stdio MCP server for Claude Code, Cursor, or Windsurf
context-engine mcp
```

*(The legacy `context-pack` command and all existing flags remain supported.)*

---

## Native MCP Server (Read-Only)

Add Context-Engine to Claude Code, Cursor, or Windsurf over stdio:

```json
{
  "mcpServers": {
    "context-engine": {
      "command": "context-engine",
      "args": ["mcp"]
    }
  }
}
```

Exposes 4 deterministic, read-only tools (`read_only_hint=True`):

- `repo_map(path, top)` — Language, framework, entry points, dependencies, and top-ranked files.
- `get_context(path, budget, no_snippets, top)` — Token-budgeted, secret-redacted codebase context.
- `get_diff_context(path, target, budget)` — Ranked context around your current git diff.
- `get_impact_graph(path, target_file, depth)` — Inbound callers, outbound dependencies, and blast-radius traversal up to `depth` hops.

---

## Default Secret Redaction

Before any output leaves the CLI or MCP server, a zero-dependency redactor strips private key blocks, AWS keys, GitHub PATs, OpenAI/Anthropic/Slack/Stripe/Google API keys, Bearer tokens, and `.env` / URL credentials, replacing them with typed placeholders like `[REDACTED:GITHUB_TOKEN]` while preserving key names and ignoring placeholders, UUIDs, and git SHAs. Pass `--no-redact` on the CLI to opt out (MCP mode always redacts).

---

## Benchmarks

Reproducible cold-run benchmark (`python benchmarks/run.py`) against shallow clones of `fastapi`, `httpx`, and `flask`. Baseline tokens are counted across the exact same scanned source files. File recall measures how many non-test source files modified in the last 20 source-touching commits appear in the packed output (with zero PR/diff hints given to the ranker).

| Repo | Scanned Files | Baseline Tokens | Budget | Cold Runtime | Packed Tokens | Tokens Saved | File Recall (20 commits) |
|------|--------------:|----------------:|-------:|-------------:|--------------:|-------------:|-------------------------:|
| fastapi | 518 | 229,906 | 8,000 | 1.31s | 7,906 | 96.56% | 24.53% (13/53) |
| fastapi | 518 | 229,906 | 16,000 | 1.31s | 15,860 | 93.10% | 45.28% (24/53) |
| fastapi | 518 | 229,906 | 32,000 | 1.35s | 31,749 | 86.19% | 60.38% (32/53) |
| httpx | 22 | 63,472 | 8,000 | 0.22s | 6,769 | 89.34% | 100.00% (39/39) |
| httpx | 22 | 63,472 | 16,000 | 0.23s | 10,223 | 83.89% | 100.00% (39/39) |
| httpx | 22 | 63,472 | 32,000 | 0.27s | 20,559 | 67.61% | 100.00% (39/39) |
| flask | 24 | 75,378 | 8,000 | 0.21s | 7,754 | 89.71% | 100.00% (27/27) |
| flask | 24 | 75,378 | 16,000 | 0.19s | 10,978 | 85.44% | 100.00% (27/27) |
| flask | 24 | 75,378 | 32,000 | 0.23s | 20,825 | 72.37% | 100.00% (27/27) |

> **Note:** `httpx` (22 files) and `flask` (24 files) are compact enough that an 8k+ budget fits snippets from nearly every source file while still cutting ~89% of raw tokens. `fastapi` (518 files) is the ranking stress test. Full raw results and commit SHAs are in [`benchmarks/results.json`](benchmarks/results.json).

---

## Engine Capabilities

| Component | What it does |
|---|---|
| **Two-pass scanner** | Prunes ignored folders before reading any files — fast on large repos |
| **Tree-sitter AST graph** | Extracts imports with Tree-sitter ASTs (Python, JS/TS/TSX, Go, Rust) + regex fallback across other languages |
| **File ranker** | Multi-signal scoring: filename heuristics + content signals + import centrality + path depth |
| **Secret redactor** | Zero-dependency redaction of keys, PATs, Bearer tokens, and `.env`/URL credentials by default |
| **MCP server** | Read-only stdio server (`context-engine mcp`) exposing `repo_map`, `get_context`, `get_diff_context`, and `get_impact_graph` |
| **Language detector** | Primary + secondary language detection across 40+ language configs |
| **Framework detector** | Runtime deps only, priority-ordered, 10+ frameworks |
| **Pattern detector** | Identifies REST API, MVC, CLI Tool, Microservice patterns via keyword signals |
| **Token assembler** | Budget-driven packing with `tiktoken` (`cl100k_base`) guard — never truncates mid-file |
| **LLM layer** | Optional re-ranking + descriptions via Gemini/OpenAI/Anthropic — bring your own key |
| **Deep Dive** | RAG conversation loop with query-aware smart snippets and session compression |

---

## Known Limitations

- File ranking is heuristic-based — self-referential files may score incorrectly without `--llm`
- Pattern detection uses keyword matching, not structural analysis
- Token estimation uses `tiktoken` (`cl100k_base`, falling back to `chars // 4` offline when uncached) — accurate for GPT models, approximate for others
- Monorepos with multiple entry points return only the first detected entry point
- Projects embedding a scripting language in C source may show wrong primary language — use `.contextignore` to exclude non-core folders

---

## Requirements

- Python 3.10+
- Windows, macOS, or Linux

---

## Installation

```bash
pip install context-engine-cli
```

### From source

```bash
git clone https://github.com/Sashank006/Context-Engine.git
cd Context-Engine

python -m venv venv
source venv/bin/activate        # Mac/Linux
source venv/Scripts/activate    # Windows

pip install -e .
```

---

## CLI Reference & Usage

Both `context-engine` and `context-pack` share the exact same CLI flags.

### Basic scan (current directory)
```bash
context-engine
context-engine .
```

### Scan a specific path
```bash
context-engine /path/to/repo
context-engine --path /path/to/repo
```

### Clone and scan a GitHub repo
```bash
context-engine --url https://github.com/org/repo
```

### Clean summary — no code snippets
```bash
context-engine --no-snippets
```

### Show only top N key files
```bash
context-engine --top 5
```

### Combine for a tight one-screen summary
```bash
context-engine --no-snippets --top 5
```

### Save output to file (silent — no terminal spam)
```bash
context-engine --output context.md
context-engine --output context.txt
```

### Set custom token budget
```bash
context-engine --budget 4000
```

### Disable default secret redaction (CLI only)
```bash
context-engine --no-redact
```

### Start the read-only MCP server over stdio
```bash
context-engine mcp
```

### LLM-powered file ranking + descriptions (optional)
```bash
export GEMINI_API_KEY=your_key_here
context-engine --llm gemini
```
> Also supports `--llm openai` and `--llm anthropic`

### Deep Dive mode — ask questions about the codebase
```bash
context-engine --llm gemini --deep-dive
```

### Diff-aware context
```bash
context-engine --diff                    # show unstaged changes
context-engine --diff-target HEAD        # diff since last commit
context-engine --diff-target main        # diff against branch
```

### Cache management
```bash
context-engine --clear-cache             # clear cache for current path
```

### Ignore folders with `.contextignore`
```
# ignore specific folders
runtime
contrib

# ignore file patterns
*.generated.ts
*.pb.go
```

---

## Supported Languages

Python, JavaScript, TypeScript, Java, C, C++, C#, Go, Rust, Ruby, PHP, Swift, Kotlin, Lua, Shell, VimScript, Scala, Haskell, Elixir, Dart, R, HTML, CSS and more.
