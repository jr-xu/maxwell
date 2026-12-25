"""Disk hygiene checks and safe ephemeral-artifact pruning."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess

from maxwell.config import DiskConfig, is_junction_path, match_glob_path, safe_rmtree


_MIB = 1024 * 1024
_KIB = 1024
_PYCACHE_SKIP_DIRS = frozenset({".git", ".venv", "venv", "env", ".build", "node_modules", "dist", "build"})


def _scan_dir_stats(path: Path) -> tuple[int, int, bool]:
    if not path.exists() or path.is_symlink() or is_junction_path(path):
        return (0, 0, False)
    if path.is_file():
        try:
            return (1, path.lstat().st_size, False)
        except PermissionError:
            return (0, 0, True)
        except OSError:
            return (0, 0, False)
    file_count = 0
    total_bytes = 0
    permission_denied = False
    stack = [str(path)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if not is_junction_path(entry.path):
                                stack.append(entry.path)
                        else:
                            file_count += 1
                            total_bytes += entry.stat(follow_symlinks=False).st_size
                    except PermissionError:
                        permission_denied = True
                    except OSError:
                        pass
        except PermissionError:
            permission_denied = True
        except OSError:
            pass
    return (file_count, total_bytes, permission_denied)


def _find_pycache_dirs(root: Path, roots: tuple[str, ...]) -> list[Path]:
    found: list[Path] = []
    for rel in roots:
        base = root / rel
        if not base.is_dir() or base.is_symlink() or is_junction_path(base):
            continue
        for dirpath, dirnames, _ in os.walk(base, topdown=True):
            pruned: list[str] = []
            for name in dirnames:
                child = Path(dirpath) / name
                if child.is_symlink() or is_junction_path(child):
                    continue
                if name == "__pycache__":
                    found.append(child)
                elif name not in _PYCACHE_SKIP_DIRS:
                    pruned.append(name)
            dirnames[:] = pruned
    return sorted(found)


def _find_git_garbage(root: Path) -> list[str]:
    git_entry = root / ".git"
    if not git_entry.is_dir():
        return []
    objects_dir = git_entry / "objects"
    if not objects_dir.is_dir():
        return []
    garbage: list[str] = []
    for bucket in sorted(objects_dir.iterdir()):
        if not bucket.is_dir():
            continue
        is_hex = len(bucket.name) == 2 and all(c in "0123456789abcdef" for c in bucket.name)
        if bucket.name != "pack" and not is_hex:
            continue
        try:
            with os.scandir(bucket) as entries:
                for entry in entries:
                    if entry.name.startswith(("tmp_obj_", "tmp_pack_")):
                        garbage.append(Path(entry.path).relative_to(root).as_posix())
        except OSError:
            pass
    return sorted(garbage)


def _find_large_tracked_files(
    root: Path,
    limit_bytes: int,
    ignore_patterns: tuple[str, ...],
) -> list[dict[str, object]]:
    if not (root / ".git").exists():
        return []
    try:
        completed = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            capture_output=True,
            check=False,
        )
    except FileNotFoundError:
        return []
    if completed.returncode != 0:
        return []
    large: list[dict[str, object]] = []
    for raw in completed.stdout.split(b"\0"):
        if not raw:
            continue
        rel = raw.decode("utf-8", errors="replace")
        if any(match_glob_path(rel, pat) for pat in ignore_patterns):
            continue
        path = root / rel
        if path.is_file() and not path.is_symlink():
            size = path.stat().st_size
            if size > limit_bytes:
                large.append({"path": rel, "bytes": size})
    return sorted(large, key=lambda item: (-int(item["bytes"]), str(item["path"])))


def _has_link_component(root: Path, target: Path) -> bool:
    norm = Path(os.path.normpath(target))
    if not norm.is_relative_to(root):
        return True
    cursor = root
    for part in norm.relative_to(root).parts:
        cursor = cursor / part
        if cursor.is_symlink() or is_junction_path(cursor):
            return True
    return False


def _is_safe_delete_target(root: Path, target: Path) -> bool:
    if not target.exists() and not target.is_symlink():
        return False
    if _has_link_component(root, target):
        return False
    resolved_target = target.resolve()
    return resolved_target.is_relative_to(root) and resolved_target != root


def prune_ephemeral(root: Path, config: DiskConfig) -> list[str]:
    """Remove only ``__pycache__``, configured ephemeral roots, and stray build entries."""
    resolved = Path(root).resolve()
    removed: list[str] = []
    for cache_dir in _find_pycache_dirs(resolved, config.pycache_roots):
        if _is_safe_delete_target(resolved, cache_dir):
            safe_rmtree(cache_dir)
            if not cache_dir.exists():
                removed.append(cache_dir.relative_to(resolved).as_posix())
    for rel in config.ephemeral_root_dirs:
        target = resolved / rel
        if _is_safe_delete_target(resolved, target):
            safe_rmtree(target)
            if not target.exists():
                removed.append(target.relative_to(resolved).as_posix())
    build_dir = resolved / config.build_dir
    if not _is_safe_delete_target(resolved, build_dir) or not build_dir.is_dir():
        return removed
    allowed = set(config.allowed_build_entries)
    for entry in sorted(build_dir.iterdir()):
        if entry.name not in allowed and _is_safe_delete_target(resolved, entry):
            safe_rmtree(entry)
            if not entry.exists():
                removed.append(entry.relative_to(resolved).as_posix())
    return removed


def _check_build_dir(resolved: Path, config: DiskConfig, report) -> tuple[int, list[str]]:
    build_dir = resolved / config.build_dir
    _, build_bytes, _ = _scan_dir_stats(build_dir)
    allowed_build = set(config.allowed_build_entries)
    stray_build: list[str] = []
    if build_dir.is_dir() and not _has_link_component(resolved, build_dir):
        for entry in sorted(build_dir.iterdir()):
            if entry.name in allowed_build:
                continue
            rel = entry.relative_to(resolved).as_posix()
            files, size, denied = _scan_dir_stats(entry)
            if denied and files == 0 and size == 0:
                report("acl_locked_build_stub", "info", rel, "empty ACL-locked legacy directory")
            else:
                stray_build.append(rel)
                report(
                    "stray_build_dir",
                    "warning",
                    rel,
                    f"Unexpected entry in {config.build_dir} (allowed: {', '.join(sorted(allowed_build))})",
                )
    if build_bytes > config.build_limit_mb * _MIB:
        report(
            "build_budget",
            "warning",
            config.build_dir,
            f"{config.build_dir} size {build_bytes / _MIB:.1f} MiB exceeds {config.build_limit_mb:.1f} MiB",
        )
    return build_bytes, stray_build


def _check_dir_budgets(resolved: Path, config: DiskConfig, report) -> None:
    for rel_dir, limit_mb in sorted(config.dir_budgets.items()):
        _, size_bytes, _ = _scan_dir_stats(resolved / rel_dir)
        if size_bytes > limit_mb * _MIB:
            report(
                "dir_budget",
                "warning",
                rel_dir,
                f"{rel_dir} size {size_bytes / _MIB:.1f} MiB exceeds {limit_mb:.1f} MiB",
            )


def check_disk(root: Path, config: DiskConfig) -> dict[str, object]:
    """Inspect build directory, budgets, caches, Git temp objects, and tracked file sizes."""
    resolved = Path(root).resolve()
    if config.mode == "off":
        return {
            "gate": "disk",
            "mode": "off",
            "skipped": True,
            "reason": "disabled by config",
            "warnings": 0,
            "blocking_warnings": 0,
            "baselined_warnings": 0,
            "info": 0,
            "checks": [],
            "metrics": {},
        }

    is_blocking = config.mode == "strict"
    checks: list[dict[str, object]] = []

    def report(rule: str, level: str, target: str, message: str) -> None:
        checks.append({
            "gate": "disk",
            "rule": rule,
            "level": level,
            "blocking": is_blocking if level == "warning" else False,
            "target": target,
            "fingerprint": f"disk|{rule}|{target}",
            "message": message,
        })

    build_bytes, stray_build = _check_build_dir(resolved, config, report)
    _check_dir_budgets(resolved, config, report)

    pycache_dirs = [p.relative_to(resolved).as_posix() for p in _find_pycache_dirs(resolved, config.pycache_roots)]
    for rel in pycache_dirs:
        report("pycache_pollution", "warning", rel, "Unexpected __pycache__; run Python with -B")

    ephemeral_hits = [rel for rel in config.ephemeral_root_dirs if (resolved / rel).exists()]
    for rel in ephemeral_hits:
        report("ephemeral_root_dir", "warning", rel, f"Unexpected root ephemeral directory '{rel}'")

    git_garbage = _find_git_garbage(resolved) if config.check_git_garbage else []
    for rel in git_garbage:
        report("git_garbage", "warning", rel, "Orphaned Git temp object; run 'git gc --prune=now'")

    large_tracked = _find_large_tracked_files(
        resolved, int(config.max_tracked_file_kb * _KIB), config.ignore_large_files,
    )
    for item in large_tracked:
        report(
            "large_tracked_file",
            "warning",
            str(item["path"]),
            f"Tracked file {int(item['bytes']) / _KIB:.1f} KiB exceeds {config.max_tracked_file_kb:.1f} KiB",
        )

    warnings = sum(1 for item in checks if item["level"] == "warning")
    blocking = sum(1 for item in checks if item["level"] == "warning" and item["blocking"])
    return {
        "gate": "disk",
        "mode": config.mode,
        "skipped": False,
        "warnings": warnings,
        "blocking_warnings": blocking,
        "baselined_warnings": 0,
        "info": len(checks) - warnings,
        "checks": checks,
        "metrics": {
            "build_mb": round(build_bytes / _MIB, 2),
            "stray_build": len(stray_build),
            "pycache": len(pycache_dirs),
            "ephemeral_root": len(ephemeral_hits),
            "git_garbage": len(git_garbage),
            "large_tracked": len(large_tracked),
        },
    }
