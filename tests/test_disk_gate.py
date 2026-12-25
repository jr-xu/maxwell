"""Tests for disk_gate checks and safe ephemeral pruning."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

from maxwell.config import DiskConfig, is_junction_path, safe_rmtree
from maxwell.disk_gate import check_disk, prune_ephemeral


def test_detects_stray_build_pycache_ephemeral_and_budget(tmp_path: Path) -> None:
    (tmp_path / ".build" / "pytest-cache").mkdir(parents=True)
    (tmp_path / ".build" / "stray").mkdir(parents=True)
    (tmp_path / ".build" / "stray" / "junk.bin").write_bytes(b"x" * 1024)
    (tmp_path / "src" / "__pycache__").mkdir(parents=True)
    (tmp_path / ".pytest_cache").mkdir(parents=True)
    (tmp_path / "data").mkdir(parents=True)
    (tmp_path / "data" / "keep.bin").write_bytes(b"y" * 2048)
    (tmp_path / ".venv").mkdir(parents=True)
    (tmp_path / ".venv" / "keep.txt").write_text("ok", encoding="utf-8")

    cfg = DiskConfig(dir_budgets={"data": 0.001})
    before = check_disk(tmp_path, cfg)
    rules = {c["rule"] for c in before["checks"] if c["level"] == "warning"}
    assert rules == {"stray_build_dir", "pycache_pollution", "ephemeral_root_dir", "dir_budget"}

    removed = prune_ephemeral(tmp_path, cfg)
    assert "src/__pycache__" in removed
    assert ".pytest_cache" in removed
    assert ".build/stray" in removed
    assert (tmp_path / "data" / "keep.bin").is_file()
    assert (tmp_path / ".venv" / "keep.txt").is_file()
    assert (tmp_path / ".build" / "pytest-cache").is_dir()


def test_detects_large_tracked_file_and_git_garbage(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "t@e"], cwd=tmp_path, check=True)
    big = tmp_path / "big.bin"
    big.write_bytes(b"a" * 2048)
    subprocess.run(["git", "add", "big.bin"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "big"], cwd=tmp_path, check=True, capture_output=True)
    garbage = tmp_path / ".git" / "objects" / "ab" / "tmp_obj_123"
    garbage.parent.mkdir(parents=True, exist_ok=True)
    garbage.write_bytes(b"tmp")

    res = check_disk(tmp_path, DiskConfig(max_tracked_file_kb=1.0))
    rules = {(c["rule"], c["target"]) for c in res["checks"] if c["level"] == "warning"}
    assert ("large_tracked_file", "big.bin") in rules
    assert ("git_garbage", ".git/objects/ab/tmp_obj_123") in rules


def test_disk_warn_mode_and_ignore_large_files(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "t@e"], cwd=tmp_path, check=True)
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "ok.bin").write_bytes(b"a" * 2048)
    (tmp_path / "new.bin").write_bytes(b"b" * 2048)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "files"], cwd=tmp_path, check=True, capture_output=True)

    res = check_disk(
        tmp_path,
        DiskConfig(mode="warn", max_tracked_file_kb=1.0, ignore_large_files=("assets/**",)),
    )
    assert res["warnings"] == 1
    assert res["blocking_warnings"] == 0
    assert res["checks"][0]["target"] == "new.bin"


def test_prune_guards_root_escape_venv_and_junctions(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "keep.txt"
    sentinel.write_text("do not delete", encoding="utf-8")
    (repo / ".venv" / "pkg" / "__pycache__").mkdir(parents=True)
    (repo / "src" / "__pycache__").mkdir(parents=True)
    src_keep = repo / "src" / "keep.py"
    src_keep.write_text("X = 1\n", encoding="utf-8")

    # build_dir='.' and ephemeral_root_dirs=['..'] must NEVER wipe repo root or parent.
    # pycache_roots=['.'] must skip .venv!
    cfg = DiskConfig(build_dir=".", ephemeral_root_dirs=("..",), pycache_roots=(".",))
    removed = prune_ephemeral(repo, cfg)
    assert removed == ["src/__pycache__"]
    assert (repo / ".venv" / "pkg" / "__pycache__").is_dir()
    assert sentinel.is_file()

    if sys.platform == "win32":
        build_dir = repo / ".build"
        build_dir.mkdir()
        ext_junc = build_dir / "ext_link"
        in_junc = build_dir / "in_link"
        subprocess.run(["cmd", "/c", "mklink", "/J", str(ext_junc), str(outside)], check=True, capture_output=True)
        subprocess.run(["cmd", "/c", "mklink", "/J", str(in_junc), str(repo / "src")], check=True, capture_output=True)
        try:
            # Verify Python 3.11 fallback (no os.path.isjunction) still detects junctions
            monkeypatch.delattr(os.path, "isjunction", raising=False)
            assert is_junction_path(ext_junc) is True
            assert is_junction_path(in_junc) is True
            assert is_junction_path(repo / "src") is False
            safe_rmtree(ext_junc)
            prune_ephemeral(repo, DiskConfig(ephemeral_root_dirs=(".build/in_link/nested",)))
            assert sentinel.is_file()
            assert src_keep.is_file()
        finally:
            subprocess.run(["cmd", "/c", "rmdir", str(ext_junc)], check=True, capture_output=True)
            subprocess.run(["cmd", "/c", "rmdir", str(in_junc)], check=True, capture_output=True)
    else:
        build_dir = repo / ".build"
        build_dir.mkdir()
        ext_link = build_dir / "ext_link"
        in_link = build_dir / "in_link"
        ext_link.symlink_to(outside, target_is_directory=True)
        in_link.symlink_to(repo / "src", target_is_directory=True)
        prune_ephemeral(repo, DiskConfig(ephemeral_root_dirs=(".build/in_link/nested",)))
        assert sentinel.is_file()
        assert src_keep.is_file()
