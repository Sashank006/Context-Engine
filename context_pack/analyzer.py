import sys
from context_pack.scanner import scan_directory
from context_pack.language_detector import detect_languages, get_primary_language
from context_pack.framework_detector import detect_framework
from context_pack.dependency_parser import parse_dependencies
from context_pack.entry_point_detector import detect_entry_point
from context_pack.file_ranker import rank_files
from context_pack.pattern_detector import detect_patterns
from context_pack.context_assembler import assemble_context
from context_pack.llm_validator import get_api_key, validate_ranking
from context_pack.file_describer import generate_descriptions
from context_pack.redactor import redact_secrets


def _log(msg: str, quiet: bool = False):
    stream = sys.stderr if quiet else sys.stdout
    print(msg, file=stream)


def analyze(
    path,
    max_tokens=2000,
    llm_provider=None,
    skip_validation=False,
    no_snippets=False,
    top=None,
    non_interactive: bool = False,
    quiet: bool = False,
    redact: bool = True,
):
    d = {}
    files, dep_files = scan_directory(path, non_interactive=non_interactive, quiet=quiet)

    # handle empty repos
    if not files:
        _log("[Warning] No code files found in this directory.", quiet)
        _log("This may be a docs-only repo, an empty directory, or all files were filtered out.", quiet)
        _log("Tip: Check your .contextignore or try a different path.", quiet)
        return {
            'language': 'Unknown', 'mixed': False, 'secondary': {},
            'framework': 'Unknown', 'dependencies': [], 'entry_point': None,
            'files': [], 'dep_files': dep_files, 'ranked_files': [],
            'patterns': [], 'file_descriptions': {}, 'path': path,
            'context': '=== PROJECT SUMMARY ===\nNo code files found.\n'
        }

    lang_result = get_primary_language(detect_languages(files))
    d['language'] = lang_result['primary']
    d['mixed'] = lang_result['mixed']
    d['secondary'] = lang_result.get('secondary', {})
    d['framework'] = detect_framework(files, dep_files, lang_result['primary'])
    d['dependencies'] = parse_dependencies(dep_files, lang_result['primary'])
    d['entry_point'] = detect_entry_point(files, lang_result['primary'])
    d['files'] = files
    d['dep_files'] = dep_files
    d['ranked_files'] = rank_files(files, d['entry_point'])
    d['path'] = path
    d['patterns'] = detect_patterns(files, dep_files, path)

    # --- LLM VALIDATION (only when not in deep dive mode) ---
    if llm_provider and not skip_validation:
        api_key = get_api_key(llm_provider)
        if api_key:
            d['ranked_files'] = validate_ranking(d['ranked_files'], llm_provider, api_key)
        else:
            _log(f"[Warning] No API key found for {llm_provider}. Set {llm_provider.upper()}_API_KEY env variable. Running without LLM validation.", quiet)

    # --- FILE DESCRIPTIONS ---
    api_key = get_api_key(llm_provider) if llm_provider else None
    # only generate descriptions for top 25 files we actually display
    top_files = d['ranked_files'][:25]
    d['file_descriptions'] = generate_descriptions(top_files, llm_provider, api_key)

    context_text = assemble_context(d, max_tokens=max_tokens, no_snippets=no_snippets, top=top)
    if redact:
        context_text = redact_secrets(context_text)
    d['context'] = context_text
    return d