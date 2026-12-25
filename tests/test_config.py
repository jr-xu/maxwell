"""Tests for TOML config loading and defaults."""

from __future__ import annotations

from pathlib import Path

import time

import pytest

from maxwell.config import (
    DEFAULT_CHECKLIST,
    CodeConfig,
    CustomCheckConfig,
    DiskConfig,
    MainGateConfig,
    MaxwellConfig,
    load_config,
    match_glob_path,
)


def test_load_config_returns_defaults_when_missing(tmp_path: Path) -> None:
    cfg = load_config(tmp_path)
    assert cfg == MaxwellConfig()
    assert cfg.main_gate.branches == ("main",)
    assert cfg.main_gate.checklist == DEFAULT_CHECKLIST
    assert cfg.code.max_cc == 35


def test_load_config_merges_toml_overrides(tmp_path: Path) -> None:
    (tmp_path / "maxwell.toml").write_text(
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
    (tmp_path / "maxwell.toml").write_text('[code]\nmax_cc = "bad"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="max_cc"):
        load_config(tmp_path)


def test_load_config_new_options_and_validation(tmp_path: Path) -> None:
    (tmp_path / "maxwell.toml").write_text(
        """
[docs]
mode = "warn"
ignore_files = ["docs/legacy/**"]

[code]
mode = "strict"
warn_rules = ["complexity"]
max_file_lines = 400
ignore_files = ["vendor/**"]

[code.rule_ignores]
dead_code = ["legacy/**"]

[disk]
mode = "off"
ignore_large_files = ["assets/*.png"]

[baseline]
file = ".guard-baseline.json"

[[custom_checks]]
name = "smoke"
command = ["python", "-V"]
mode = "warn"
cwd = "."
timeout_sec = 30

[main_gate]
enabled = true
require_checklist = false
allow_agent_ack = false
protected_files_require_tty = true
ack_env_var = "MY_ACK"
""",
        encoding="utf-8",
    )
    cfg = load_config(tmp_path)
    assert cfg.docs.mode == "warn"
    assert cfg.docs.ignore_files == ("docs/legacy/**",)
    assert cfg.code.warn_rules == ("complexity",)
    assert cfg.code.max_file_lines == 400
    assert cfg.code.rule_ignores == {"dead_code": ("legacy/**",)}
    assert cfg.disk.mode == "off" and cfg.disk.enabled is False
    assert cfg.disk.ignore_large_files == ("assets/*.png",)
    assert cfg.baseline.file == ".guard-baseline.json"
    assert len(cfg.custom_checks) == 1 and cfg.custom_checks[0].name == "smoke"
    assert cfg.main_gate.require_checklist is False
    assert cfg.main_gate.allow_agent_ack is False
    assert cfg.main_gate.protected_files_require_tty is True
    assert cfg.main_gate.ack_env_var == "MY_ACK"

    (tmp_path / "maxwell.toml").write_text('[docs]\nmode = "bogus"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="mode"):
        load_config(tmp_path)

    (tmp_path / "maxwell.toml").write_text('[main_gate]\nack_env_var = "BAD-VAR"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="ack_env_var"):
        load_config(tmp_path)


def test_load_config_strict_validation(tmp_path: Path) -> None:
    cases = [
        ('[unknown_section]\na = 1\n', "Unknown config key"),
        ('[code]\nmax_complexity = 10\n', "Unknown config key"),
        ('[main_gate]\nbranches = ["main); echo pwned"]\n', "Invalid branch name"),
        ('[main_gate]\nbranches = ["main*"]\n', "Invalid branch name"),
        ('[main_gate]\nbranches = ["feat..bad"]\n', "Invalid branch name"),
        ('[docs.line_limits]\n"README.md" = true\n', "positive int"),
        ('[disk.dir_budgets]\nresults = true\n', "positive number"),
        ('[code]\nmax_cc = 0\n', "max_cc"),
        ('[code]\nrules = ["nonexistent"]\n', "Unknown rule"),
        ('[code.rule_ignores]\nbogus = ["a/**"]\n', "Unknown rule"),
        ('[disk]\nbuild_limit_mb = -5\n', "build_limit_mb"),
    ]
    for toml_text, pattern in cases:
        (tmp_path / "maxwell.toml").write_text(toml_text, encoding="utf-8")
        with pytest.raises(ValueError, match=pattern):
            load_config(tmp_path)


def test_dataclass_direct_validation() -> None:
    mg = MainGateConfig(branches=("refs/heads/main",), ack_env_var=" MY_ACK ")
    assert mg.branches == ("main",)
    assert mg.ack_env_var == "MY_ACK"

    with pytest.raises(ValueError, match="Invalid branch name"):
        MainGateConfig(branches=("main; bad",))
    with pytest.raises(ValueError, match="must not be empty"):
        MainGateConfig(branches=())
    with pytest.raises(ValueError, match="ack_env_var"):
        MainGateConfig(ack_env_var="BAD-VAR")

    assert CodeConfig(mode="strict").enabled is True
    assert CodeConfig(mode="off").enabled is False
    assert CodeConfig(max_func_lines=0).max_func_lines == 0
    with pytest.raises(ValueError, match="max_cc"):
        CodeConfig(max_cc=0)
    with pytest.raises(ValueError, match="max_func_lines"):
        CodeConfig(max_func_lines=-1)
    with pytest.raises(ValueError, match="max_file_lines"):
        CodeConfig(max_file_lines=-1)

    with pytest.raises(ValueError, match="name"):
        CustomCheckConfig(name="", command=("python",))
    with pytest.raises(ValueError, match="command"):
        CustomCheckConfig(name="ok", command=())
    with pytest.raises(ValueError, match="timeout_sec"):
        CustomCheckConfig(name="ok", command=("python",), timeout_sec=0)
    with pytest.raises(ValueError, match="finite"):
        CustomCheckConfig(name="ok", command=("python",), timeout_sec=float("nan"))
    with pytest.raises(ValueError, match="finite"):
        DiskConfig(build_limit_mb=float("inf"))
    with pytest.raises(ValueError, match="finite"):
        DiskConfig(dir_budgets={"data": float("nan")})


def test_missing_explicit_config_nan_toml_and_glob_perf(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="Config file not found"):
        load_config(tmp_path, tmp_path / "missing.toml")

    for bad_toml in (
        "[disk]\nbuild_limit_mb = nan\n",
        "[disk]\nmax_tracked_file_kb = inf\n",
        "[disk.dir_budgets]\ndata = nan\n",
    ):
        (tmp_path / "maxwell.toml").write_text(bad_toml, encoding="utf-8")
        with pytest.raises(ValueError, match="finite"):
            load_config(tmp_path)

    pat = "/".join(["**"] * 12) + "/end.md"
    path = "/".join(["a"] * 20) + "/miss.md"
    start = time.monotonic()
    assert match_glob_path(path, pat) is False
    assert (time.monotonic() - start) < 1.0
