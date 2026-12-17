from pathlib import Path

from context_pack import ast_imports
from context_pack.ast_imports import MAX_AST_FILE_BYTES, clear_parser_cache, extract_ast_imports
from context_pack.file_ranker import build_import_graph, build_import_map
from context_pack.mcp_server import get_impact_graph


# ─── Python AST Extraction ───────────────────────────────────────────────────

def test_python_ast_after_40_line_docstring_multiline_and_relative(tmp_path: Path):
    doc_lines = "\n".join([f"Line {i} of module docstring." for i in range(42)])
    py_file = tmp_path / "mod.py"
    py_file.write_text(
        f'"""\n{doc_lines}\n"""\n'
        "import os, sys as system\n"
        "from pkg.sub import (\n"
        "    alpha,\n"
        "    beta as b,\n"
        ")\n"
        "from . import local_helper, other as o\n"
        "from ..shared.db import connect\n",
        encoding="utf-8",
    )

    imports = extract_ast_imports(str(py_file))
    assert imports == [
        "os",
        "sys",
        "pkg.sub",
        ".local_helper",
        ".other",
        "..shared.db",
    ]

    # .pyi stub support
    pyi_file = tmp_path / "mod.pyi"
    pyi_file.write_text("from typing import Any\nfrom .types import Item\n", encoding="utf-8")
    assert extract_ast_imports(str(pyi_file)) == ["typing", ".types"]


# ─── JS / TS / TSX AST Extraction ────────────────────────────────────────────

def test_js_ts_tsx_ast_imports_reexports_and_require(tmp_path: Path):
    header = "\n".join([f"// License line {i}" for i in range(40)])

    js_file = tmp_path / "index.js"
    js_file.write_text(
        f"{header}\n"
        'import x from "./alpha";\n'
        'export { y } from "./reexported";\n'
        'export * from "./star_mod";\n'
        'const r = require("./legacy_cjs");\n'
        'const lazy = import("./lazy_mod");\n'
        'export function localFn() { return 1; }\n',
        encoding="utf-8",
    )
    assert extract_ast_imports(str(js_file)) == [
        "./alpha",
        "./reexported",
        "./star_mod",
        "./legacy_cjs",
        "./lazy_mod",
    ]

    ts_file = tmp_path / "service.ts"
    ts_file.write_text(
        'import type { Config } from "./config";\n'
        'export { Client } from "./client";\n'
        'const helper = require("./helper");\n',
        encoding="utf-8",
    )
    assert extract_ast_imports(str(ts_file)) == ["./config", "./client", "./helper"]

    tsx_file = tmp_path / "view.tsx"
    tsx_file.write_text(
        'import React from "react";\n'
        'import { Button } from "./button";\n'
        'export const View = () => <Button label="ok" />;\n',
        encoding="utf-8",
    )
    assert extract_ast_imports(str(tsx_file)) == ["react", "./button"]

    mts_file = tmp_path / "mod.mts"
    mts_file.write_text('import { m } from "./m";\n', encoding="utf-8")
    assert extract_ast_imports(str(mts_file)) == ["./m"]


# ─── Go AST Extraction ───────────────────────────────────────────────────────

def test_go_ast_single_and_grouped_imports(tmp_path: Path):
    header = "\n".join([f"// Go header {i}" for i in range(38)])
    go_file = tmp_path / "main.go"
    go_file.write_text(
        f"{header}\n"
        "package main\n"
        'import "fmt"\n'
        "import (\n"
        '    "os"\n'
        '    auth "example.com/app/internal/auth"\n'
        '    _ "example.com/app/internal/metrics"\n'
        ")\n",
        encoding="utf-8",
    )
    assert extract_ast_imports(str(go_file)) == [
        "fmt",
        "os",
        "example.com/app/internal/auth",
        "example.com/app/internal/metrics",
    ]


# ─── Rust AST Extraction ─────────────────────────────────────────────────────

def test_rust_ast_use_groups_and_mod_declarations(tmp_path: Path):
    header = "\n".join([f"// Rust header {i}" for i in range(38)])
    rs_file = tmp_path / "lib.rs"
    rs_file.write_text(
        f"{header}\n"
        "use crate::a::{b, c::d, self};\n"
        "use super::utils as u;\n"
        "use self::inner::*;\n"
        "mod external_mod;\n"
        "mod inline_mod {\n"
        "    pub fn inside() {}\n"
        "}\n",
        encoding="utf-8",
    )
    assert extract_ast_imports(str(rs_file)) == [
        "crate::a::b",
        "crate::a::c::d",
        "crate::a",
        "super::utils",
        "self::inner",
        "external_mod",
    ]


# ─── Zero False Edges From Comments, Docstrings & String Literals ────────────

def test_ignores_fake_imports_in_comments_docstrings_and_strings(tmp_path: Path):
    py_file = tmp_path / "clean.py"
    py_file.write_text(
        '"""\n'
        "import fake_docstring_mod\n"
        "from fake_pkg import something\n"
        '"""\n'
        "# import fake_comment_mod\n"
        "# from commented_pkg import x\n"
        'DOC = "import fake_string_mod\\nfrom another_fake import y"\n'
        "import real_dep\n",
        encoding="utf-8",
    )
    assert extract_ast_imports(str(py_file)) == ["real_dep"]

    ts_file = tmp_path / "clean.ts"
    ts_file.write_text(
        '// import fake from "./comment_dep";\n'
        '/* export * from "./block_comment_dep"; require("./block_req"); */\n'
        'const msg = "import x from \'./string_dep\'; require(\'./string_req\')";\n'
        'const tmpl = `import { a } from "./template_dep"`;\n'
        'import { real } from "./real_ts";\n',
        encoding="utf-8",
    )
    assert extract_ast_imports(str(ts_file)) == ["./real_ts"]

    go_file = tmp_path / "clean.go"
    go_file.write_text(
        "package main\n"
        '// import "fake/comment"\n'
        '/* import ( "fake/block" ) */\n'
        'const s = `import "fake/rawstring"`\n'
        'import "real/pkg"\n',
        encoding="utf-8",
    )
    assert extract_ast_imports(str(go_file)) == ["real/pkg"]

    rs_file = tmp_path / "clean.rs"
    rs_file.write_text(
        "// use crate::fake_comment;\n"
        "/* mod fake_block; */\n"
        'const S: &str = "use crate::fake_str; mod fake_str_mod;";\n'
        "use crate::real_mod;\n",
        encoding="utf-8",
    )
    assert extract_ast_imports(str(rs_file)) == ["crate::real_mod"]


# ─── Fallback, Caching, and Byte Cap ─────────────────────────────────────────

def test_fallback_for_non_ast_languages_and_missing_tree_sitter(tmp_path: Path, monkeypatch):
    # Non-AST language (Ruby) uses regex fallback
    rb_helper = tmp_path / "helper.rb"
    rb_helper.write_text("def hi; end\n", encoding="utf-8")
    rb_main = tmp_path / "app.rb"
    rb_main.write_text("require_relative 'helper'\n", encoding="utf-8")

    assert extract_ast_imports(str(rb_main)) is None
    out, inc, counts, _ = build_import_graph([str(rb_main), str(rb_helper)])
    assert str(rb_helper) in out[str(rb_main)]
    assert str(rb_main) in inc[str(rb_helper)]
    assert counts[str(rb_helper)] == 1

    # Simulated unavailable tree-sitter falls back cleanly to regex
    py_a = tmp_path / "target_mod.py"
    py_a.write_text("X = 1\n", encoding="utf-8")
    py_b = tmp_path / "caller_mod.py"
    py_b.write_text("from target_mod import X\n", encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ast_imports, "_load_parser", lambda _: None)
    assert extract_ast_imports("caller_mod.py") is None
    out2, _, counts2, test_only2 = build_import_graph(["target_mod.py", "caller_mod.py"])
    assert "target_mod.py" in out2["caller_mod.py"]
    assert counts2["target_mod.py"] == 1
    assert test_only2["target_mod.py"] is False

    # Backward-compatible build_import_map
    map_counts, map_test_only = build_import_map(["target_mod.py", "caller_mod.py"])
    assert map_counts == counts2
    assert map_test_only == test_only2


def test_oversized_file_skipped_and_parser_cached(tmp_path: Path):
    clear_parser_cache()
    big_py = tmp_path / "huge.py"
    big_py.write_bytes(b"x = 1\n" * ((MAX_AST_FILE_BYTES // 6) + 100))
    assert extract_ast_imports(str(big_py)) is None

    small_py = tmp_path / "small.py"
    small_py.write_text("import os\n", encoding="utf-8")
    assert extract_ast_imports(str(small_py)) == ["os"]
    assert "python" in ast_imports._PARSER_CACHE


# ─── End-to-End build_import_graph & get_impact_graph ────────────────────────

def test_end_to_end_ast_graph_and_impact_graph(tmp_path: Path):
    repo = tmp_path / "poly_repo"
    (repo / "src").mkdir(parents=True)

    header = "\n".join([f"Line {i}" for i in range(40)])
    (repo / "src" / "secret_core.py").write_text("VAL = 42\n", encoding="utf-8")
    (repo / "src" / "decoy.py").write_text("VAL = 0\n", encoding="utf-8")
    (repo / "src" / "consumer.py").write_text(
        f'"""\n{header}\nfrom src.decoy import VAL\n"""\n'
        "# import decoy\n"
        "from src.secret_core import (\n"
        "    VAL,\n"
        ")\n",
        encoding="utf-8",
    )
    (repo / "src" / "entry.py").write_text(
        "from . import consumer\n",
        encoding="utf-8",
    )

    impact = get_impact_graph(str(repo), target_file="src/secret_core.py", depth=2)
    caller_paths = [c["path"] for c in impact["callers"]]
    assert caller_paths == ["src/consumer.py", "src/entry.py"]
    assert impact["blast_radius"] == 2

    # Decoy was only mentioned in docstring/comment -> 0 callers
    decoy_impact = get_impact_graph(str(repo), target_file="src/decoy.py", depth=2)
    assert decoy_impact["callers"] == []
    assert decoy_impact["blast_radius"] == 0


def test_end_to_end_ast_graph_for_rust_and_go(tmp_path: Path):
    rust_repo = tmp_path / "rust_repo"
    (rust_repo / "src").mkdir(parents=True)
    auth_rs = rust_repo / "src" / "auth.rs"
    auth_rs.write_text("pub struct Claims; pub fn verify() {}\n", encoding="utf-8")
    cfg_rs = rust_repo / "src" / "cfg.rs"
    cfg_rs.write_text("pub const PORT: u16 = 8080;\n", encoding="utf-8")
    main_rs = rust_repo / "src" / "main.rs"
    main_rs.write_text(
        "mod cfg;\n"
        "use crate::auth::{Claims, verify};\n"
        "fn main() {}\n",
        encoding="utf-8",
    )

    out_rs, inc_rs, counts_rs, _ = build_import_graph([str(auth_rs), str(cfg_rs), str(main_rs)])
    assert str(auth_rs) in out_rs[str(main_rs)]
    assert str(cfg_rs) in out_rs[str(main_rs)]
    assert counts_rs[str(auth_rs)] == 1  # deduplicated per calling file
    assert str(main_rs) in inc_rs[str(auth_rs)]

    go_repo = tmp_path / "go_repo"
    (go_repo / "internal" / "store").mkdir(parents=True)
    store_go = go_repo / "internal" / "store" / "store.go"
    store_go.write_text("package store\n", encoding="utf-8")
    main_go = go_repo / "main.go"
    main_go.write_text(
        "package main\n"
        "import (\n"
        '    "fmt"\n'
        '    "example.com/go_repo/internal/store"\n'
        ")\n",
        encoding="utf-8",
    )
    out_go, inc_go, _, _ = build_import_graph([str(store_go), str(main_go)])
    assert str(store_go) in out_go[str(main_go)]
    assert str(main_go) in inc_go[str(store_go)]
