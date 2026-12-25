"""Configuration model, Python 3.11+ helpers, glob matcher, and TOML loader."""

from __future__ import annotations

from dataclasses import dataclass, field
import fnmatch
from functools import lru_cache
import math
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tomllib
from typing import Any


CONFIG_FILENAME = "maxwell.toml"
VALID_MODES = ("strict", "warn", "off")
_ENV_VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
_TOP_LEVEL_KEYS = frozenset({"docs", "code", "disk", "custom_checks", "baseline", "main_gate"})

DEFAULT_CHECKLIST = """========================================
   Protected-Branch Pre-Update Checklist
========================================
1. Goal & Scope First
  [ ] Acceptance criteria (expected behavior and edge cases) are clear
  [ ] Every diff line directly serves the task; no drive-by refactors
  [ ] Changes stay minimal without touching unrelated modules or APIs

2. Restrained Abstraction, Zero Bloat
  [ ] No speculative configs, hooks, or extension points for future needs
  [ ] No unnecessary classes, layers, patterns, or external dependencies
  [ ] No dead code, unused variables, or trivial single-use wrappers

3. Root-Cause Fixes, No Special Cases
  [ ] Fixes address the underlying rule/logic rather than surface symptoms
  [ ] No hardcoded branches for specific test inputs, IDs, or single cases
  [ ] Tests cover the boundary conditions of this class of problem
========================================"""

DEFAULT_CHECKLIST_ZH = """========================================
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
    "func_lines",
    "file_lines",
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


def is_junction_path(path: Path | str) -> bool:
    """Return True for Windows NTFS junctions on Python 3.11+."""
    fn = getattr(os.path, "isjunction", None)
    if fn is not None:
        try:
            return bool(fn(path))
        except OSError:
            return False
    if sys.platform != "win32":
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    mount_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
    tag = getattr(st, "st_reparse_tag", 0)
    if tag:
        return tag == mount_tag
    reparse_attr = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(getattr(st, "st_file_attributes", 0) & reparse_attr) and not os.path.islink(path)


def _make_writable(path: Path | str) -> None:
    try:
        if sys.platform == "win32":
            os.chmod(path, stat.S_IWRITE)
            return
        st = os.lstat(path)
        mode = stat.S_IMODE(st.st_mode) | stat.S_IWUSR
        if stat.S_ISDIR(st.st_mode):
            mode |= stat.S_IRUSR | stat.S_IXUSR
        os.chmod(path, mode)
    except OSError:
        pass


def _on_rm_error(func: Any, path: str, _exc: Any) -> None:
    try:
        _make_writable(path)
        func(path)
    except OSError:
        pass


def safe_rmtree(path: Path) -> None:
    """Delete a file/directory safely on Python 3.11+ without traversing links or junctions."""
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink() or is_junction_path(path):
        return
    if path.is_dir():
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=_on_rm_error)
        else:
            shutil.rmtree(path, onerror=_on_rm_error)
    else:
        _make_writable(path)
        path.unlink(missing_ok=True)


@lru_cache(maxsize=2048)
def _match_segments(
    parts: tuple[str, ...],
    pat_parts: tuple[str, ...],
    i: int = 0,
    j: int = 0,
) -> bool:
    if i == len(parts) and j == len(pat_parts):
        return True
    if j == len(pat_parts):
        return False
    token = pat_parts[j]
    if token == "**":
        if _match_segments(parts, pat_parts, i, j + 1):
            return True
        return i < len(parts) and _match_segments(parts, pat_parts, i + 1, j)
    if i == len(parts):
        return False
    if fnmatch.fnmatchcase(parts[i], token):
        return _match_segments(parts, pat_parts, i + 1, j + 1)
    return False


def match_glob_path(rel_posix: str, pattern: str) -> bool:
    """Match a POSIX relative path against a segment-wise glob where ``*`` never crosses ``/``."""
    norm_path = rel_posix.replace("\\", "/").strip("/")
    norm_pat = pattern.replace("\\", "/").strip("/")
    if not norm_path or not norm_pat:
        return False
    return _match_segments(tuple(norm_path.split("/")), tuple(norm_pat.split("/")))


def _validate_mode(mode: str, label: str = "mode") -> None:
    if mode not in VALID_MODES:
        raise ValueError(f"Expected {label} in {VALID_MODES}, got {mode!r}")


def _validate_positive_float(value: float, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Expected positive number for '{label}'")
    num = float(value)
    if not math.isfinite(num) or num <= 0:
        raise ValueError(f"Expected finite '{label}' > 0, got {num}")
    return num


def _validate_branch_name(raw: str) -> str:
    branch = raw.removeprefix("refs/heads/").strip()
    invalid = (
        not branch
        or not _BRANCH_RE.fullmatch(branch)
        or branch.startswith(("/", "."))
        or branch.endswith(("/", "."))
        or ".." in branch
        or "//" in branch
    )
    if invalid:
        raise ValueError(f"Invalid branch name in 'main_gate.branches': {raw!r}")
    return branch


@dataclass(frozen=True)
class DocsConfig:
    mode: str = "strict"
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
    ignore_files: tuple[str, ...] = ()
    path_scan_extra: tuple[str, ...] = ()
    skip_dirs: tuple[str, ...] = DEFAULT_DOCS_SKIP

    def __post_init__(self) -> None:
        _validate_mode(self.mode, "docs.mode")

    @property
    def enabled(self) -> bool:
        return self.mode != "off"


@dataclass(frozen=True)
class CodeConfig:
    mode: str = "strict"
    source_roots: tuple[str, ...] = ("src",)
    extra_reference_roots: tuple[str, ...] = ("tests", "scripts")
    rules: tuple[str, ...] = DEFAULT_CODE_RULES
    warn_rules: tuple[str, ...] = ()
    max_cc: int = 35
    max_func_lines: int = 120
    max_file_lines: int = 0
    forbidden_tokens: tuple[str, ...] = ()
    duplicate_helpers: tuple[str, ...] = ()
    dag: dict[str, tuple[str, ...]] = field(default_factory=dict)
    ignore_files: tuple[str, ...] = ()
    rule_ignores: dict[str, tuple[str, ...]] = field(default_factory=dict)
    skip_dirs: tuple[str, ...] = DEFAULT_CODE_SKIP

    def __post_init__(self) -> None:
        _validate_mode(self.mode, "code.mode")
        if self.max_cc < 1:
            raise ValueError(f"Expected 'code.max_cc' >= 1, got {self.max_cc}")
        if self.max_func_lines < 0:
            raise ValueError(f"Expected 'code.max_func_lines' >= 0, got {self.max_func_lines}")
        if self.max_file_lines < 0:
            raise ValueError(f"Expected 'code.max_file_lines' >= 0, got {self.max_file_lines}")

    @property
    def enabled(self) -> bool:
        return self.mode != "off"


@dataclass(frozen=True)
class DiskConfig:
    mode: str = "strict"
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
    ignore_large_files: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _validate_mode(self.mode, "disk.mode")
        _validate_positive_float(self.build_limit_mb, "disk.build_limit_mb")
        _validate_positive_float(self.max_tracked_file_kb, "disk.max_tracked_file_kb")
        for key, value in self.dir_budgets.items():
            _validate_positive_float(value, f"disk.dir_budgets.{key}")

    @property
    def enabled(self) -> bool:
        return self.mode != "off"


@dataclass(frozen=True)
class CustomCheckConfig:
    name: str
    command: tuple[str, ...]
    mode: str = "strict"
    cwd: str = "."
    timeout_sec: float = 120.0

    def __post_init__(self) -> None:
        _validate_mode(self.mode, f"custom_checks[{self.name}].mode")
        if not self.name.strip():
            raise ValueError("custom_checks requires non-empty 'name'")
        if not self.command:
            raise ValueError(f"custom_checks[{self.name}] requires non-empty 'command'")
        _validate_positive_float(self.timeout_sec, f"custom_checks[{self.name}].timeout_sec")


@dataclass(frozen=True)
class BaselineConfig:
    file: str = ""


@dataclass(frozen=True)
class MainGateConfig:
    enabled: bool = True
    branches: tuple[str, ...] = ("main",)
    protected_files: tuple[str, ...] = (
        "AGENTS.md",
        "doc/ARCHITECTURE.md",
        "pyproject.toml",
        "maxwell.toml",
    )
    require_checklist: bool = True
    allow_agent_ack: bool = True
    protected_files_require_tty: bool = False
    ack_env_var: str = "MAIN_CHECKLIST_ACK"
    checklist: str = DEFAULT_CHECKLIST

    def __post_init__(self) -> None:
        normalized = tuple(_validate_branch_name(b) for b in self.branches)
        if not normalized:
            raise ValueError("'main_gate.branches' must not be empty")
        ack = self.ack_env_var.strip()
        if not _ENV_VAR_RE.fullmatch(ack):
            raise ValueError(f"Invalid identifier for 'main_gate.ack_env_var': {ack!r}")
        object.__setattr__(self, "branches", normalized)
        object.__setattr__(self, "ack_env_var", ack)


@dataclass(frozen=True)
class MaxwellConfig:
    docs: DocsConfig = field(default_factory=DocsConfig)
    code: CodeConfig = field(default_factory=CodeConfig)
    disk: DiskConfig = field(default_factory=DiskConfig)
    custom_checks: tuple[CustomCheckConfig, ...] = ()
    baseline: BaselineConfig = field(default_factory=BaselineConfig)
    main_gate: MainGateConfig = field(default_factory=MainGateConfig)


def _reject_unknown_keys(section: dict[str, Any], allowed: frozenset[str], label: str) -> None:
    unknown = sorted(set(section) - allowed)
    if unknown:
        raise ValueError(f"Unknown config key(s) in {label}: {', '.join(unknown)}")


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


def _int_val(raw: dict[str, Any], key: str, default: int, *, min_value: int = 1) -> int:
    if key not in raw:
        return default
    value = raw[key]
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"Expected int for '{key}'")
    if value < min_value:
        raise ValueError(f"Expected '{key}' >= {min_value}, got {value}")
    return value


def _float_val(raw: dict[str, Any], key: str, default: float, *, positive: bool = True) -> float:
    if key not in raw:
        return default
    value = raw[key]
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"Expected number for '{key}'")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"Expected finite number for '{key}', got {num}")
    if positive and num <= 0:
        raise ValueError(f"Expected '{key}' > 0, got {num}")
    return num


def _str_val(raw: dict[str, Any], key: str, default: str) -> str:
    if key not in raw:
        return default
    value = raw[key]
    if not isinstance(value, str):
        raise ValueError(f"Expected str for '{key}'")
    return value


def _mode_val(raw: dict[str, Any], default: str, section_name: str) -> str:
    if "mode" in raw:
        value = raw["mode"]
        if not isinstance(value, str) or value not in VALID_MODES:
            raise ValueError(f"Expected mode in {VALID_MODES} for '{section_name}.mode', got {value!r}")
        return value
    if "enabled" in raw:
        return default if _bool_val(raw, "enabled", True) else "off"
    return default


def _str_tuple_table(raw: dict[str, Any], key: str) -> dict[str, tuple[str, ...]]:
    if key not in raw:
        return {}
    table = raw[key]
    if not isinstance(table, dict):
        raise ValueError(f"Expected table for '{key}'")
    return {str(k): _str_tuple(table, str(k), ()) for k in table}


def _validate_rule_names(names: tuple[str, ...] | list[str], label: str) -> None:
    valid = set(DEFAULT_CODE_RULES)
    unknown = sorted(set(names) - valid)
    if unknown:
        raise ValueError(f"Unknown rule(s) in '{label}': {', '.join(unknown)}; valid={list(DEFAULT_CODE_RULES)}")


def _parse_docs(section: dict[str, Any]) -> DocsConfig:
    if not isinstance(section, dict):
        raise ValueError("Expected table for 'docs'")
    _reject_unknown_keys(
        section,
        frozenset({
            "enabled", "mode", "allowed_md", "line_limits", "check_links",
            "check_local_paths", "ignore_gitignored", "ignore_files",
            "path_scan_extra", "skip_dirs",
        }),
        "[docs]",
    )
    base = DocsConfig()
    limits = base.line_limits
    if "line_limits" in section:
        raw_limits = section["line_limits"]
        if not isinstance(raw_limits, dict):
            raise ValueError("Expected table for 'docs.line_limits'")
        limits = {}
        for k, v in raw_limits.items():
            if not isinstance(v, int) or isinstance(v, bool) or v <= 0:
                raise ValueError(f"Expected positive int for 'docs.line_limits.{k}', got {v!r}")
            limits[str(k)] = v
    return DocsConfig(
        mode=_mode_val(section, base.mode, "docs"),
        allowed_md=_str_tuple(section, "allowed_md", base.allowed_md),
        line_limits=limits,
        check_links=_bool_val(section, "check_links", base.check_links),
        check_local_paths=_bool_val(section, "check_local_paths", base.check_local_paths),
        ignore_gitignored=_bool_val(section, "ignore_gitignored", base.ignore_gitignored),
        ignore_files=_str_tuple(section, "ignore_files", base.ignore_files),
        path_scan_extra=_str_tuple(section, "path_scan_extra", base.path_scan_extra),
        skip_dirs=_str_tuple(section, "skip_dirs", base.skip_dirs),
    )


def _parse_code(section: dict[str, Any]) -> CodeConfig:
    if not isinstance(section, dict):
        raise ValueError("Expected table for 'code'")
    _reject_unknown_keys(
        section,
        frozenset({
            "enabled", "mode", "source_roots", "extra_reference_roots", "rules",
            "warn_rules", "max_cc", "max_func_lines", "max_file_lines",
            "forbidden_tokens", "duplicate_helpers", "dag", "ignore_files",
            "rule_ignores", "skip_dirs",
        }),
        "[code]",
    )
    base = CodeConfig()
    rules = _str_tuple(section, "rules", base.rules)
    warn_rules = _str_tuple(section, "warn_rules", base.warn_rules)
    rule_ignores = _str_tuple_table(section, "rule_ignores")
    _validate_rule_names(rules, "code.rules")
    _validate_rule_names(warn_rules, "code.warn_rules")
    _validate_rule_names(list(rule_ignores), "code.rule_ignores")
    return CodeConfig(
        mode=_mode_val(section, base.mode, "code"),
        source_roots=_str_tuple(section, "source_roots", base.source_roots),
        extra_reference_roots=_str_tuple(section, "extra_reference_roots", base.extra_reference_roots),
        rules=rules,
        warn_rules=warn_rules,
        max_cc=_int_val(section, "max_cc", base.max_cc, min_value=1),
        max_func_lines=_int_val(section, "max_func_lines", base.max_func_lines, min_value=0),
        max_file_lines=_int_val(section, "max_file_lines", base.max_file_lines, min_value=0),
        forbidden_tokens=_str_tuple(section, "forbidden_tokens", base.forbidden_tokens),
        duplicate_helpers=_str_tuple(section, "duplicate_helpers", base.duplicate_helpers),
        dag=_str_tuple_table(section, "dag"),
        ignore_files=_str_tuple(section, "ignore_files", base.ignore_files),
        rule_ignores=rule_ignores,
        skip_dirs=_str_tuple(section, "skip_dirs", base.skip_dirs),
    )


def _parse_disk(section: dict[str, Any]) -> DiskConfig:
    if not isinstance(section, dict):
        raise ValueError("Expected table for 'disk'")
    _reject_unknown_keys(
        section,
        frozenset({
            "enabled", "mode", "build_dir", "allowed_build_entries", "build_limit_mb",
            "dir_budgets", "pycache_roots", "ephemeral_root_dirs",
            "check_git_garbage", "max_tracked_file_kb", "ignore_large_files",
        }),
        "[disk]",
    )
    base = DiskConfig()
    budgets = base.dir_budgets
    if "dir_budgets" in section:
        raw_budgets = section["dir_budgets"]
        if not isinstance(raw_budgets, dict):
            raise ValueError("Expected table for 'disk.dir_budgets'")
        budgets = {}
        for k, v in raw_budgets.items():
            budgets[str(k)] = _validate_positive_float(v, f"disk.dir_budgets.{k}")
    return DiskConfig(
        mode=_mode_val(section, base.mode, "disk"),
        build_dir=_str_val(section, "build_dir", base.build_dir),
        allowed_build_entries=_str_tuple(section, "allowed_build_entries", base.allowed_build_entries),
        build_limit_mb=_float_val(section, "build_limit_mb", base.build_limit_mb),
        dir_budgets=budgets,
        pycache_roots=_str_tuple(section, "pycache_roots", base.pycache_roots),
        ephemeral_root_dirs=_str_tuple(section, "ephemeral_root_dirs", base.ephemeral_root_dirs),
        check_git_garbage=_bool_val(section, "check_git_garbage", base.check_git_garbage),
        max_tracked_file_kb=_float_val(section, "max_tracked_file_kb", base.max_tracked_file_kb),
        ignore_large_files=_str_tuple(section, "ignore_large_files", base.ignore_large_files),
    )


def _parse_custom_checks(raw_items: Any) -> tuple[CustomCheckConfig, ...]:
    if raw_items is None:
        return ()
    if not isinstance(raw_items, list):
        raise ValueError("Expected array of tables for 'custom_checks'")
    allowed = frozenset({"name", "command", "mode", "cwd", "timeout_sec"})
    parsed: list[CustomCheckConfig] = []
    for index, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise ValueError(f"Expected table for custom_checks[{index}]")
        _reject_unknown_keys(item, allowed, f"custom_checks[{index}]")
        name = _str_val(item, "name", "").strip()
        if not name:
            raise ValueError(f"custom_checks[{index}] requires non-empty 'name'")
        command = _str_tuple(item, "command", ())
        if not command:
            raise ValueError(f"custom_checks[{index}] ({name}) requires non-empty 'command'")
        parsed.append(
            CustomCheckConfig(
                name=name,
                command=command,
                mode=_mode_val(item, "strict", f"custom_checks[{index}]"),
                cwd=_str_val(item, "cwd", "."),
                timeout_sec=_float_val(item, "timeout_sec", 120.0),
            )
        )
    return tuple(parsed)


def _parse_baseline(section: dict[str, Any]) -> BaselineConfig:
    if not isinstance(section, dict):
        raise ValueError("Expected table for 'baseline'")
    _reject_unknown_keys(section, frozenset({"file"}), "[baseline]")
    return BaselineConfig(file=_str_val(section, "file", "").strip())


def _parse_main_gate(section: dict[str, Any]) -> MainGateConfig:
    if not isinstance(section, dict):
        raise ValueError("Expected table for 'main_gate'")
    _reject_unknown_keys(
        section,
        frozenset({
            "enabled", "branches", "protected_files", "require_checklist",
            "allow_agent_ack", "protected_files_require_tty", "ack_env_var", "checklist",
        }),
        "[main_gate]",
    )
    base = MainGateConfig()
    branches = _str_tuple(section, "branches", base.branches)
    checklist = _str_val(section, "checklist", base.checklist).rstrip("\r\n")
    ack_env_var = _str_val(section, "ack_env_var", base.ack_env_var)
    return MainGateConfig(
        enabled=_bool_val(section, "enabled", base.enabled),
        branches=branches,
        protected_files=_str_tuple(section, "protected_files", base.protected_files),
        require_checklist=_bool_val(section, "require_checklist", base.require_checklist),
        allow_agent_ack=_bool_val(section, "allow_agent_ack", base.allow_agent_ack),
        protected_files_require_tty=_bool_val(
            section, "protected_files_require_tty", base.protected_files_require_tty
        ),
        ack_env_var=ack_env_var,
        checklist=checklist,
    )


def load_config(root: Path, config_path: Path | None = None) -> MaxwellConfig:
    """Load ``maxwell.toml`` from ``root`` (or explicit path), falling back to defaults."""
    if config_path is not None:
        target = config_path if config_path.is_absolute() else (Path(root) / config_path).resolve()
        if not target.is_file():
            raise FileNotFoundError(f"Config file not found: {target}")
    else:
        target = Path(root) / CONFIG_FILENAME
        if not target.is_file():
            return MaxwellConfig()
    data = tomllib.loads(target.read_text(encoding="utf-8-sig"))
    _reject_unknown_keys(data, _TOP_LEVEL_KEYS, "maxwell.toml")
    return MaxwellConfig(
        docs=_parse_docs(data.get("docs", {})),
        code=_parse_code(data.get("code", {})),
        disk=_parse_disk(data.get("disk", {})),
        custom_checks=_parse_custom_checks(data.get("custom_checks")),
        baseline=_parse_baseline(data.get("baseline", {})),
        main_gate=_parse_main_gate(data.get("main_gate", {})),
    )
