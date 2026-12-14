import os

MAX_AST_FILE_BYTES = 256 * 1024  # 256 KB safety cap for minified/generated files

EXT_TO_AST_LANG = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
    ".rs": "rust",
}

AST_SUPPORTED_EXTENSIONS = frozenset(EXT_TO_AST_LANG.keys())

_PARSER_CACHE: dict[str, object | None] = {}


def _load_parser(lang_name: str):
    """Lazy-initialize and cache a tree-sitter Parser for lang_name; returns None if unavailable."""
    if lang_name in _PARSER_CACHE:
        return _PARSER_CACHE[lang_name]

    try:
        from tree_sitter import Language, Parser

        if lang_name == "python":
            import tree_sitter_python as tspython
            lang = Language(tspython.language())
        elif lang_name == "javascript":
            import tree_sitter_javascript as tsjs
            lang = Language(tsjs.language())
        elif lang_name == "typescript":
            import tree_sitter_typescript as tsts
            lang = Language(tsts.language_typescript())
        elif lang_name == "tsx":
            import tree_sitter_typescript as tsts
            lang = Language(tsts.language_tsx())
        elif lang_name == "go":
            import tree_sitter_go as tsgo
            lang = Language(tsgo.language())
        elif lang_name == "rust":
            import tree_sitter_rust as tsrust
            lang = Language(tsrust.language())
        else:
            _PARSER_CACHE[lang_name] = None
            return None

        parser = Parser(lang)
        _PARSER_CACHE[lang_name] = parser
        return parser
    except (ImportError, OSError, ValueError, AttributeError):
        _PARSER_CACHE[lang_name] = None
        return None


def clear_parser_cache():
    """Clear cached tree-sitter Parser instances (primarily for testing)."""
    _PARSER_CACHE.clear()


def _node_text(node, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _strip_quotes(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'", "`"):
        return text[1:-1]
    return text


def _iter_tree(root):
    """Iterative depth-first traversal over AST nodes."""
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        children = node.children
        if children:
            stack.extend(reversed(children))


def _extract_python_imports(root, source: bytes) -> list[str]:
    imports: list[str] = []

    for node in _iter_tree(root):
        if node.type == "import_statement":
            for child in node.children_by_field_name("name"):
                if child.type == "dotted_name":
                    imports.append(_node_text(child, source))
                elif child.type == "aliased_import":
                    target = child.child_by_field_name("name")
                    if target is not None:
                        imports.append(_node_text(target, source))

        elif node.type == "import_from_statement":
            mod_node = node.child_by_field_name("module_name")
            if mod_node is None:
                continue

            if mod_node.type == "dotted_name":
                imports.append(_node_text(mod_node, source))
            elif mod_node.type == "relative_import":
                has_dotted = any(c.type == "dotted_name" for c in mod_node.children)
                mod_text = _node_text(mod_node, source).strip()
                if has_dotted:
                    imports.append(mod_text)
                else:
                    # `from . import a, b` -> resolve `.a`, `.b`
                    prefix = mod_text
                    names = node.children_by_field_name("name")
                    if names:
                        for name_node in names:
                            if name_node.type == "dotted_name":
                                imports.append(f"{prefix}{_node_text(name_node, source)}")
                            elif name_node.type == "aliased_import":
                                target = name_node.child_by_field_name("name")
                                if target is not None:
                                    imports.append(f"{prefix}{_node_text(target, source)}")
                    else:
                        imports.append(prefix)

    return imports


def _extract_js_ts_string(node, source: bytes) -> str | None:
    if node is None:
        return None
    if node.type == "string":
        return _strip_quotes(_node_text(node, source))
    if node.type == "template_string":
        # Only extract static template literals without `${...}` substitutions
        if not any(c.type == "template_substitution" for c in node.children):
            return _strip_quotes(_node_text(node, source))
    return None


def _extract_js_ts_imports(root, source: bytes) -> list[str]:
    imports: list[str] = []

    for node in _iter_tree(root):
        if node.type in ("import_statement", "export_statement"):
            src_node = node.child_by_field_name("source")
            val = _extract_js_ts_string(src_node, source)
            if val:
                imports.append(val)

        elif node.type == "call_expression":
            func_node = node.child_by_field_name("function")
            args_node = node.child_by_field_name("arguments")
            if func_node is None or args_node is None:
                continue
            is_import_call = (
                func_node.type == "import"
                or (func_node.type == "identifier" and _node_text(func_node, source) == "require")
            )
            if not is_import_call:
                continue
            named_args = args_node.named_children
            if named_args:
                val = _extract_js_ts_string(named_args[0], source)
                if val:
                    imports.append(val)

    return imports


def _extract_go_imports(root, source: bytes) -> list[str]:
    imports: list[str] = []

    for node in _iter_tree(root):
        if node.type == "import_spec":
            path_node = node.child_by_field_name("path")
            if path_node is not None:
                val = _strip_quotes(_node_text(path_node, source))
                if val:
                    imports.append(val)

    return imports


def _expand_rust_use(node, source: bytes, prefix: str = "") -> list[str]:
    ntype = node.type

    if ntype == "identifier":
        name = _node_text(node, source)
        return [f"{prefix}::{name}" if prefix else name]

    if ntype in ("self", "super", "crate"):
        seg = _node_text(node, source)
        if ntype == "self" and prefix:
            return [prefix]
        return [f"{prefix}::{seg}" if prefix else seg]

    if ntype == "scoped_identifier":
        path_text = _node_text(node, source)
        return [f"{prefix}::{path_text}" if prefix else path_text]

    if ntype == "use_as_clause":
        target = node.child_by_field_name("path")
        if target is not None:
            return _expand_rust_use(target, source, prefix)
        return []

    if ntype == "use_wildcard":
        for child in node.named_children:
            return _expand_rust_use(child, source, prefix)
        return [prefix] if prefix else []

    if ntype == "scoped_use_list":
        path_node = node.child_by_field_name("path")
        list_node = node.child_by_field_name("list")
        sub_prefix = _node_text(path_node, source) if path_node is not None else ""
        full_prefix = f"{prefix}::{sub_prefix}" if (prefix and sub_prefix) else (prefix or sub_prefix)
        if list_node is None:
            return [full_prefix] if full_prefix else []
        return _expand_rust_use(list_node, source, full_prefix)

    if ntype == "use_list":
        results: list[str] = []
        for child in node.named_children:
            results.extend(_expand_rust_use(child, source, prefix))
        return results

    return []


def _extract_rust_imports(root, source: bytes) -> list[str]:
    imports: list[str] = []

    for node in _iter_tree(root):
        if node.type == "use_declaration":
            arg = node.child_by_field_name("argument")
            if arg is not None:
                imports.extend(_expand_rust_use(arg, source))
        elif node.type == "mod_item":
            # Only external module declarations (`mod foo;`), not inline `mod foo { ... }`
            if node.child_by_field_name("body") is None:
                name_node = node.child_by_field_name("name")
                if name_node is not None:
                    imports.append(_node_text(name_node, source))

    return imports


def extract_ast_imports(file_path: str) -> list[str] | None:
    """
    Parse file_path with tree-sitter and return extracted import targets,
    or None if the extension is unsupported, grammar is unavailable,
    the file exceeds MAX_AST_FILE_BYTES, or reading fails.
    """
    ext = os.path.splitext(file_path)[1].lower()
    lang_name = EXT_TO_AST_LANG.get(ext)
    if lang_name is None:
        return None

    parser = _load_parser(lang_name)
    if parser is None:
        return None

    try:
        if os.path.getsize(file_path) > MAX_AST_FILE_BYTES:
            return None
        with open(file_path, "rb") as f:
            source = f.read(MAX_AST_FILE_BYTES + 1)
        if len(source) > MAX_AST_FILE_BYTES:
            return None
    except OSError:
        return None

    tree = parser.parse(source)
    root = tree.root_node

    if lang_name == "python":
        return _extract_python_imports(root, source)
    if lang_name in ("javascript", "typescript", "tsx"):
        return _extract_js_ts_imports(root, source)
    if lang_name == "go":
        return _extract_go_imports(root, source)
    if lang_name == "rust":
        return _extract_rust_imports(root, source)
    return None
