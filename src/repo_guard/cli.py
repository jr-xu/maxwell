"""Command-line interface for repo-guard."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from repo_guard.baseline import apply_baseline, extract_baseline_counts, load_baseline, save_baseline
from repo_guard.code_gate import check_code
from repo_guard.config import CONFIG_FILENAME, RepoGuardConfig, load_config
from repo_guard.custom_gate import check_custom
from repo_guard.disk_gate import check_disk, prune_ephemeral
from repo_guard.doc_gate import check_docs
from repo_guard.hook import install_hook
from repo_guard.templates import VALID_PRESETS, render_agents_md, render_architecture_md, render_config_toml


DEFAULT_BASELINE_FILENAME = ".repo_guard_baseline.json"
_NON_PACKAGE_DIRS = frozenset({
    "tests",
    "scripts",
    "docs",
    "doc",
    "frontend",
    "data",
    ".git",
    ".venv",
    ".build",
    "node_modules",
})
_CANDIDATE_PROTECTED = (
    "AGENTS.md",
    "CORE_PRINCIPLES.md",
    "doc/ARCHITECTURE.md",
    "docs/architecture.md",
    "pyproject.toml",
    "repo_guard.toml",
)


def _detect_python_layout(root: Path) -> tuple[bool, bool]:
    src_dir = root / "src"
    if src_dir.is_dir() and any(src_dir.rglob("*.py")):
        return (True, False)
    for child in root.iterdir():
        if not child.is_dir() or child.name in _NON_PACKAGE_DIRS or child.name.startswith("."):
            continue
        if any(child.rglob("*.py")):
            return (True, True)
    if (root / "pyproject.toml").is_file():
        return (True, False)
    return (False, False)


def _detect_protected_files(root: Path) -> tuple[str, ...]:
    defaults = ["AGENTS.md", "doc/ARCHITECTURE.md", "pyproject.toml", "repo_guard.toml"]
    found = [rel for rel in _CANDIDATE_PROTECTED if (root / rel).is_file()]
    merged = list(dict.fromkeys([*defaults, *found]))
    return tuple(merged)


def _write_if_needed(path: Path, content: str, *, force: bool) -> str:
    if path.exists() and not force:
        return "skipped"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    return "written"


def _parse_only(raw: str) -> set[str]:
    selected = {part.strip().lower() for part in raw.split(",") if part.strip()}
    valid = {"code", "doc", "disk", "custom"}
    unknown = selected - valid
    if unknown:
        raise ValueError(f"Unknown gate(s): {sorted(unknown)}; valid={sorted(valid)}")
    return selected


def _run_gates(root: Path, config: RepoGuardConfig, selected: set[str]) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []
    if "code" in selected:
        results.append(check_code(root, config.code))
    if "doc" in selected:
        results.append(check_docs(root, config.docs))
    if "disk" in selected:
        results.append(check_disk(root, config.disk))
    if "custom" in selected:
        results.append(check_custom(root, config.custom_checks))
    return results


def _resolve_baseline_path(root: Path, config: RepoGuardConfig, override: Path | None) -> Path | None:
    if override is not None:
        return override if override.is_absolute() else (root / override).resolve()
    if config.baseline.file:
        return (root / config.baseline.file).resolve()
    return None


def _cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.path).resolve()
    root.mkdir(parents=True, exist_ok=True)
    has_py, flat_layout = _detect_python_layout(root)
    protected = _detect_protected_files(root) if args.preset == "ratchet" else None

    targets: list[tuple[Path, str]] = [
        (
            root / CONFIG_FILENAME,
            render_config_toml(
                has_python_src=has_py,
                flat_layout=flat_layout,
                preset=args.preset,
                detected_protected=protected,
            ),
        ),
        (root / "AGENTS.md", render_agents_md()),
    ]
    has_alt_arch = (root / "docs" / "architecture.md").is_file()
    if args.preset != "ratchet" or not has_alt_arch or args.force:
        targets.append((root / "doc" / "ARCHITECTURE.md", render_architecture_md()))

    for path, content in targets:
        status = _write_if_needed(path, content, force=args.force)
        print(f"[{status}] {path.relative_to(root).as_posix()}")

    if args.preset == "ratchet":
        config = load_config(root)
        baseline_path = _resolve_baseline_path(root, config, None) or (root / DEFAULT_BASELINE_FILENAME)
        if not baseline_path.exists() or args.force:
            counts = extract_baseline_counts(_run_gates(root, config, {"code", "doc", "disk", "custom"}))
            save_baseline(baseline_path, counts)
            print(f"[baseline] {baseline_path.relative_to(root).as_posix()} (frozen={sum(counts.values())})")
        else:
            print(f"[skipped] {baseline_path.relative_to(root).as_posix()}")

    if not args.no_hook:
        if (root / ".git").exists():
            config = load_config(root)
            hook_path = install_hook(root, config.main_gate, mode=args.hooks_path)
            print(f"[hook] {hook_path}")
        else:
            print("[skipped] Git repository not initialized; run 'repo-guard install-hook' after 'git init'")
    return 0


def _cmd_install_hook(args: argparse.Namespace) -> int:
    root = Path(args.path).resolve()
    config = load_config(root)
    hook_path = install_hook(root, config.main_gate, mode=args.hooks_path)
    print(f"[hook] {hook_path}")
    return 0


def _cmd_baseline(args: argparse.Namespace) -> int:
    root = Path(args.root or args.path).resolve()
    config = load_config(root, args.config)
    selected = _parse_only(args.only)
    output = _resolve_baseline_path(root, config, args.output) or (root / DEFAULT_BASELINE_FILENAME)
    counts = extract_baseline_counts(_run_gates(root, config, selected))
    save_baseline(output, counts)
    rel = output.relative_to(root).as_posix() if output.is_relative_to(root) else str(output)
    print(f"[baseline] {rel} (frozen={sum(counts.values())}, keys={len(counts)})")
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    root = Path(args.root or args.path).resolve()
    config = load_config(root, args.config)
    selected = _parse_only(args.only)
    results = _run_gates(root, config, selected)

    baseline_stats = {"matched": 0, "stale": 0}
    baseline_path = None if args.no_baseline else _resolve_baseline_path(root, config, args.baseline)
    if baseline_path is not None and baseline_path.is_file():
        baseline_stats = apply_baseline(results, load_baseline(baseline_path))

    total_warnings = sum(int(item["warnings"]) for item in results)
    total_blocking = sum(int(item["blocking_warnings"]) for item in results)
    total_baselined = sum(int(item["baselined_warnings"]) for item in results)
    total_info = sum(int(item["info"]) for item in results)
    payload = {
        "warnings": total_warnings,
        "blocking_warnings": total_blocking,
        "baselined_warnings": total_baselined,
        "stale_baseline": baseline_stats["stale"],
        "info": total_info,
        "gates": results,
    }

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for gate_result in results:
            gate = gate_result["gate"]
            if gate_result["skipped"]:
                print(f"[{gate}] skipped ({gate_result.get('reason', '')})")
                continue
            print(
                f"[{gate}] mode={gate_result['mode']} blocking={gate_result['blocking_warnings']} "
                f"warnings={gate_result['warnings']} baselined={gate_result['baselined_warnings']} "
                f"info={gate_result['info']}"
            )
            for item in gate_result["checks"]:
                if item.get("baselined"):
                    continue
                tag = "blocking" if item.get("blocking") else item["level"]
                print(f"  [{tag}] {item['rule']}  {item['target']}  {item['message']}")
        print(
            f"total_blocking={total_blocking} total_warnings={total_warnings} "
            f"baselined={total_baselined} stale_baseline={baseline_stats['stale']} "
            f"total_info={total_info}"
        )

    return int(args.strict and total_blocking > 0)


def _cmd_prune(args: argparse.Namespace) -> int:
    root = Path(args.root or args.path).resolve()
    config = load_config(root, args.config)
    removed = prune_ephemeral(root, config.disk)
    for rel in removed:
        print(f"[removed] {rel}")
    print(f"removed={len(removed)}")
    if args.strict:
        report = check_disk(root, config.disk)
        print(f"[disk] warnings={report['warnings']} info={report['info']}")
        for item in report["checks"]:
            print(f"  [{item['level']}] {item['rule']}  {item['target']}  {item['message']}")
        return int(int(report["blocking_warnings"]) > 0)
    return 0


def _cmd_hook_config(args: argparse.Namespace) -> int:
    root = Path(args.root or args.path).resolve()
    config = load_config(root, args.config)
    mg = config.main_gate
    if args.field == "enabled":
        print("true" if mg.enabled else "false")
    elif args.field == "protected-files":
        for item in mg.protected_files:
            print(item)
    elif args.field == "require-checklist":
        print("true" if mg.require_checklist else "false")
    elif args.field == "allow-agent-ack":
        print("true" if mg.allow_agent_ack else "false")
    elif args.field == "protected-files-require-tty":
        print("true" if mg.protected_files_require_tty else "false")
    elif args.field == "ack-env-var":
        print(mg.ack_env_var)
    elif args.field == "checklist":
        print(mg.checklist)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repo-guard",
        description="Zero-dependency anti-entropy guardrails for docs, disk, Python AST, custom checks, and branch hooks.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Bootstrap repo_guard.toml, core docs, baseline, and hook")
    p_init.add_argument("path", nargs="?", default=".", help="Target repository directory")
    p_init.add_argument("--preset", choices=VALID_PRESETS, default="strict")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing starter files")
    p_init.add_argument("--hooks-path", choices=("local", "githooks"), default="local")
    p_init.add_argument("--no-hook", action="store_true", help="Do not install reference-transaction hook")
    p_init.set_defaults(func=_cmd_init)

    p_hook = sub.add_parser("install-hook", help="Install or update the reference-transaction hook")
    p_hook.add_argument("path", nargs="?", default=".", help="Target repository directory")
    p_hook.add_argument("--hooks-path", choices=("local", "githooks"), default="local")
    p_hook.set_defaults(func=_cmd_install_hook)

    p_base = sub.add_parser("baseline", help="Freeze current warnings into a baseline JSON ratchet")
    p_base.add_argument("path", nargs="?", default=".", help="Target repository directory")
    p_base.add_argument("--root", default=None, help="Alias for positional repository path")
    p_base.add_argument("--only", default="code,doc,disk,custom")
    p_base.add_argument("--config", type=Path, default=None, help="Explicit repo_guard.toml path")
    p_base.add_argument("--output", type=Path, default=None, help="Explicit baseline JSON path")
    p_base.set_defaults(func=_cmd_baseline)

    p_check = sub.add_parser("check", help="Run code, doc, disk, and custom health gates")
    p_check.add_argument("path", nargs="?", default=".", help="Target repository directory")
    p_check.add_argument("--root", default=None, help="Alias for positional repository path")
    p_check.add_argument("--only", default="code,doc,disk,custom", help="Comma-separated subset of code,doc,disk,custom")
    p_check.add_argument("--config", type=Path, default=None, help="Explicit repo_guard.toml path")
    p_check.add_argument("--baseline", type=Path, default=None, help="Explicit baseline JSON path")
    p_check.add_argument("--no-baseline", action="store_true", help="Ignore baseline and report full debt")
    p_check.add_argument("--strict", action="store_true", help="Exit 1 when blocking warnings > 0")
    p_check.add_argument("--json", action="store_true", help="Emit JSON output")
    p_check.set_defaults(func=_cmd_check)

    p_prune = sub.add_parser("prune", help="Safely remove reproducible caches and stray build entries")
    p_prune.add_argument("path", nargs="?", default=".", help="Target repository directory")
    p_prune.add_argument("--root", default=None, help="Alias for positional repository path")
    p_prune.add_argument("--config", type=Path, default=None, help="Explicit repo_guard.toml path")
    p_prune.add_argument("--strict", action="store_true", help="Verify disk gate passes after pruning")
    p_prune.set_defaults(func=_cmd_prune)

    p_hc = sub.add_parser("_hook-config", help=argparse.SUPPRESS)
    p_hc.add_argument("path", nargs="?", default=".")
    p_hc.add_argument("--root", default=None)
    p_hc.add_argument("--config", type=Path, default=None)
    p_hc.add_argument(
        "--field",
        choices=(
            "enabled",
            "protected-files",
            "require-checklist",
            "allow-agent-ack",
            "protected-files-require-tty",
            "ack-env-var",
            "checklist",
        ),
        required=True,
    )
    p_hc.set_defaults(func=_cmd_hook_config)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))
