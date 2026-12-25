"""End-to-end tests for the generated reference-transaction Git hook."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

from repo_guard.cli import main


_ACK_RE = re.compile(r"MAIN_CHECKLIST_ACK=([0-9a-f]{12})")


def _find_sh() -> str | None:
    git_exe = shutil.which("git")
    if git_exe is not None:
        candidate = Path(git_exe).resolve().parent.parent / "usr" / "bin" / "sh.exe"
        if candidate.is_file():
            return str(candidate)
    return shutil.which("sh")


def _run_git(cwd: Path, *args: str, extra_env: dict[str, str] | None = None):
    env = {k: v for k, v in os.environ.items() if k != "MAIN_CHECKLIST_ACK"}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["REPO_GUARD_BIN"] = ""
    # Prefer invoking current test interpreter via virtual env lookup or explicit script wrapper
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )


def _make_runner_shim(tmp_path: Path) -> Path:
    shim = tmp_path / ("repo-guard.cmd" if sys.platform == "win32" else "repo-guard")
    if sys.platform == "win32":
        shim_sh = tmp_path / "repo-guard-bin"
        py_posix = Path(sys.executable).resolve().as_posix()
        shim_sh.write_text(f'#!/bin/sh\nexec "{py_posix}" -B -m repo_guard "$@"\n', encoding="utf-8", newline="\n")
        return shim_sh
    shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" -B -m repo_guard "$@"\n', encoding="utf-8", newline="\n")
    os.chmod(shim, 0o755)
    return shim


def _bootstrap_repo(repo: Path, *, python_repo: bool) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    (repo / ".gitignore").write_text(".venv/\n.build/\n__pycache__/\n", encoding="utf-8", newline="\n")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8", newline="\n")
    if python_repo:
        (repo / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8", newline="\n")
        (repo / "src").mkdir()
        (repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8", newline="\n")
    else:
        (repo / "index.js").write_text("export const v = 1;\n", encoding="utf-8", newline="\n")
    assert main(["init", str(repo), "--no-hook"]) == 0
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "branch", "dev"], cwd=repo, check=True)
    assert main(["install-hook", str(repo)]) == 0


def test_hook_bytes_and_shell_syntax(tmp_path: Path) -> None:
    repo = tmp_path / "syntax"
    _bootstrap_repo(repo, python_repo=True)
    hook = repo / ".git" / "hooks" / "reference-transaction"
    raw = hook.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in raw
    assert raw.startswith(b"#!/bin/sh\n")
    sh = _find_sh()
    if sh is None:
        pytest.skip("POSIX sh not available")
    res = subprocess.run([sh, "-n", str(hook)], capture_output=True, check=False)
    assert res.returncode == 0, res.stderr.decode("utf-8", "replace")


def test_hook_enforces_gates_protected_files_ack_and_worktree(tmp_path: Path) -> None:
    repo = tmp_path / "pyrepo"
    _bootstrap_repo(repo, python_repo=True)
    shim = _make_runner_shim(tmp_path)
    base_env = {"REPO_GUARD_BIN": str(shim)}
    oid0 = _run_git(repo, "rev-parse", "refs/heads/main").stdout.strip()

    # Safe housekeeping & non-main commit
    for args in (("pack-refs", "--all"), ("gc",), ("reset", "--hard", "HEAD")):
        rs = _run_git(repo, *args, extra_env=base_env)
        assert rs.returncode == 0, rs.stderr
    _run_git(repo, "checkout", "dev")
    (repo / "dev.txt").write_text("dev\n", encoding="utf-8", newline="\n")
    _run_git(repo, "add", "dev.txt")
    assert _run_git(repo, "commit", "-m", "dev", extra_env=base_env).returncode == 0
    _run_git(repo, "checkout", "main")

    # Mechanical gate hard block even with valid tree ack
    (repo / "PLAN.md").write_text("# forbidden\n", encoding="utf-8", newline="\n")
    _run_git(repo, "add", "PLAN.md")
    idx_tree = _run_git(repo, "write-tree").stdout.strip()[:12]
    r_block = _run_git(repo, "commit", "-m", "stray", extra_env={**base_env, "MAIN_CHECKLIST_ACK": idx_tree})
    combined_block = r_block.stdout + "\n" + r_block.stderr
    assert r_block.returncode != 0
    assert "repo-guard 机械门禁失败" in combined_block
    assert "unexpected_md" in combined_block
    assert _run_git(repo, "rev-parse", "refs/heads/main").stdout.strip() == oid0
    _run_git(repo, "rm", "-f", "PLAN.md")

    # Protected file highlight + two-step ack + stale ack rejection
    (repo / "AGENTS.md").write_text("# Agents v2\n", encoding="utf-8", newline="\n")
    _run_git(repo, "add", "AGENTS.md")
    r_first = _run_git(repo, "commit", "-m", "update agents", extra_env=base_env)
    comb_first = r_first.stdout + "\n" + r_first.stderr
    assert r_first.returncode != 0
    assert "[重要提醒]" in comb_first and "AGENTS.md" in comb_first
    match = _ACK_RE.search(comb_first)
    assert match is not None
    tree1 = match.group(1)

    r_ok = _run_git(repo, "commit", "-m", "update agents", extra_env={**base_env, "MAIN_CHECKLIST_ACK": tree1})
    assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr
    assert "[重要提醒]" in (r_ok.stdout + r_ok.stderr)
    oid1 = _run_git(repo, "rev-parse", "refs/heads/main").stdout.strip()
    assert oid1 != oid0

    # Stale ack must fail on different content
    (repo / "README.md").write_text("# Demo v2\n", encoding="utf-8", newline="\n")
    _run_git(repo, "add", "README.md")
    r_stale = _run_git(repo, "commit", "-m", "readme", extra_env={**base_env, "MAIN_CHECKLIST_ACK": tree1})
    assert r_stale.returncode != 0
    m2 = _ACK_RE.search(r_stale.stdout + "\n" + r_stale.stderr)
    assert m2 is not None and m2.group(1) != tree1
    assert _run_git(repo, "commit", "-m", "readme", extra_env={**base_env, "MAIN_CHECKLIST_ACK": m2.group(1)}).returncode == 0

    # Linked worktree commit targeting main still works through shared hook
    wt = tmp_path / "wt-test"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", str(wt), "-b", "feat/wt"], check=True, capture_output=True)
    try:
        (wt / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8", newline="\n")
        _run_git(wt, "add", "src/app.py")
        assert _run_git(wt, "commit", "-m", "wt commit", extra_env=base_env).returncode == 0
        # Merging feat/wt into main triggers hook and succeeds with ack
        r_ff = _run_git(repo, "merge", "--ff-only", "feat/wt", extra_env=base_env)
        assert r_ff.returncode != 0
        m3 = _ACK_RE.search(r_ff.stdout + "\n" + r_ff.stderr)
        assert m3 is not None
        _run_git(repo, "reset", "--hard", "HEAD")
        r_ff_ok = _run_git(repo, "merge", "--ff-only", "feat/wt", extra_env={**base_env, "MAIN_CHECKLIST_ACK": m3.group(1)})
        assert r_ff_ok.returncode == 0, r_ff_ok.stdout + r_ff_ok.stderr
    finally:
        subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)], check=False)


def test_hook_works_on_non_python_repo(tmp_path: Path) -> None:
    repo = tmp_path / "jsrepo"
    _bootstrap_repo(repo, python_repo=False)
    shim = _make_runner_shim(tmp_path)
    base_env = {"REPO_GUARD_BIN": str(shim)}

    (repo / "index.js").write_text("export const v = 2;\n", encoding="utf-8", newline="\n")
    _run_git(repo, "add", "index.js")
    r1 = _run_git(repo, "commit", "-m", "bump js", extra_env=base_env)
    assert r1.returncode != 0
    m = _ACK_RE.search(r1.stdout + "\n" + r1.stderr)
    assert m is not None
    r2 = _run_git(repo, "commit", "-m", "bump js", extra_env={**base_env, "MAIN_CHECKLIST_ACK": m.group(1)})
    assert r2.returncode == 0, r2.stdout + r2.stderr


def test_hook_main_gate_policy_toggles(tmp_path: Path) -> None:
    repo = tmp_path / "policy"
    _bootstrap_repo(repo, python_repo=False)
    shim = _make_runner_shim(tmp_path)
    base_env = {"REPO_GUARD_BIN": str(shim)}

    def write_policy(extra: str) -> None:
        (repo / "repo_guard.toml").write_text(
            '[docs]\nallowed_md = ["AGENTS.md", "README.md", "doc/*.md"]\n'
            '[code]\nmode = "off"\n'
            f'[main_gate]\n{extra}\n',
            encoding="utf-8",
            newline="\n",
        )

    # 1. enabled = false -> bypasses hook cleanly
    write_policy("enabled = false")
    (repo / "a.txt").write_text("1\n", encoding="utf-8")
    _run_git(repo, "add", "a.txt")
    assert _run_git(repo, "commit", "-m", "disabled", extra_env=base_env).returncode == 0

    # 2. require_checklist = false -> runs gates but skips checklist prompt
    write_policy("enabled = true\nrequire_checklist = false")
    (repo / "b.txt").write_text("2\n", encoding="utf-8")
    _run_git(repo, "add", "b.txt")
    assert _run_git(repo, "commit", "-m", "no-checklist", extra_env=base_env).returncode == 0

    # 3. custom ack_env_var
    write_policy('enabled = true\nrequire_checklist = true\nallow_agent_ack = true\nack_env_var = "CUSTOM_ACK"')
    (repo / "c.txt").write_text("3\n", encoding="utf-8")
    _run_git(repo, "add", "c.txt")
    r3 = _run_git(repo, "commit", "-m", "custom-ack", extra_env=base_env)
    comb3 = r3.stdout + "\n" + r3.stderr
    assert r3.returncode != 0
    m = re.search(r"CUSTOM_ACK=([0-9a-f]{12})", comb3)
    assert m is not None
    assert _run_git(repo, "commit", "-m", "custom-ack", extra_env={**base_env, "CUSTOM_ACK": m.group(1)}).returncode == 0

    # 4. allow_agent_ack = false -> rejects even matching tree hash in non-interactive env
    write_policy("enabled = true\nrequire_checklist = true\nallow_agent_ack = false")
    (repo / "d.txt").write_text("4\n", encoding="utf-8")
    _run_git(repo, "add", "d.txt")
    r4 = _run_git(repo, "commit", "-m", "no-ack", extra_env={**base_env, "MAIN_CHECKLIST_ACK": m.group(1)})
    assert r4.returncode != 0
    assert "已禁用非交互确认" in (r4.stdout + "\n" + r4.stderr)

    # 5. protected_files_require_tty = true -> normal file allows ack, protected file requires tty
    write_policy(
        'enabled = true\nrequire_checklist = true\nallow_agent_ack = true\n'
        'protected_files_require_tty = true\nprotected_files = ["AGENTS.md"]'
    )
    (repo / "AGENTS.md").write_text("# Modified\n", encoding="utf-8")
    _run_git(repo, "add", "AGENTS.md")
    r5 = _run_git(repo, "commit", "-m", "protected-tty", extra_env=base_env)
    comb5 = r5.stdout + "\n" + r5.stderr
    assert r5.returncode != 0
    assert "须在交互式终端人工确认" in comb5
    assert "MAIN_CHECKLIST_ACK=" not in comb5
