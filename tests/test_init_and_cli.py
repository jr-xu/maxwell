"""Tests for maxwell init, check, prune, and idempotency."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

from maxwell.cli import main


def _init_git(root: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True, capture_output=True)


def test_init_python_repo_and_idempotency(tmp_path: Path, capsys) -> None:
    _init_git(tmp_path)
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")

    assert main(["init", str(tmp_path)]) == 0
    assert (tmp_path / "maxwell.toml").is_file()
    assert (tmp_path / "AGENTS.md").is_file()
    assert (tmp_path / "doc" / "ARCHITECTURE.md").is_file()
    assert (tmp_path / ".git" / "hooks" / "reference-transaction").is_file()

    (tmp_path / "AGENTS.md").write_text("# Custom\n", encoding="utf-8")
    assert main(["init", str(tmp_path), "--no-hook"]) == 0
    assert (tmp_path / "AGENTS.md").read_text(encoding="utf-8") == "# Custom\n"

    assert main(["init", str(tmp_path), "--force", "--no-hook"]) == 0
    assert "Repository Rules" in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")

    capsys.readouterr()
    assert main(["check", str(tmp_path), "--strict", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["warnings"] == 0


def test_init_lang_zh_and_cli_error_exit_codes(tmp_path: Path, capsys) -> None:
    import pytest

    zh_repo = tmp_path / "zh"
    zh_repo.mkdir()
    _init_git(zh_repo)
    assert main(["init", str(zh_repo), "--lang", "zh", "--no-hook"]) == 0
    assert "项目协作规则" in (zh_repo / "AGENTS.md").read_text(encoding="utf-8")
    assert "合入受保护分支前代码原则检查清单" in (zh_repo / "maxwell.toml").read_text(encoding="utf-8")

    with pytest.raises(SystemExit) as exc_ver:
        main(["--version"])
    assert exc_ver.value.code == 0

    with pytest.raises(SystemExit) as exc_help:
        main(["--help"])
    assert exc_help.value.code == 0
    help_out = capsys.readouterr().out
    assert "_hook-evaluate" not in help_out

    # Invalid TOML -> clean exit 2 (no traceback)
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "maxwell.toml").write_text("[oops\n", encoding="utf-8")
    assert main(["check", str(bad)]) == 2
    assert "maxwell: error:" in capsys.readouterr().err

    # Unknown --only -> exit 2
    assert main(["check", str(zh_repo), "--only", "bogus"]) == 2
    assert "maxwell: error:" in capsys.readouterr().err

    # Explicit missing --baseline -> exit 2
    assert main(["check", str(zh_repo), "--baseline", "missing.json"]) == 2
    assert "maxwell: error:" in capsys.readouterr().err

    # install-hook outside git repo -> exit 2
    assert main(["install-hook", str(bad)]) == 2
    assert "maxwell: error:" in capsys.readouterr().err


def test_init_non_python_repo_and_githooks_mode(tmp_path: Path, capsys) -> None:
    _init_git(tmp_path)
    (tmp_path / "index.js").write_text("console.log('hi');\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# JS Demo\n", encoding="utf-8")

    assert main(["init", str(tmp_path), "--hooks-path", "githooks"]) == 0
    assert (tmp_path / ".githooks" / "reference-transaction").is_file()
    hooks_cfg = subprocess.run(
        ["git", "-C", str(tmp_path), "config", "--local", "--get", "core.hooksPath"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert hooks_cfg.stdout.strip() == ".githooks"

    capsys.readouterr()
    assert main(["check", str(tmp_path), "--strict", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    code_gate = next(g for g in payload["gates"] if g["gate"] == "code")
    assert code_gate["skipped"] is True
    assert payload["warnings"] == 0


def test_prune_strict_cleans_ephemeral(tmp_path: Path) -> None:
    (tmp_path / "src" / "__pycache__").mkdir(parents=True)
    (tmp_path / ".pytest_cache").mkdir(parents=True)
    assert main(["prune", str(tmp_path), "--strict"]) == 0
    assert not (tmp_path / "src" / "__pycache__").exists()
    assert not (tmp_path / ".pytest_cache").exists()


def test_init_flat_layout_python_repo(tmp_path: Path, capsys) -> None:
    _init_git(tmp_path)
    (tmp_path / "mypkg").mkdir()
    (tmp_path / "mypkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "mypkg" / "core.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_core.py").write_text("from mypkg import core\nUSE = core\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "flat"\n', encoding="utf-8")
    (tmp_path / "README.md").write_text("# Flat\n", encoding="utf-8")

    assert main(["init", str(tmp_path), "--no-hook"]) == 0
    capsys.readouterr()
    assert main(["check", str(tmp_path), "--strict", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    code_gate = next(g for g in payload["gates"] if g["gate"] == "code")
    assert code_gate["skipped"] is False
    assert code_gate["metrics"]["file_count"] == 2
    assert payload["warnings"] == 0


def test_init_preset_ratchet_and_minimal(tmp_path: Path, capsys) -> None:
    brown = tmp_path / "brown"
    brown.mkdir()
    _init_git(brown)
    (brown / "docs").mkdir()
    (brown / "docs" / "architecture.md").write_text("# Existing arch\n", encoding="utf-8")
    (brown / "PLAN.md").write_text("# Legacy plan\n", encoding="utf-8")
    (brown / "README.md").write_text("# Legacy readme\n", encoding="utf-8")

    assert main(["init", str(brown), "--preset", "ratchet", "--no-hook"]) == 0
    assert (brown / ".maxwell_baseline.json").is_file()
    assert not (brown / "doc" / "ARCHITECTURE.md").exists()
    toml_text = (brown / "maxwell.toml").read_text(encoding="utf-8")
    assert '"docs/architecture.md"' in toml_text
    assert '"docs/architecture.md" = 60' in toml_text
    capsys.readouterr()
    assert main(["check", str(brown), "--strict", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["blocking_warnings"] == 0
    assert payload["baselined_warnings"] >= 1

    mini = tmp_path / "mini"
    mini.mkdir()
    _init_git(mini)
    (mini / "README.md").write_text("# Mini\n", encoding="utf-8")
    assert main(["init", str(mini), "--preset", "minimal", "--no-hook"]) == 0
    capsys.readouterr()
    assert main(["check", str(mini), "--strict", "--json"]) == 0
    mini_payload = json.loads(capsys.readouterr().out)
    code_gate = next(g for g in mini_payload["gates"] if g["gate"] == "code")
    assert code_gate["skipped"] is True
    assert mini_payload["blocking_warnings"] == 0


def test_cli_missing_config_missing_root_and_venv_layout(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "venvrepo"
    repo.mkdir()
    _init_git(repo)
    (repo / "venv" / "lib").mkdir(parents=True)
    (repo / "venv" / "lib" / "pkg.py").write_text("X = 1\n", encoding="utf-8")
    (repo / "README.md").write_text("# No Python\n", encoding="utf-8")

    assert main(["init", str(repo), "--no-hook"]) == 0
    assert 'mode = "off"' in (repo / "maxwell.toml").read_text(encoding="utf-8")

    assert main(["check", str(repo), "--config", "does_not_exist.toml"]) == 2
    assert main(["check", str(tmp_path / "missing_dir"), "--only", "code,disk", "--strict"]) == 2
    assert main(["prune", str(tmp_path / "missing_dir"), "--strict"]) == 2
    assert main(["check", str(repo / "README.md")]) == 2
    assert "maxwell: error:" in capsys.readouterr().err
