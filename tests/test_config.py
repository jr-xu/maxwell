"""Tests for TOML config loading and defaults."""

from __future__ import annotations

from pathlib import Path

import pytest

from repo_guard.config import DEFAULT_CHECKLIST, RepoGuardConfig, load_config


def test_load_config_returns_defaults_when_missing(tmp_path: Path) -> None:
    cfg = load_config(tmp_path)
    assert cfg == RepoGuardConfig()
    assert cfg.main_gate.branches == ("main",)
    assert cfg.main_gate.checklist == DEFAULT_CHECKLIST
    assert cfg.code.max_cc == 35


def test_load_config_merges_toml_overrides(tmp_path: Path) -> None:
    (tmp_path / "repo_guard.toml").write_text(
        """
[docs]
allowed_md = ["README.md", "doc/*.md"]
check_links = false

[docs.line_limits]
"README.md" = 40

[code]
source_roots = ["pkg"]
max_cc = 20
forbidden_tokens = ["legacy_api"]

[code.dag]
"pkg.core" = []
"pkg.app" = ["pkg.core"]

[disk]
build_dir = ".out"
dir_budgets = { results = 10.5 }

[main_gate]
branches = ["main", "release"]
protected_files = ["AGENTS.md"]
checklist = "custom checklist"
""",
        encoding="utf-8",
    )
    cfg = load_config(tmp_path)
    assert cfg.docs.allowed_md == ("README.md", "doc/*.md")
    assert cfg.docs.check_links is False
    assert cfg.docs.line_limits == {"README.md": 40}
    assert cfg.code.source_roots == ("pkg",)
    assert cfg.code.max_cc == 20
    assert cfg.code.forbidden_tokens == ("legacy_api",)
    assert cfg.code.dag == {"pkg.core": (), "pkg.app": ("pkg.core",)}
    assert cfg.disk.build_dir == ".out"
    assert cfg.disk.dir_budgets == {"results": 10.5}
    assert cfg.main_gate.branches == ("main", "release")
    assert cfg.main_gate.protected_files == ("AGENTS.md",)
    assert cfg.main_gate.checklist == "custom checklist"


def test_load_config_rejects_invalid_types(tmp_path: Path) -> None:
    (tmp_path / "repo_guard.toml").write_text('[code]\nmax_cc = "bad"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="max_cc"):
        load_config(tmp_path)
