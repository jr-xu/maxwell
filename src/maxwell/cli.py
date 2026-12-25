"""Command-line interface for maxwell."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib
from typing import Sequence

from maxwell import __version__
from maxwell.baseline import apply_baseline, extract_baseline_counts, load_baseline, save_baseline
from maxwell.code_gate import check_code
from maxwell.config import CONFIG_FILENAME, MaxwellConfig, is_junction_path, load_config
from maxwell.custom_gate import check_custom
from maxwell.disk_gate import check_disk, prune_ephemeral
from maxwell.doc_gate import check_docs
from maxwell.hook import install_hook
from maxwell.templates import (
    VALID_LANGS,
    VALID_PRESETS,
    render_agents_md,
    render_architecture_md,
    render_config_toml,
)


DEFAULT_BASELINE_FILENAME = ".maxwell_baseline.json"
_NON_PACKAGE_DIRS = frozenset({
    "tests", "scripts", "docs", "doc", "frontend", "data",
    ".git", ".venv", "venv", "env", ".build", "node_modules",
    "build", "dist", ".tox", ".nox", "__pycache__",
})
_CANDIDATE_PROTECTED = (
    "AGENTS.md",
    "CORE_PRINCIPLES.md",
    "doc/ARCHITECTURE.md",
    "docs/architecture.md",
    "docs/ARCHITECTURE.md",
    "pyproject.toml",
    "maxwell.toml",
)


def _dir_has_py(base: Path) -> bool:
    stack = [base]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.is_symlink():
                        continue
                    lowered = entry.name.casefold()
                    if entry.is_dir(follow_symlinks=False):
                        if lowered not in _NON_PACKAGE_DIRS and not is_junction_path(entry.path):
                            stack.append(Path(entry.path))
                    elif lowered.endswith(".py") and entry.is_file(follow_symlinks=False):
                        return True
        except OSError:
            continue
    return False


def _detect_python_layout(root: Path) -> tuple[bool, bool]:
    src_dir = root / "src"
    if src_dir.is_dir() and _dir_has_py(src_dir):
        return (True, False)
    for child in root.iterdir():
        if not child.is_dir() or child.name in _NON_PACKAGE_DIRS or child.name.startswith("."):
            continue
        if child.is_symlink() or is_junction_path(child):
            continue
        if _dir_has_py(child):
            return (True, True)
    if (root / "pyproject.toml").is_file():
        return (True, False)
    return (False, False)


def _find_alt_arch_doc(root: Path) -> str | None:
    for rel in ("docs/architecture.md", "docs/ARCHITECTURE.md"):
        if (root / rel).is_file():
            return rel
    return None


def _require_repo_dir(raw_path: str) -> Path:
    root = Path(raw_path).resolve()
    if not root.exists():
        raise FileNotFoundError(f"Repository path not found: {root}")
    if not root.is_dir():
        raise ValueError(f"Repository path is not a directory: {root}")
    return root


def _detect_protected_files(root: Path) -> tuple[str, ...]:
    defaults = ["AGENTS.md", "doc/ARCHITECTURE.md", "pyproject.toml", "maxwell.toml"]
    found = [rel for rel in _CANDIDATE_PROTECTED if (root / rel).is_file()]
    return tuple(dict.fromkeys([*defaults, *found]))


def _write_if_needed(path: Path, content: str, *, force: bool) -> str:
    if path.exists() and not force:
        return "skipped"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    return "written"


def _parse_only(raw: str) -> set[str]:
    selected = {part.strip().lower() for part in raw.split(",") if part.strip()}
    valid = {"code", "doc", "disk", "custom"}
    if not selected:
        raise ValueError(f"--only must specify at least one gate; valid={sorted(valid)}")
    unknown = selected - valid
    if unknown:
        raise ValueError(f"Unknown gate(s): {sorted(unknown)}; valid={sorted(valid)}")
    return selected


def _run_gates(root: Path, config: MaxwellConfig, selected: set[str]) -> list[dict[str, object]]:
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


def _resolve_baseline_path(
    root: Path,
    config: MaxwellConfig,
    override: Path | None,
    *,
    require_exists: bool = False,
) -> Path | None:
    if override is not None:
        target = override if override.is_absolute() else (root / override).resolve()
        if require_exists and not target.is_file():
            raise FileNotFoundError(f"Baseline file not found: {target}")
        return target
    if config.baseline.file:
        return (root / config.baseline.file).resolve()
    return None


def _cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.path).resolve()
    root.mkdir(parents=True, exist_ok=True)
    has_py, flat_layout = _detect_python_layout(root)
    protected = _detect_protected_files(root) if args.preset == "ratchet" else None
    alt_arch_doc = _find_alt_arch_doc(root) if args.preset == "ratchet" else None
    targets = [
        (
            root / CONFIG_FILENAME,
            render_config_toml(
                has_python_src=has_py,
                flat_layout=flat_layout,
                preset=args.preset,
                lang=args.lang,
                detected_protected=protected,
                alt_arch_doc=alt_arch_doc,
            ),
        ),
        (root / "AGENTS.md", render_agents_md(args.lang)),
    ]
    if args.preset != "ratchet" or not alt_arch_doc or args.force:
        targets.append((root / "doc" / "ARCHITECTURE.md", render_architecture_md(args.lang)))
    for path, content in targets:
        print(f"[{_write_if_needed(path, content, force=args.force)}] {path.relative_to(root).as_posix()}")

    if args.preset == "ratchet":
        config = load_config(root)
        baseline_path = _resolve_baseline_path(root, config, None) or (root / DEFAULT_BASELINE_FILENAME)
        if not baseline_path.exists() or args.force:
            counts = extract_baseline_counts(_run_gates(root, config, {"code", "doc", "disk", "custom"}))
            save_baseline(baseline_path, counts)
            rel_base = baseline_path.relative_to(root).as_posix() if baseline_path.is_relative_to(root) else str(baseline_path)
            print(f"[baseline] {rel_base} (frozen={sum(counts.values())})")
        else:
            rel_base = baseline_path.relative_to(root).as_posix() if baseline_path.is_relative_to(root) else str(baseline_path)
            print(f"[skipped] {rel_base}")

    if not args.no_hook:
        if (root / ".git").exists():
            config = load_config(root)
            print(f"[hook] {install_hook(root, config.main_gate, mode=args.hooks_path)}")
        else:
            print("[skipped] Git repository not initialized; run 'maxwell install-hook' after 'git init'")
    return 0


def _cmd_install_hook(args: argparse.Namespace) -> int:
    root = _require_repo_dir(args.path)
    config = load_config(root)
    print(f"[hook] {install_hook(root, config.main_gate, mode=args.hooks_path)}")
    return 0


def _cmd_baseline(args: argparse.Namespace) -> int:
    root = _require_repo_dir(args.root or args.path)
    config = load_config(root, args.config)
    selected = _parse_only(args.only)
    output = _resolve_baseline_path(root, config, args.output) or (root / DEFAULT_BASELINE_FILENAME)
    counts = extract_baseline_counts(_run_gates(root, config, selected))
    if output.is_file() and len(selected) < 4:
        existing = load_baseline(output)
        for key, value in existing.items():
            if key.split("|", 1)[0] not in selected:
                counts[key] = value
    save_baseline(output, counts)
    rel = output.relative_to(root).as_posix() if output.is_relative_to(root) else str(output)
    print(f"[baseline] {rel} (frozen={sum(counts.values())}, keys={len(counts)})")
    return 0


def _format_gate_summary(results: list[dict[str, object]], stats: dict[str, int]) -> str:
    lines: list[str] = []
    for gate_result in results:
        gate = gate_result["gate"]
        if gate_result["skipped"]:
            lines.append(f"[{gate}] skipped ({gate_result.get('reason', '')})")
            continue
        lines.append(
            f"[{gate}] mode={gate_result['mode']} blocking={gate_result['blocking_warnings']} "
            f"warnings={gate_result['warnings']} baselined={gate_result['baselined_warnings']} "
            f"info={gate_result['info']}"
        )
        for item in gate_result["checks"]:
            if item.get("baselined"):
                continue
            tag = "blocking" if item.get("blocking") else item["level"]
            lines.append(f"  [{tag}] {item['rule']}  {item['target']}  {item['message']}")
    lines.append(
        f"total_blocking={sum(int(i['blocking_warnings']) for i in results)} "
        f"total_warnings={sum(int(i['warnings']) for i in results)} "
        f"baselined={sum(int(i['baselined_warnings']) for i in results)} "
        f"stale_baseline={stats['stale']} "
        f"total_info={sum(int(i['info']) for i in results)}"
    )
    return "\n".join(lines)


def _cmd_check(args: argparse.Namespace) -> int:
    root = _require_repo_dir(args.root or args.path)
    config = load_config(root, args.config)
    results = _run_gates(root, config, _parse_only(args.only))
    stats = {"matched": 0, "stale": 0}
    baseline_path = None if args.no_baseline else _resolve_baseline_path(root, config, args.baseline, require_exists=True)
    if baseline_path is not None and baseline_path.is_file():
        stats = apply_baseline(results, load_baseline(baseline_path))

    total_blocking = sum(int(item["blocking_warnings"]) for item in results)
    if args.json:
        payload = {
            "warnings": sum(int(item["warnings"]) for item in results),
            "blocking_warnings": total_blocking,
            "baselined_warnings": sum(int(item["baselined_warnings"]) for item in results),
            "stale_baseline": stats["stale"],
            "info": sum(int(item["info"]) for item in results),
            "gates": results,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(_format_gate_summary(results, stats))
    return int(args.strict and total_blocking > 0)


def _cmd_prune(args: argparse.Namespace) -> int:
    root = _require_repo_dir(args.root or args.path)
    config = load_config(root, args.config)
    removed = prune_ephemeral(root, config.disk)
    for rel in removed:
        print(f"[removed] {rel}")
    print(f"removed={len(removed)}")
    if not args.strict:
        return 0
    report = check_disk(root, config.disk)
    print(f"[disk] warnings={report['warnings']} info={report['info']}")
    for item in report["checks"]:
        print(f"  [{item['level']}] {item['rule']}  {item['target']}  {item['message']}")
    return int(int(report["blocking_warnings"]) > 0)


def _git_checked(root: Path, *args: str) -> bytes:
    completed = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        err = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {' '.join(args)} failed (exit {completed.returncode}): {err}")
    return completed.stdout


def _git_rev_parse_optional(root: Path, ref: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--verify", "-q", ref],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if completed.returncode == 0:
        return completed.stdout.strip()
    if completed.returncode == 1:
        return ""
    err = completed.stderr.strip()
    raise RuntimeError(f"git rev-parse {ref} failed (exit {completed.returncode}): {err}")


def _git_ignorecase(root: Path) -> bool:
    completed = subprocess.run(
        ["git", "-C", str(root), "config", "--bool", "core.ignorecase"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return completed.returncode == 0 and completed.stdout.strip().lower() == "true"


def _compute_updates_digest(root: Path, updates: list[tuple[str, str]]) -> tuple[str, str]:
    entries: list[tuple[str, str]] = []
    for ref_name, new_oid in updates:
        if new_oid.startswith("ref:"):
            raise RuntimeError(f"Symbolic-ref update on protected branch '{ref_name}' ({new_oid}) is blocked.")
        tree_oid = _git_checked(root, "rev-parse", "--verify", "-q", f"{new_oid}^{{tree}}").decode("utf-8", errors="replace").strip()
        entries.append((ref_name, tree_oid))
    if len(entries) == 1:
        full = entries[0][1]
        return full[:12], full
    payload = "".join(f"{ref}:{tree}\n" for ref, tree in sorted(entries))
    full = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return full[:12], full


def _collect_protected_hits(root: Path, updates: list[tuple[str, str]], protected_files: tuple[str, ...]) -> list[str]:
    if not protected_files:
        return []
    ignore_case = _git_ignorecase(root)
    changed: set[str] = set()
    for ref_name, new_oid in updates:
        if new_oid.startswith("ref:"):
            raise RuntimeError(f"Symbolic-ref update on protected branch '{ref_name}' ({new_oid}) is blocked.")
        base_oid = _git_rev_parse_optional(root, ref_name)
        raw = (
            _git_checked(root, "diff-tree", "--no-commit-id", "--name-only", "-r", "--no-renames", "-z", base_oid, new_oid)
            if base_oid
            else _git_checked(root, "diff-tree", "--no-commit-id", "--name-only", "-r", "--no-renames", "--root", "-z", new_oid)
        )
        for item in raw.split(b"\0"):
            if not item:
                continue
            norm = item.decode("utf-8", errors="replace").replace("\\", "/").removeprefix("./")
            changed.add(norm.casefold() if ignore_case else norm)
    return [
        p
        for p in protected_files
        if (norm := p.replace("\\", "/").removeprefix("./"))
        and (norm.casefold() if ignore_case else norm) in changed
    ]


def _cmd_hook_evaluate(args: argparse.Namespace) -> int:
    updates = [
        (parts[0], parts[1])
        for line in sys.stdin.read().splitlines()
        if len(parts := line.strip().split()) == 2
    ]
    if not updates:
        return 0
    root = Path(args.root).resolve()
    config = load_config(root, args.config)
    mg = config.main_gate
    if not mg.enabled:
        return 0

    results = _run_gates(root, config, {"code", "doc", "disk", "custom"})
    stats = {"matched": 0, "stale": 0}
    baseline_path = _resolve_baseline_path(root, config, None)
    if baseline_path is not None and baseline_path.is_file():
        stats = apply_baseline(results, load_baseline(baseline_path))

    refs_label = ", ".join(ref for ref, _ in updates)
    if sum(int(i["blocking_warnings"]) for i in results) > 0:
        print(f"\n[maxwell gate failed] Aborting update to {refs_label}:", file=sys.stderr)
        print(_format_gate_summary(results, stats), file=sys.stderr)
        return 1

    protected_hits = _collect_protected_hits(root, updates, mg.protected_files)
    if not mg.require_checklist:
        if protected_hits:
            print(f"[WARNING] Protected core file(s) modified: {', '.join(protected_hits)}", file=sys.stderr)
        return 0

    short_hash, full_hash = _compute_updates_digest(root, updates)
    can_agent_ack = mg.allow_agent_ack and not (mg.protected_files_require_tty and protected_hits)
    ack = os.environ.get(mg.ack_env_var, "").strip()
    if can_agent_ack and ack in (short_hash, full_hash):
        if protected_hits:
            print(f"[WARNING] Protected core file(s) modified: {', '.join(protected_hits)}", file=sys.stderr)
        print(f"Approved {refs_label} via tree snapshot {short_hash}.", file=sys.stderr)
        return 0

    if protected_hits:
        print(
            "\n========================================\n"
            f"[WARNING] Protected core file(s) modified: {', '.join(protected_hits)}\n"
            "Review these diffs carefully before proceeding.\n"
            "========================================",
            file=sys.stderr,
        )
    print(f"\n{mg.checklist}", file=sys.stderr)
    if args.tty == 1:
        return 42
    if can_agent_ack:
        print(
            f"Error: non-interactive terminal; aborting update to {refs_label}.\n"
            "For agent self-check, review the diff against every item above (and report results), then retry with:\n"
            f"  {mg.ack_env_var}={short_hash}",
            file=sys.stderr,
        )
    elif mg.protected_files_require_tty and protected_hits:
        print(
            f"Error: protected file(s) modified ({', '.join(protected_hits)}); "
            f"interactive terminal confirmation is required for {refs_label}.",
            file=sys.stderr,
        )
    else:
        print(f"Error: non-interactive ack is disabled; interactive confirmation is required for {refs_label}.", file=sys.stderr)
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="maxwell",
        description="Zero-dependency anti-entropy guardrails for docs, disk, Python AST, custom checks, and branch hooks.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(
        dest="command",
        required=True,
        metavar="{init,install-hook,baseline,check,prune}",
    )

    p_init = sub.add_parser("init", help="Bootstrap maxwell.toml, core docs, baseline, and hook")
    p_init.add_argument("path", nargs="?", default=".", help="Target repository directory")
    p_init.add_argument("--preset", choices=VALID_PRESETS, default="strict")
    p_init.add_argument("--lang", choices=VALID_LANGS, default="en")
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
    p_base.add_argument("--config", type=Path, default=None, help="Explicit maxwell.toml path")
    p_base.add_argument("--output", type=Path, default=None, help="Explicit baseline JSON path")
    p_base.set_defaults(func=_cmd_baseline)

    p_check = sub.add_parser("check", help="Run code, doc, disk, and custom health gates")
    p_check.add_argument("path", nargs="?", default=".", help="Target repository directory")
    p_check.add_argument("--root", default=None, help="Alias for positional repository path")
    p_check.add_argument("--only", default="code,doc,disk,custom", help="Comma-separated subset of code,doc,disk,custom")
    p_check.add_argument("--config", type=Path, default=None, help="Explicit maxwell.toml path")
    p_check.add_argument("--baseline", type=Path, default=None, help="Explicit baseline JSON path")
    p_check.add_argument("--no-baseline", action="store_true", help="Ignore baseline and report full debt")
    p_check.add_argument("--strict", action="store_true", help="Exit 1 when blocking warnings > 0")
    p_check.add_argument("--json", action="store_true", help="Emit JSON output")
    p_check.set_defaults(func=_cmd_check)

    p_prune = sub.add_parser("prune", help="Safely remove reproducible caches and stray build entries")
    p_prune.add_argument("path", nargs="?", default=".", help="Target repository directory")
    p_prune.add_argument("--root", default=None, help="Alias for positional repository path")
    p_prune.add_argument("--config", type=Path, default=None, help="Explicit maxwell.toml path")
    p_prune.add_argument("--strict", action="store_true", help="Verify disk gate passes after pruning")
    p_prune.set_defaults(func=_cmd_prune)

    p_he = sub.add_parser("_hook-evaluate")
    p_he.add_argument("--root", required=True)
    p_he.add_argument("--config", type=Path, default=None)
    p_he.add_argument("--tty", type=int, choices=(0, 1), default=0)
    p_he.set_defaults(func=_cmd_hook_evaluate)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        enc = getattr(stream, "encoding", "") or ""
        if reconf is not None and enc and enc.lower().replace("-", "") != "utf8":
            try:
                reconf(errors="replace")
            except (OSError, ValueError):
                pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (
        ValueError,
        RuntimeError,
        FileNotFoundError,
        OSError,
        UnicodeDecodeError,
        subprocess.CalledProcessError,
        tomllib.TOMLDecodeError,
        json.JSONDecodeError,
    ) as exc:
        print(f"maxwell: error: {exc}", file=sys.stderr)
        return 2
