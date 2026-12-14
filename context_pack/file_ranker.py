import os
import re

from context_pack.ast_imports import AST_SUPPORTED_EXTENSIONS, extract_ast_imports

IMPORTANCE_SCORES = {
    'main': 30,
    'app': 25,
    'core': 25,
    'api': 20,
    'server': 20,
    'index': 20,
    'cli': 15,
    'config': 15,
    'settings': 15,
    'routes': 15,
    'models': 15,
    'database': 15,
    'db': 15,
    'auth': 10,
    'utils': 5,
    'helpers': 5,
    'constants': 5,
    'test': -20,
    'tests': -20,
    'spec': -15,
    'mock': -15,
    'fixture': -10,
    'migrations': -10,
    'seed': -10,
}

CONTENT_SIGNALS = {
    'route': 8,
    'router': 8,
    'app.get': 8,
    'app.post': 8,
    'model': 6,
    'schema': 6,
    'if __name__': 10,
    'app.run': 10,
    'listen': 7,
}

UTILITY_KEYWORDS = ['utils', 'helpers', 'constants', 'colors', 'types', 'enums']
TEST_KEYWORDS = ['test', 'tests', 'spec', 'mock']

# import patterns per language
IMPORT_PATTERNS = {
    '.py': [
        r'from\s+([\w.]+)\s+import',
        r'^import\s+([\w.]+)',
    ],
    '.pyi': [
        r'from\s+([\w.]+)\s+import',
        r'^import\s+([\w.]+)',
    ],
    '.js': [
        r"require\(['\"](\.[^'\"]+)['\"]\)",
        r"from\s+['\"](\.[^'\"]+)['\"]",
        r"import\s+['\"](\.[^'\"]+)['\"]",
    ],
    '.ts': [
        r"require\(['\"](\.[^'\"]+)['\"]\)",
        r"from\s+['\"](\.[^'\"]+)['\"]",
        r"import\s+['\"](\.[^'\"]+)['\"]",
    ],
    '.mts': [
        r"require\(['\"](\.[^'\"]+)['\"]\)",
        r"from\s+['\"](\.[^'\"]+)['\"]",
        r"import\s+['\"](\.[^'\"]+)['\"]",
    ],
    '.cts': [
        r"require\(['\"](\.[^'\"]+)['\"]\)",
        r"from\s+['\"](\.[^'\"]+)['\"]",
        r"import\s+['\"](\.[^'\"]+)['\"]",
    ],
    '.jsx': [
        r"from\s+['\"](\.[^'\"]+)['\"]",
    ],
    '.tsx': [
        r"from\s+['\"](\.[^'\"]+)['\"]",
    ],
    '.mjs': [
        r"from\s+['\"](\.[^'\"]+)['\"]",
        r"import\s+['\"](\.[^'\"]+)['\"]",
    ],
    '.c': [
        r'#include\s+"([^"]+)"',
    ],
    '.cpp': [
        r'#include\s+"([^"]+)"',
    ],
    '.cc': [
        r'#include\s+"([^"]+)"',
    ],
    '.h': [
        r'#include\s+"([^"]+)"',
    ],
    '.hpp': [
        r'#include\s+"([^"]+)"',
    ],
    '.go': [
        r'"([\w./]+)"',
    ],
    '.java': [
        r'import\s+([\w.]+)',
    ],
    '.kt': [
        r'import\s+([\w.]+)',
    ],
    '.swift': [
        r'import\s+(\w+)',
    ],
    '.cs': [
        r'using\s+([\w.]+)',
    ],
    '.rs': [
        r'use\s+([\w:]+)',
        r'mod\s+(\w+)',
    ],
    '.rb': [
        r"require\s+['\"](\.[^'\"]+)['\"]",
        r"require_relative\s+['\"]([^'\"]+)['\"]",
    ],
}


def extract_imports(line, patterns):
    """Extract imported module/file names from a line using given patterns."""
    imports = []
    for pattern in patterns:
        matches = re.findall(pattern, line)
        imports.extend(matches)
    return imports


def _resolve_import_basenames(imp: str, ext: str) -> list[str]:
    """Normalize an import target string into candidate file basenames."""
    if not imp:
        return []

    if ext in ('.py', '.pyi', '.java', '.kt', '.cs') and '/' not in imp and '\\' not in imp:
        parts = [p for p in imp.split('.') if p]
        return [parts[-1].lower()] if parts else []

    if ext == '.rs':
        if '::' in imp:
            parts = [p for p in imp.split('::') if p and p != '*']
            if not parts or parts[0].lower() in ('std', 'core', 'alloc'):
                return []
            filtered = [p for p in parts if p not in ('crate', 'self', 'super')]
            if not filtered:
                return []
            candidates = [filtered[-1].lower()]
            if len(filtered) >= 2 and filtered[-2].lower() not in candidates:
                candidates.append(filtered[-2].lower())
            return candidates
        return [imp.strip().lower()]

    cleaned = imp.rstrip('/\\')
    imp_base = os.path.splitext(os.path.basename(cleaned))[0].lower().lstrip('./')
    return [imp_base] if imp_base else []


def _extract_file_imports(fp: str, ext: str) -> list[str]:
    """Extract raw import strings for a file, preferring AST for supported languages."""
    if ext in AST_SUPPORTED_EXTENSIONS:
        ast_imports = extract_ast_imports(fp)
        if ast_imports is not None:
            return ast_imports

    patterns = IMPORT_PATTERNS.get(ext, [])
    if not patterns:
        return []

    raw_imports: list[str] = []
    try:
        with open(fp, encoding='utf-8') as f:
            lines = f.readlines()[:30]
        for line in lines:
            raw_imports.extend(extract_imports(line.strip(), patterns))
    except (OSError, UnicodeDecodeError):
        return []
    return raw_imports


def build_import_graph(file_paths):
    """
    Build directed import graph across files alongside import counts and test-only flags.
    Returns (outgoing_edges, incoming_edges, import_counts, test_only).
    """
    outgoing_sets = {fp: set() for fp in file_paths}
    incoming_sets = {fp: set() for fp in file_paths}
    import_counts = {fp: 0 for fp in file_paths}
    test_only = {fp: True for fp in file_paths}

    # build basename lookup for fast matching
    basename_map = {}
    for fp in file_paths:
        base = os.path.splitext(os.path.basename(fp))[0].lower()
        if base not in basename_map:
            basename_map[base] = []
        basename_map[base].append(fp)

    for fp in file_paths:
        ext = os.path.splitext(fp)[1].lower()
        if ext not in AST_SUPPORTED_EXTENSIONS and ext not in IMPORT_PATTERNS:
            continue

        is_test_file = any(kw in fp.lower() for kw in TEST_KEYWORDS)
        imports = _extract_file_imports(fp, ext)

        for imp in imports:
            for imp_base in _resolve_import_basenames(imp, ext):
                if imp_base not in basename_map:
                    continue
                for target_fp in basename_map[imp_base]:
                    if target_fp == fp or target_fp in outgoing_sets[fp]:
                        continue  # skip self-imports and duplicate edges from same file
                    outgoing_sets[fp].add(target_fp)
                    incoming_sets[target_fp].add(fp)
                    filename = os.path.basename(target_fp).lower()
                    if any(kw in filename for kw in UTILITY_KEYWORDS):
                        import_counts[target_fp] = min(import_counts[target_fp] + 1, 2)
                    else:
                        import_counts[target_fp] += 1
                    if not is_test_file:
                        test_only[target_fp] = False

    outgoing_edges = {fp: sorted(targets) for fp, targets in outgoing_sets.items()}
    incoming_edges = {fp: sorted(sources) for fp, sources in incoming_sets.items()}
    return outgoing_edges, incoming_edges, import_counts, test_only


def build_import_map(file_paths):
    _, _, import_counts, test_only = build_import_graph(file_paths)
    return import_counts, test_only


def get_usage_multiplier(import_count, is_test_only):
    if is_test_only:
        base = 0.7
    elif import_count == 0:
        base = 0.5
    elif import_count <= 2:
        base = 1.0
    elif import_count <= 5:
        base = 1.3
    else:
        base = 1.5
    return base


def score_file(fp, entry_point, import_count, is_test_only):
    score = 0
    filename = os.path.basename(fp).lower()
    is_entry = os.path.abspath(fp) == os.path.abspath(entry_point)

    # name scoring
    for keyword, points in IMPORTANCE_SCORES.items():
        if keyword in filename:
            score += points

    # entry point bonus
    if is_entry:
        score += 40

    # depth penalty
    depth = fp.replace('\\', '/').count('/')
    score -= depth * 3

    # content scoring
    try:
        with open(fp, encoding='utf-8') as f:
            lines = f.readlines()
        sample = lines[:50] + lines[-20:]
        content = ''.join(sample).lower()
        for signal, points in CONTENT_SIGNALS.items():
            if signal in content:
                score += points
    except (OSError, UnicodeDecodeError):
        pass

    # usage multiplier — entry point always gets at least 1.0
    multiplier = get_usage_multiplier(import_count, is_test_only)
    if is_entry:
        multiplier = max(multiplier, 1.0)

    score = score * multiplier
    return score


def rank_files(file_paths, entry_point):
    import_counts, test_only = build_import_map(file_paths)
    scored = []
    for fp in file_paths:
        score = score_file(
            fp,
            entry_point,
            import_counts.get(fp, 0),
            test_only.get(fp, True)
        )
        scored.append((fp, round(score)))
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored