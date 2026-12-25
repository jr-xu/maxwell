"""Command-line interface for repo-guard."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from repo_guard.code_gate import check_code
from repo_guard.config import CONFIG_FILENAME, load_config
from repo_guard.disk_gate import check_disk, prune_ephemeral
from repo_guard.doc_gate import check_docs
from repo_guard.hook import install_hook
from repo_guard.templates import render_agents_md, render_architecture_md, render_config_toml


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


def _write_if_needed(path: Path, content: str, *, force: bool) -> str:
    if path.exists() and not force:
        return "skipped"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    return "written"


def _cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.path).resolve()
    root.mkdir(parents=True, exist_ok=True)
    has_py, flat_layout = _detect_python_layout(root)
    targets = (
        (root / CONFIG_FILENAME, render_config_toml(has_python_src=has_py, flat_layout=flat_layout)),
        (root / "AGENTS.md", render_agents_md()),
        (root / "doc" / "ARCHITECTURE.md", render_architecture_md()),
    )
    for path, content in targets:
        status = _write_if_needed(path, content, force=args.force)
        print(f"[{status}] {path.relative_to(root).as_posix()}")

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


def _parse_only(raw: str) -> set[str]:
    selected = {part.strip().lower() for part in raw.split(",") if part.strip()}
    valid = {"code", "doc", "disk"}
    unknown = selected - valid
    if unknown:
        raise ValueError(f"Unknown gate(s): {sorted(unknown)}; valid={sorted(valid)}")
    return selected


def _cmd_check(args: argparse.Namespace) -> int:
    root = Path(args.root or args.path).resolve()
    config = load_config(root, args.config)
    selected = _parse_only(args.only)

    results: list[dict[str, object]] = []
    if "code" in selected:
        results.append(check_code(root, config.code))
    if "doc" in selected:
        results.append(check_docs(root, config.docs))
    if "disk" in selected:
        results.append(check_disk(root, config.disk))

    total_warnings = sum(int(item["warnings"]) for item in results)
    total_info = sum(int(item["info"]) for item in results)
    payload = {
        "warnings": total_warnings,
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
            print(f"[{gate}] warnings={gate_result['warnings']} info={gate_result['info']}")
            for item in gate_result["checks"]:
                print(f"  [{item['level']}] {item['rule']}  {item['target']}  {item['message']}")
        print(f"total_warnings={total_warnings} total_info={total_info}")

    return int(args.strict and total_warnings > 0)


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
        return int(int(report["warnings"]) > 0)
    return 0


def _cmd_hook_config(args: argparse.Namespace) -> int:
    root = Path(args.root or args.path).resolve()
    config = load_config(root, args.config)
    if args.field == "protected-files":
        for item in config.main_gate.protected_files:
            print(item, end="\n")
    elif args.field == "checklist":
        print(config.main_gate.checklist, end="\n")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repo-guard",
        description="Zero-dependency anti-entropy guardrails for docs, disk, Python AST, and main-branch hooks.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Bootstrap repo_guard.toml, core docs, and hook in a repository")
    p_init.add_argument("path", nargs="?", default=".", help="Target repository directory")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing starter files")
    p_init.add_argument("--hooks-path", choices=("local", "githooks"), default="local")
    p_init.add_argument("--no-hook", action="store_true", help="Do not install reference-transaction hook")
    p_init.set_defaults(func=_cmd_init)

    p_hook = sub.add_parser("install-hook", help="Install or update the reference-transaction hook")
    p_hook.add_argument("path", nargs="?", default=".", help="Target repository directory")
    p_hook.add_argument("--hooks-path", choices=("local", "githooks"), default="local")
    p_hook.set_defaults(func=_cmd_install_hook)

    p_check = sub.add_parser("check", help="Run code, doc, and disk health gates")
    p_check.add_argument("path", nargs="?", default=".", help="Target repository directory")
    p_check.add_argument("--root", default=None, help="Alias for positional repository path")
    p_check.add_argument("--only", default="code,doc,disk", help="Comma-separated subset of code,doc,disk")
    p_check.add_argument("--config", type=Path, default=None, help="Explicit repo_guard.toml path")
    p_check.add_argument("--strict", action="store_true", help="Exit 1 when warnings > 0")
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
    p_hc.add_argument("--field", choices=("protected-files", "checklist"), required=True)
    p_hc.set_defaults(func=_cmd_hook_config)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))
