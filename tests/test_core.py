import pytest
from context_pack.analyzer import analyze
from context_pack.context_assembler import (
    estimate_tokens,
    get_important_file_count,
    get_dynamic_budget,
    build_metadata_block,
    assemble_context,
)
from context_pack.llm_validator import _parse_response


# ─── Integration Test ────────────────────────────────────────────────────────

def test_basic():
    result = analyze(".")
    assert result['language'] == 'Python', f"Expected Python, got {result['language']}"
    assert result['framework'] == 'Typer', f"Expected Typer, got {result['framework']}"
    assert result['entry_point'] != 'Unknown', "Entry point not found"
    assert len(result['dependencies']) > 0, "No dependencies found"
    assert len(result['files']) > 0, "No files found"


# ─── estimate_tokens ─────────────────────────────────────────────────────────

def test_estimate_tokens_basic():
    assert estimate_tokens("abcd") == 1

def test_estimate_tokens_empty():
    assert estimate_tokens("") == 0

def test_estimate_tokens_large():
    text = "a" * 400
    result = estimate_tokens(text)
    assert isinstance(result, int)
    assert result > 0


# ─── get_important_file_count & get_dynamic_budget ───────────────────────────

def test_important_file_count_small_repo():
    # 5 files -> raw_count = max(5, 1) = 5; budget=2000 -> snippet_budget=6400 -> max_supported=3
    assert get_important_file_count(5, max_tokens=2000) == 3

def test_important_file_count_large_budget():
    # 40 files -> raw_count = 10; budget=12000 -> snippet_budget=38400 -> max_supported=19 -> min=10
    assert get_important_file_count(40, max_tokens=12000) == 10

def test_important_file_count_floor_one():
    # Very small budget should never return 0
    assert get_important_file_count(20, max_tokens=500) == 1

def test_dynamic_budget_respects_custom_budget():
    assert get_dynamic_budget(10, 4500) == 4500

def test_dynamic_budget_clamps_default():
    # 5 * 150 = 750 -> clamped up to 2000
    assert get_dynamic_budget(5, 2000) == 2000
    # 20 * 150 = 3000 -> within [2000, 12000]
    assert get_dynamic_budget(20, 2000) == 3000
    # 200 * 150 = 30000 -> clamped down to 12000
    assert get_dynamic_budget(200, 2000) == 12000


# ─── build_metadata_block ────────────────────────────────────────────────────

def test_metadata_stays_within_budget():
    analysis = {
        'language': 'Python',
        'mixed': False,
        'framework': 'Typer',
        'patterns': ['CLI Tool'],
        'entry_point': 'cli.py',
        'files': ['a.py', 'b.py'],
        'dependencies': [{'name': 'typer'}, {'name': 'rich'}],
    }
    budget = 500
    result = build_metadata_block(analysis, budget)
    assert len(result) <= budget

def test_metadata_summarizes_long_deps():
    analysis = {
        'language': 'Python',
        'mixed': False,
        'framework': 'Django',
        'patterns': ['REST API'],
        'entry_point': 'manage.py',
        'files': ['a.py'],
        'dependencies': [{'name': f'dep{i}'} for i in range(50)],
    }
    result = build_metadata_block(analysis, 1000)
    assert '... and 40 more' in result

def test_metadata_contains_key_fields():
    analysis = {
        'language': 'Python',
        'mixed': False,
        'framework': 'Flask',
        'patterns': ['REST API'],
        'entry_point': 'app.py',
        'files': ['app.py'],
        'dependencies': [],
    }
    result = build_metadata_block(analysis, 1000)
    assert 'Python' in result
    assert 'Flask' in result
    assert 'app.py' in result
    assert 'REST API' in result


# ─── assemble_context ────────────────────────────────────────────────────────

def test_assemble_context_respects_token_budget():
    result = analyze(".")
    context = assemble_context(result, max_tokens=2000)
    assert 'Token estimate:' in context
    token_line = [l for l in context.split('\n') if 'Token estimate:' in l][0]
    used = int(token_line.split(':')[1].strip().split('/')[0].strip())
    assert used <= 2000

def test_assemble_context_empty_ranked_files():
    analysis = {
        'language': 'Python',
        'mixed': False,
        'framework': 'None',
        'patterns': ['General Project'],
        'entry_point': 'Unknown',
        'files': ['a.py'],
        'dependencies': [],
        'ranked_files': [],
    }
    context = assemble_context(analysis)
    assert 'No files available to display' in context


def test_assemble_context_packs_more_files_with_higher_budget_when_top_none(tmp_path):
    files = []
    for i in range(40):
        fp = tmp_path / f"mod_{i:02d}.py"
        body = "\n".join([f"def fn_{i}_{j}():\n    return {j}" for j in range(15)])
        fp.write_text(body, encoding="utf-8")
        files.append(str(fp))

    analysis = {
        'language': 'Python',
        'mixed': False,
        'framework': 'None',
        'patterns': ['General Project'],
        'entry_point': files[0],
        'path': str(tmp_path),
        'files': files,
        'dependencies': [],
        'ranked_files': [(fp, 40 - idx) for idx, fp in enumerate(files)],
        'file_descriptions': {},
    }

    ctx_small = assemble_context(analysis, max_tokens=2000, top=None)
    ctx_large = assemble_context(analysis, max_tokens=16000, top=None)
    count_small = sum(1 for line in ctx_small.splitlines() if line.startswith("--- ") and line.endswith(" ---"))
    count_large = sum(1 for line in ctx_large.splitlines() if line.startswith("--- ") and line.endswith(" ---"))

    # Higher budget must pack beyond the old 25-file / 25% cap and stay within budget
    assert count_large > count_small
    assert count_large > 25
    assert estimate_tokens(ctx_small) <= 2000
    assert estimate_tokens(ctx_large) <= 16000

    # Explicit top=N remains a hard cap
    ctx_capped = assemble_context(analysis, max_tokens=16000, top=5)
    count_capped = sum(1 for line in ctx_capped.splitlines() if line.startswith("--- ") and line.endswith(" ---"))
    assert count_capped == 5


# ─── _parse_response (llm_validator) ─────────────────────────────────────────

def test_parse_response_valid():
    ranked_files = [('./a.py', 10), ('./b.py', 5)]
    response = '["./b.py", "./a.py"]'
    result = _parse_response(response, ranked_files)
    assert result[0][0] == './b.py'
    assert result[1][0] == './a.py'

def test_parse_response_invalid_json_fallback():
    ranked_files = [('./a.py', 10), ('./b.py', 5)]
    result = _parse_response("this is not json", ranked_files)
    assert result == ranked_files

def test_parse_response_strips_markdown_fences():
    ranked_files = [('./a.py', 10), ('./b.py', 5)]
    response = '```json\n["./a.py"]\n```'
    result = _parse_response(response, ranked_files)
    assert result[0][0] == './a.py'

def test_parse_response_unknown_files_appended():
    ranked_files = [('./a.py', 10), ('./b.py', 5)]
    response = '["./a.py"]'
    result = _parse_response(response, ranked_files)
    assert result[0][0] == './a.py'
    assert result[1][0] == './b.py'


# ─── analyzer ────────────────────────────────────────────────────────────────

def test_analyze_no_llm():
    result = analyze(".")
    assert 'language' in result
    assert 'ranked_files' in result
    assert 'context' in result

def test_analyze_skip_validation():
    result = analyze(".", llm_provider='gemini', skip_validation=True)
    assert result['language'] == 'Python'
    assert len(result['ranked_files']) > 0

def test_analyze_invalid_path():
    with pytest.raises(Exception):
        analyze("/this/path/does/not/exist")

def test_analyze_returns_context_string():
    result = analyze(".")
    assert isinstance(result['context'], str)
    assert len(result['context']) > 0
    assert 'PROJECT SUMMARY' in result['context']
