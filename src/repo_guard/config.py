"""Configuration model and TOML loader for repo-guard."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import tomllib
from typing import Any


CONFIG_FILENAME = "repo_guard.toml"

DEFAULT_CHECKLIST = """========================================
   合入受保护分支前代码原则检查清单
========================================
1. 目标与边界先行
  [ ] 已明确验收标准（预期行为与边界条件）
  [ ] 所有 Diff 均直接服务于当前目标，无顺手重构或夹带变更
  [ ] 改动范围已收敛至最小，未波及无关模块或接口

2. 克制抽象，拒绝冗余
  [ ] 未为假设的未来需求提前预留配置、钩子或扩展接口
  [ ] 未引入非必要的类、中间层、设计模式或外部依赖
  [ ] 无死代码、未使用变量及无语义价值的单次包装函数

3. 根因修复，拒绝特判补丁
  [ ] 修复针对底层逻辑或业务规则的根因，而非表层绕过
  [ ] 无针对特定测试输入、特定 ID 或单个用例的硬编码特判
  [ ] 测试用例覆盖了“这一类问题”的边界条件
========================================"""

DEFAULT_ALLOWED_MD = (
    "AGENTS.md",
    "README.md",
    "doc/*.md",
    "doc/prd/*.md",
    "doc/evidence/README.md",
    "doc/evidence/*/*.md",
)

DEFAULT_DOCS_SKIP = (
    "__pycache__",
    ".git",
    ".venv",
    ".build",
    ".pytest_cache",
    ".tmp",
    "node_modules",
    "dist",
    "build",
    "data",
    "results",
    "logs",
    "manifests",
)

DEFAULT_CODE_RULES = (
    "dag",
    "cycles",
    "tokens",
    "duplicates",
    "complexity",
    "dead_code",
)

DEFAULT_CODE_SKIP = (
    "__pycache__",
    ".git",
    ".venv",
    ".build",
    "node_modules",
    "dist",
    "build",
)


@dataclass(frozen=True)
class DocsConfig:
    enabled: bool = True
    allowed_md: tuple[str, ...] = DEFAULT_ALLOWED_MD
    line_limits: dict[str, int] = field(
        default_factory=lambda: {
            "AGENTS.md": 55,
            "README.md": 80,
            "doc/ARCHITECTURE.md": 60,
        }
    )
    check_links: bool = True
    check_local_paths: bool = True
    ignore_gitignored: bool = True
    path_scan_extra: tuple[str, ...] = ()
    skip_dirs: tuple[str, ...] = DEFAULT_DOCS_SKIP


@dataclass(frozen=True)
class CodeConfig:
    enabled: bool = True
    source_roots: tuple[str, ...] = ("src",)
    extra_reference_roots: tuple[str, ...] = ("tests", "scripts")
    rules: tuple[str, ...] = DEFAULT_CODE_RULES
    max_cc: int = 35
    max_func_lines: int = 120
    forbidden_tokens: tuple[str, ...] = ()
    duplicate_helpers: tuple[str, ...] = ()
    dag: dict[str, tuple[str, ...]] = field(default_factory=dict)
    skip_dirs: tuple[str, ...] = DEFAULT_CODE_SKIP


@dataclass(frozen=True)
class DiskConfig:
    enabled: bool = True
    build_dir: str = ".build"
    allowed_build_entries: tuple[str, ...] = (
        "pytest-cache",
        "pytest-temp",
        "acceptance-data",
    )
    build_limit_mb: float = 1024.0
    dir_budgets: dict[str, float] = field(default_factory=dict)
    pycache_roots: tuple[str, ...] = ("src", "tests", "scripts")
    ephemeral_root_dirs: tuple[str, ...] = (".pytest_cache", ".tmp")
    check_git_garbage: bool = True
    max_tracked_file_kb: float = 1024.0


@dataclass(frozen=True)
class MainGateConfig:
    branches: tuple[str, ...] = ("main",)
    protected_files: tuple[str, ...] = (
        "AGENTS.md",
        "doc/ARCHITECTURE.md",
        "pyproject.toml",
        "repo_guard.toml",
    )
    checklist: str = DEFAULT_CHECKLIST


@dataclass(frozen=True)
class RepoGuardConfig:
    docs: DocsConfig = field(default_factory=DocsConfig)
    code: CodeConfig = field(default_factory=CodeConfig)
    disk: DiskConfig = field(default_factory=DiskConfig)
    main_gate: MainGateConfig = field(default_factory=MainGateConfig)


def _str_tuple(raw: dict[str, Any], key: str, default: tuple[str, ...]) -> tuple[str, ...]:
    if key not in raw:
        return default
    value = raw[key]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"Expected list[str] for '{key}'")
    return tuple(value)


def _bool_val(raw: dict[str, Any], key: str, default: bool) -> bool:
    if key not in raw:
        return default
    value = raw[key]
    if not isinstance(value, bool):
        raise ValueError(f"Expected bool for '{key}'")
    return value


def _int_val(raw: dict[str, Any], key: str, default: int) -> int:
    if key not in raw:
        return default
    value = raw[key]
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"Expected int for '{key}'")
    return value


def _float_val(raw: dict[str, Any], key: str, default: float) -> float:
    if key not in raw:
        return default
    value = raw[key]
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"Expected number for '{key}'")
    return float(value)


def _str_val(raw: dict[str, Any], key: str, default: str) -> str:
    if key not in raw:
        return default
    value = raw[key]
    if not isinstance(value, str):
        raise ValueError(f"Expected str for '{key}'")
    return value


def _parse_docs(section: dict[str, Any]) -> DocsConfig:
    base = DocsConfig()
    limits = base.line_limits
    if "line_limits" in section:
        raw_limits = section["line_limits"]
        if not isinstance(raw_limits, dict):
            raise ValueError("Expected table for 'docs.line_limits'")
        limits = {str(k): int(v) for k, v in raw_limits.items()}
    return DocsConfig(
        enabled=_bool_val(section, "enabled", base.enabled),
        allowed_md=_str_tuple(section, "allowed_md", base.allowed_md),
        line_limits=limits,
        check_links=_bool_val(section, "check_links", base.check_links),
        check_local_paths=_bool_val(section, "check_local_paths", base.check_local_paths),
        ignore_gitignored=_bool_val(section, "ignore_gitignored", base.ignore_gitignored),
        path_scan_extra=_str_tuple(section, "path_scan_extra", base.path_scan_extra),
        skip_dirs=_str_tuple(section, "skip_dirs", base.skip_dirs),
    )


def _parse_code(section: dict[str, Any]) -> CodeConfig:
    base = CodeConfig()
    dag = base.dag
    if "dag" in section:
        raw_dag = section["dag"]
        if not isinstance(raw_dag, dict):
            raise ValueError("Expected table for 'code.dag'")
        dag = {
            str(k): _str_tuple(raw_dag, str(k), ())
            for k in raw_dag
        }
    return CodeConfig(
        enabled=_bool_val(section, "enabled", base.enabled),
        source_roots=_str_tuple(section, "source_roots", base.source_roots),
        extra_reference_roots=_str_tuple(
            section, "extra_reference_roots", base.extra_reference_roots
        ),
        rules=_str_tuple(section, "rules", base.rules),
        max_cc=_int_val(section, "max_cc", base.max_cc),
        max_func_lines=_int_val(section, "max_func_lines", base.max_func_lines),
        forbidden_tokens=_str_tuple(section, "forbidden_tokens", base.forbidden_tokens),
        duplicate_helpers=_str_tuple(section, "duplicate_helpers", base.duplicate_helpers),
        dag=dag,
        skip_dirs=_str_tuple(section, "skip_dirs", base.skip_dirs),
    )


def _parse_disk(section: dict[str, Any]) -> DiskConfig:
    base = DiskConfig()
    budgets = base.dir_budgets
    if "dir_budgets" in section:
        raw_budgets = section["dir_budgets"]
        if not isinstance(raw_budgets, dict):
            raise ValueError("Expected table for 'disk.dir_budgets'")
        budgets = {str(k): float(v) for k, v in raw_budgets.items()}
    return DiskConfig(
        enabled=_bool_val(section, "enabled", base.enabled),
        build_dir=_str_val(section, "build_dir", base.build_dir),
        allowed_build_entries=_str_tuple(
            section, "allowed_build_entries", base.allowed_build_entries
        ),
        build_limit_mb=_float_val(section, "build_limit_mb", base.build_limit_mb),
        dir_budgets=budgets,
        pycache_roots=_str_tuple(section, "pycache_roots", base.pycache_roots),
        ephemeral_root_dirs=_str_tuple(
            section, "ephemeral_root_dirs", base.ephemeral_root_dirs
        ),
        check_git_garbage=_bool_val(section, "check_git_garbage", base.check_git_garbage),
        max_tracked_file_kb=_float_val(
            section, "max_tracked_file_kb", base.max_tracked_file_kb
        ),
    )


def _parse_main_gate(section: dict[str, Any]) -> MainGateConfig:
    base = MainGateConfig()
    checklist = _str_val(section, "checklist", base.checklist).rstrip("\r\n")
    return MainGateConfig(
        branches=_str_tuple(section, "branches", base.branches),
        protected_files=_str_tuple(section, "protected_files", base.protected_files),
        checklist=checklist,
    )


def load_config(root: Path, config_path: Path | None = None) -> RepoGuardConfig:
    """Load ``repo_guard.toml`` from ``root`` (or explicit path), falling back to defaults."""
    target = config_path if config_path is not None else Path(root) / CONFIG_FILENAME
    if not target.is_file():
        return RepoGuardConfig()
    data = tomllib.loads(target.read_text(encoding="utf-8-sig"))
    return RepoGuardConfig(
        docs=_parse_docs(data.get("docs", {})),
        code=_parse_code(data.get("code", {})),
        disk=_parse_disk(data.get("disk", {})),
        main_gate=_parse_main_gate(data.get("main_gate", {})),
    )
