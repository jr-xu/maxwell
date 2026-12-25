"""Disk hygiene checks and safe ephemeral-artifact pruning."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
import subprocess

from repo_guard.config import DiskConfig, match_glob_path


_MIB = 1024 * 1024
_KIB = 1024


def _scan_dir_stats(path: Path) -> tuple[int, int, bool]:
    if not path.exists():
        return (0, 0, False)
    if path.is_file() or path.is_symlink():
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
                            if not os.path.isjunction(entry.path):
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
        if not base.is_dir():
            continue
        for dirpath, dirnames, _ in os.walk(base, topdown=True):
            if "__pycache__" in dirnames:
                found.append(Path(dirpath) / "__pycache__")
                dirnames.remove("__pycache__")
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
        if bucket.name == "pack" or is_hex:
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
    completed = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        capture_output=True,
        check=False,
    )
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


def _on_rm_error(func, path: str, _exc) -> None:
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def _safe_remove(path: Path) -> None:
    if not path.exists() and not path.is_symlink():
        return
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, onexc=_on_rm_error)
    else:
        os.chmod(path, stat.S_IWRITE)
        path.unlink(missing_ok=True)


def prune_ephemeral(root: Path, config: DiskConfig) -> list[str]:
    """Remove only ``__pycache__``, configured ephemeral roots, and stray build entries."""
    resolved = Path(root).resolve()
    removed: list[str] = []
    for cache_dir in _find_pycache_dirs(resolved, config.pycache_roots):
        _safe_remove(cache_dir)
        if not cache_dir.exists():
            removed.append(cache_dir.relative_to(resolved).as_posix())
    for rel in config.ephemeral_root_dirs:
        target = resolved / rel
        if target.exists() and not target.is_symlink():
            _safe_remove(target)
            if not target.exists():
                removed.append(rel)
    build_dir = resolved / config.build_dir
    allowed = set(config.allowed_build_entries)
    if build_dir.is_dir() and not build_dir.is_symlink():
        for entry in sorted(build_dir.iterdir()):
            if entry.name not in allowed:
                _safe_remove(entry)
                if not entry.exists():
                    removed.append(entry.relative_to(resolved).as_posix())
    return removed


def check_disk(root: Path, config: DiskConfig) -> dict[str, object]:
    """Inspect build directory, budgets, caches, Git temp objects, and tracked file sizes."""
    resolved = Path(root).resolve()
    effective_mode = "off" if not config.enabled else config.mode
    if effective_mode == "off":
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

    is_blocking = effective_mode == "strict"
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

    build_dir = resolved / config.build_dir
    _, build_bytes, _ = _scan_dir_stats(build_dir)
    allowed_build = set(config.allowed_build_entries)
    stray_build: list[str] = []
    if build_dir.is_dir():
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

    for rel_dir, limit_mb in sorted(config.dir_budgets.items()):
        _, size_bytes, _ = _scan_dir_stats(resolved / rel_dir)
        if size_bytes > limit_mb * _MIB:
            report(
                "dir_budget",
                "warning",
                rel_dir,
                f"{rel_dir} size {size_bytes / _MIB:.1f} MiB exceeds {limit_mb:.1f} MiB",
            )

    pycache_dirs = [p.relative_to(resolved).as_posix() for p in _find_pycache_dirs(resolved, config.pycache_roots)]
    for rel in pycache_dirs:
        report("pycache_pollution", "warning", rel, "Unexpected __pycache__; run Python with -B")

    ephemeral_hits: list[str] = []
    for rel in config.ephemeral_root_dirs:
        if (resolved / rel).exists():
            ephemeral_hits.append(rel)
            report("ephemeral_root_dir", "warning", rel, f"Unexpected root ephemeral directory '{rel}'")

    git_garbage = _find_git_garbage(resolved) if config.check_git_garbage else []
    for rel in git_garbage:
        report("git_garbage", "warning", rel, "Orphaned Git temp object; run 'git gc --prune=now'")

    large_tracked = _find_large_tracked_files(
        resolved,
        int(config.max_tracked_file_kb * _KIB),
        config.ignore_large_files,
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
    info_count = len(checks) - warnings
    return {
        "gate": "disk",
        "mode": effective_mode,
        "skipped": False,
        "warnings": warnings,
        "blocking_warnings": blocking,
        "baselined_warnings": 0,
        "info": info_count,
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
