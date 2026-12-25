"""Tests for Python AST code_gate including non-Python auto-skip and dead_code."""

from __future__ import annotations

from pathlib import Path

from repo_guard.code_gate import check_code
from repo_guard.config import CodeConfig


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def test_non_python_repo_auto_skips(tmp_path: Path) -> None:
    _write(tmp_path, "src/index.js", "export const x = 1;\n")
    res = check_code(tmp_path, CodeConfig())
    assert res["skipped"] is True
    assert res["warnings"] == 0
    assert res["metrics"]["file_count"] == 0


def test_dag_package_and_module_rules(tmp_path: Path) -> None:
    _write(tmp_path, "src/core/__init__.py", "")
    _write(tmp_path, "src/core/bad.py", "import app\nUSE = app\n")
    _write(tmp_path, "src/app/__init__.py", "")
    _write(tmp_path, "src/app/a.py", "from . import b\nUSE = b\n")
    _write(tmp_path, "src/app/b.py", "from . import a\nUSE = a\n")
    cfg = CodeConfig(
        rules=("dag", "cycles"),
        dag={"core": (), "app": ("core",), "app.a": ()},
    )
    res = check_code(tmp_path, cfg)
    pairs = {(v["source"], v["target"]) for v in res["metrics"]["dag_violations"]}
    assert pairs == {("core", "app"), ("app.a", "app.b")}
    assert res["metrics"]["module_cycles"] == [["app.a", "app.b"]]
    assert res["warnings"] == 3


def test_tokens_duplicates_and_complexity(tmp_path: Path) -> None:
    branches = "\n".join(f"    if x == {i}:\n        return {i}" for i in range(5))
    _write(tmp_path, "src/a.py", f"OLD = 'legacy_fn'\ndef _dup(): pass\ndef big(x):\n{branches}\n    return -1\n")
    _write(tmp_path, "src/b.py", "def _dup(): pass\n")
    cfg = CodeConfig(
        rules=("tokens", "duplicates", "complexity"),
        forbidden_tokens=("legacy_fn",),
        duplicate_helpers=("_dup",),
        max_cc=4,
        max_func_lines=4,
    )
    res = check_code(tmp_path, cfg)
    assert len(res["metrics"]["forbidden_tokens"]) == 1
    assert res["metrics"]["duplicate_helpers"] == {"_dup": ["src/a.py", "src/b.py"]}
    assert res["metrics"]["high_complexity"][0]["function"] == "big"
    assert res["metrics"]["long_functions"][0]["function"] == "big"
    assert res["warnings"] == 3


def test_dead_code_imports_and_private_functions(tmp_path: Path) -> None:
    _write(tmp_path, "src/pkg/__init__.py", "from .types_mod import Pub\n")
    _write(
        tmp_path,
        "src/pkg/types_mod.py",
        "class Pub: pass\nclass Fwd: pass\nclass CastT: pass\nclass UnusedTC: pass\n",
    )
    _write(
        tmp_path,
        "src/pkg/mod.py",
        (
            "from __future__ import annotations\n"
            "import json\n"
            "from typing import TYPE_CHECKING, cast\n"
            "from pkg.types_mod import Pub as Pub\n"
            "from pkg.types_mod import Fwd, CastT\n"
            "if TYPE_CHECKING:\n"
            "    from pkg.types_mod import UnusedTC\n"
            "try:\n"
            "    import optional_dep\n"
            "except ImportError:\n"
            "    pass\n"
            "def _dead():\n"
            "    return 1\n"
            "def _dead_rec(n):\n"
            "    return 0 if n <= 0 else _dead_rec(n - 1)\n"
            "def _shared():\n"
            "    return 2\n"
            "def _local():\n"
            "    return 3\n"
            "def __dunder__():\n"
            "    return 4\n"
            "def entry(x: object) -> 'Fwd':\n"
            "    import math\n"
            "    _local()\n"
            "    return cast('CastT', x)\n"
        ),
    )
    _write(tmp_path, "tests/test_pkg.py", "from pkg.mod import _shared\nUSE = _shared\n")
    res = check_code(tmp_path, CodeConfig(rules=("dead_code",)))
    unused_imp = {(i["file"], i["name"]) for i in res["metrics"]["unused_imports"]}
    unused_priv = {(i["file"], i["function"]) for i in res["metrics"]["unused_private_functions"]}
    assert unused_imp == {
        ("src/pkg/mod.py", "json"),
        ("src/pkg/mod.py", "UnusedTC"),
        ("src/pkg/mod.py", "math"),
    }
    assert unused_priv == {
        ("src/pkg/mod.py", "_dead"),
        ("src/pkg/mod.py", "_dead_rec"),
    }
    assert res["warnings"] == 5


def test_warn_rules_ignores_and_max_file_lines(tmp_path: Path) -> None:
    _write(tmp_path, "src/vendor/big.py", "import os\n" + "X = 1\n" * 20)
    _write(tmp_path, "src/legacy/unused.py", "import json\n")
    _write(tmp_path, "src/app/main.py", "import sys\n" + "Y = 1\n" * 12)
    cfg = CodeConfig(
        mode="strict",
        warn_rules=("file_lines",),
        max_file_lines=10,
        ignore_files=("src/vendor/**",),
        rule_ignores={"dead_code": ("src/legacy/**",)},
    )
    res = check_code(tmp_path, cfg)
    by_rule = {(c["rule"], c["blocking"], c["fingerprint"]) for c in res["checks"]}
    assert by_rule == {
        ("dead_code", True, "code|dead_code|import|src/app/main.py|sys"),
        ("file_lines", False, "code|file_lines|src/app/main.py"),
    }
    assert res["warnings"] == 2
    assert res["blocking_warnings"] == 1


def test_syntax_error_and_duplicate_rule_ignores(tmp_path: Path) -> None:
    _write(tmp_path, "src/broken.py", "def oops(:\n    pass\n")
    _write(tmp_path, "src/a.py", "def _dup(): pass\nUSE = _dup\n")
    _write(tmp_path, "src/legacy/b.py", "def _dup(): pass\nUSE = _dup\n")
    cfg = CodeConfig(
        duplicate_helpers=("_dup",),
        rule_ignores={"duplicates": ("src/legacy/**",)},
    )
    res = check_code(tmp_path, cfg)
    assert res["metrics"]["duplicate_helpers"] == {}
    assert [(c["rule"], c["target"]) for c in res["checks"]] == [("syntax_error", "src/broken.py:1")]
    assert res["blocking_warnings"] == 1
