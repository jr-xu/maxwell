"""End-to-end tests for the generated reference-transaction Git hook."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

from maxwell.cli import main


_ACK_RE = re.compile(r"MAIN_CHECKLIST_ACK=([0-9a-f]{12})")


def _find_sh() -> str | None:
    git_exe = shutil.which("git")
    if git_exe is not None:
        candidate = Path(git_exe).resolve().parent.parent / "usr" / "bin" / "sh.exe"
        if candidate.is_file():
            return str(candidate)
    return shutil.which("sh")


def _run_git(cwd: Path, *args: str, extra_env: dict[str, str] | None = None, input_text: str | None = None):
    env = {k: v for k, v in os.environ.items() if k != "MAIN_CHECKLIST_ACK"}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["MAXWELL_BIN"] = ""
    if extra_env:
        env.update(extra_env)
    run_kwargs: dict[str, object] = {}
    if sys.platform == "win32":
        run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        run_kwargs["start_new_session"] = True
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        input=input_text.encode("utf-8") if input_text is not None else None,
        capture_output=True,
        env=env,
        check=False,
        **run_kwargs,
    )
    return subprocess.CompletedProcess(
        res.args,
        res.returncode,
        res.stdout.decode("utf-8", errors="replace"),
        res.stderr.decode("utf-8", errors="replace"),
    )


def _make_runner_shim(tmp_path: Path) -> Path:
    shim = tmp_path / "maxwell-bin"
    py_posix = Path(sys.executable).resolve().as_posix()
    shim.write_text(f'#!/bin/sh\nexec "{py_posix}" -B -m maxwell "$@"\n', encoding="utf-8", newline="\n")
    if sys.platform != "win32":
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
    base_env = {"MAXWELL_BIN": str(shim)}
    oid0 = _run_git(repo, "rev-parse", "refs/heads/main").stdout.strip()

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
    assert "maxwell gate failed" in combined_block
    assert "unexpected_md" in combined_block
    assert _run_git(repo, "rev-parse", "refs/heads/main").stdout.strip() == oid0
    _run_git(repo, "rm", "-f", "PLAN.md")

    # Protected file highlight + two-step ack + stale ack rejection
    (repo / "AGENTS.md").write_text("# Agents v2\n", encoding="utf-8", newline="\n")
    _run_git(repo, "add", "AGENTS.md")
    r_first = _run_git(repo, "commit", "-m", "update agents", extra_env=base_env)
    comb_first = r_first.stdout + "\n" + r_first.stderr
    assert r_first.returncode != 0
    assert "[WARNING] Protected core file(s) modified: AGENTS.md" in comb_first
    match = _ACK_RE.search(comb_first)
    assert match is not None
    tree1 = match.group(1)

    r_ok = _run_git(repo, "commit", "-m", "update agents", extra_env={**base_env, "MAIN_CHECKLIST_ACK": tree1})
    assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr
    assert "[WARNING] Protected core file(s) modified: AGENTS.md" in (r_ok.stdout + r_ok.stderr)
    oid1 = _run_git(repo, "rev-parse", "refs/heads/main").stdout.strip()
    assert oid1 != oid0

    (repo / "README.md").write_text("# Demo v2\n", encoding="utf-8", newline="\n")
    _run_git(repo, "add", "README.md")
    r_stale = _run_git(repo, "commit", "-m", "readme", extra_env={**base_env, "MAIN_CHECKLIST_ACK": tree1})
    assert r_stale.returncode != 0
    m2 = _ACK_RE.search(r_stale.stdout + "\n" + r_stale.stderr)
    assert m2 is not None and m2.group(1) != tree1
    assert _run_git(repo, "commit", "-m", "readme", extra_env={**base_env, "MAIN_CHECKLIST_ACK": m2.group(1)}).returncode == 0

    wt = tmp_path / "wt-test"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", str(wt), "-b", "feat/wt"], check=True, capture_output=True)
    try:
        (wt / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8", newline="\n")
        _run_git(wt, "add", "src/app.py")
        assert _run_git(wt, "commit", "-m", "wt commit", extra_env=base_env).returncode == 0
        r_ff = _run_git(repo, "merge", "--ff-only", "feat/wt", extra_env=base_env)
        assert r_ff.returncode != 0
        m3 = _ACK_RE.search(r_ff.stdout + "\n" + r_ff.stderr)
        assert m3 is not None
        _run_git(repo, "reset", "--hard", "HEAD")
        r_ff_ok = _run_git(repo, "merge", "--ff-only", "feat/wt", extra_env={**base_env, "MAIN_CHECKLIST_ACK": m3.group(1)})
        assert r_ff_ok.returncode == 0, r_ff_ok.stdout + r_ff_ok.stderr
    finally:
        subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)], check=False)


def test_hook_works_on_non_python_repo_and_multi_branch_and_corrupt_config(tmp_path: Path) -> None:
    repo = tmp_path / "jsrepo"
    _bootstrap_repo(repo, python_repo=False)
    shim = _make_runner_shim(tmp_path)
    base_env = {"MAXWELL_BIN": str(shim)}

    (repo / "index.js").write_text("export const v = 2;\n", encoding="utf-8", newline="\n")
    _run_git(repo, "add", "index.js")
    r1 = _run_git(repo, "commit", "-m", "bump js", extra_env=base_env)
    assert r1.returncode != 0
    m = _ACK_RE.search(r1.stdout + "\n" + r1.stderr)
    assert m is not None
    assert _run_git(repo, "commit", "-m", "bump js", extra_env={**base_env, "MAIN_CHECKLIST_ACK": m.group(1)}).returncode == 0

    # Multi-branch atomic transaction checks ALL configured protected branches
    (repo / "maxwell.toml").write_text(
        '[docs]\nallowed_md = ["AGENTS.md", "README.md", "doc/*.md"]\n'
        '[code]\nmode = "off"\n'
        '[main_gate]\nbranches = ["main", "release"]\nprotected_files = ["AGENTS.md"]\n',
        encoding="utf-8",
        newline="\n",
    )
    _run_git(repo, "add", "maxwell.toml")
    r_cfg = _run_git(repo, "commit", "-m", "multi-branch", extra_env=base_env)
    m_cfg = _ACK_RE.search(r_cfg.stdout + "\n" + r_cfg.stderr)
    assert m_cfg is not None
    assert _run_git(repo, "commit", "-m", "multi-branch", extra_env={**base_env, "MAIN_CHECKLIST_ACK": m_cfg.group(1)}).returncode == 0
    assert main(["install-hook", str(repo)]) == 0
    _run_git(repo, "branch", "release", "HEAD")

    # Create target commit on dev touching AGENTS.md
    _run_git(repo, "checkout", "dev")
    (repo / "AGENTS.md").write_text("# Changed on dev\n", encoding="utf-8", newline="\n")
    _run_git(repo, "add", "AGENTS.md")
    assert _run_git(repo, "commit", "-m", "dev agents", extra_env=base_env).returncode == 0
    dev_oid = _run_git(repo, "rev-parse", "dev").stdout.strip()
    _run_git(repo, "checkout", "main")
    main_oid_before = _run_git(repo, "rev-parse", "main").stdout.strip()
    rel_oid_before = _run_git(repo, "rev-parse", "release").stdout.strip()

    tx = f"update refs/heads/main {dev_oid}\nupdate refs/heads/release {dev_oid}\n"
    r_tx = _run_git(repo, "update-ref", "--stdin", extra_env=base_env, input_text=tx)
    comb_tx = r_tx.stdout + "\n" + r_tx.stderr
    assert r_tx.returncode != 0
    assert "refs/heads/main" in comb_tx and "refs/heads/release" in comb_tx
    assert "[WARNING] Protected core file(s) modified: AGENTS.md" in comb_tx
    assert _run_git(repo, "rev-parse", "main").stdout.strip() == main_oid_before
    assert _run_git(repo, "rev-parse", "release").stdout.strip() == rel_oid_before

    # Corrupt TOML fails closed
    (repo / "maxwell.toml").write_text("[broken\n", encoding="utf-8", newline="\n")
    (repo / "x.txt").write_text("x\n", encoding="utf-8", newline="\n")
    _run_git(repo, "add", "x.txt")
    r_corrupt = _run_git(repo, "commit", "-m", "corrupt", extra_env=base_env)
    assert r_corrupt.returncode != 0
    assert "maxwell: error:" in (r_corrupt.stdout + "\n" + r_corrupt.stderr)


def test_hook_main_gate_policy_toggles(tmp_path: Path) -> None:
    repo = tmp_path / "policy"
    _bootstrap_repo(repo, python_repo=False)
    shim = _make_runner_shim(tmp_path)
    base_env = {"MAXWELL_BIN": str(shim)}

    def write_policy(extra: str) -> None:
        (repo / "maxwell.toml").write_text(
            '[docs]\nallowed_md = ["AGENTS.md", "README.md", "doc/*.md"]\n'
            '[code]\nmode = "off"\n'
            f'[main_gate]\n{extra}\n',
            encoding="utf-8",
            newline="\n",
        )

    write_policy("enabled = false")
    (repo / "a.txt").write_text("1\n", encoding="utf-8")
    _run_git(repo, "add", "a.txt")
    assert _run_git(repo, "commit", "-m", "disabled", extra_env=base_env).returncode == 0

    write_policy("enabled = true\nrequire_checklist = false")
    (repo / "b.txt").write_text("2\n", encoding="utf-8")
    _run_git(repo, "add", "b.txt")
    assert _run_git(repo, "commit", "-m", "no-checklist", extra_env=base_env).returncode == 0

    write_policy('enabled = true\nrequire_checklist = true\nallow_agent_ack = true\nack_env_var = "CUSTOM_ACK"')
    (repo / "c.txt").write_text("3\n", encoding="utf-8")
    _run_git(repo, "add", "c.txt")
    r3 = _run_git(repo, "commit", "-m", "custom-ack", extra_env=base_env)
    comb3 = r3.stdout + "\n" + r3.stderr
    assert r3.returncode != 0
    m = re.search(r"CUSTOM_ACK=([0-9a-f]{12})", comb3)
    assert m is not None
    assert _run_git(repo, "commit", "-m", "custom-ack", extra_env={**base_env, "CUSTOM_ACK": m.group(1)}).returncode == 0

    write_policy("enabled = true\nrequire_checklist = true\nallow_agent_ack = false")
    (repo / "d.txt").write_text("4\n", encoding="utf-8")
    _run_git(repo, "add", "d.txt")
    valid_d_tree = _run_git(repo, "write-tree").stdout.strip()[:12]
    r4 = _run_git(repo, "commit", "-m", "no-ack", extra_env={**base_env, "MAIN_CHECKLIST_ACK": valid_d_tree})
    assert r4.returncode != 0
    assert "non-interactive ack is disabled" in (r4.stdout + "\n" + r4.stderr)

    write_policy(
        'enabled = true\nrequire_checklist = true\nallow_agent_ack = true\n'
        'protected_files_require_tty = true\nprotected_files = ["AGENTS.md"]'
    )
    (repo / "AGENTS.md").write_text("# Modified\n", encoding="utf-8")
    _run_git(repo, "add", "AGENTS.md")
    valid_agents_tree = _run_git(repo, "write-tree").stdout.strip()[:12]
    r5 = _run_git(repo, "commit", "-m", "protected-tty", extra_env={**base_env, "MAIN_CHECKLIST_ACK": valid_agents_tree})
    comb5 = r5.stdout + "\n" + r5.stderr
    assert r5.returncode != 0
    assert "interactive terminal confirmation is required" in comb5
    assert "MAIN_CHECKLIST_ACK=" not in comb5


def test_hook_blocks_rename_bypass_symref_case_alias_and_runs_githooks(tmp_path: Path) -> None:
    repo = tmp_path / "bypasses"
    _bootstrap_repo(repo, python_repo=False)
    shim = _make_runner_shim(tmp_path)
    base_env = {"MAXWELL_BIN": str(shim)}

    # Install githooks from a subdirectory -> must land at repo toplevel and fire on commit
    sub = repo / "nested" / "dir"
    sub.mkdir(parents=True)
    assert main(["install-hook", str(sub), "--hooks-path", "githooks"]) == 0
    assert (repo / ".githooks" / "reference-transaction").is_file()
    assert not (sub / ".githooks").exists()

    (repo / "maxwell.toml").write_text(
        '[docs]\nallowed_md = ["AGENTS.md", "AGENTS.md.bak", "README.md", "doc/*.md"]\n'
        '[code]\nmode = "off"\n'
        '[main_gate]\nbranches = ["main"]\nprotected_files = ["AGENTS.md"]\n'
        'protected_files_require_tty = true\n',
        encoding="utf-8",
        newline="\n",
    )
    _run_git(repo, "add", "maxwell.toml")
    cfg_tree = _run_git(repo, "write-tree").stdout.strip()[:12]
    assert _run_git(repo, "commit", "-m", "cfg", extra_env={**base_env, "MAIN_CHECKLIST_ACK": cfg_tree}).returncode == 0

    # Rename bypass: git mv AGENTS.md AGENTS.md.bak must still trigger protected_files_require_tty
    _run_git(repo, "mv", "AGENTS.md", "AGENTS.md.bak")
    mv_tree = _run_git(repo, "write-tree").stdout.strip()[:12]
    r_mv = _run_git(repo, "commit", "-m", "rename agents", extra_env={**base_env, "MAIN_CHECKLIST_ACK": mv_tree})
    comb_mv = r_mv.stdout + "\n" + r_mv.stderr
    assert r_mv.returncode != 0
    assert "AGENTS.md" in comb_mv
    assert "interactive terminal confirmation is required" in comb_mv

    # Symbolic-ref bypass must fail closed
    r_sym = _run_git(repo, "symbolic-ref", "refs/heads/main", "refs/heads/dev", extra_env=base_env)
    assert r_sym.returncode != 0
    assert "symbolic-ref update on protected branch" in (r_sym.stdout + "\n" + r_sym.stderr)

    # Case-insensitive loose-ref alias bypass when core.ignorecase=true
    _run_git(repo, "config", "--local", "core.ignorecase", "true")
    dev_oid = _run_git(repo, "rev-parse", "refs/heads/dev").stdout.strip()
    _run_git(repo, "checkout", "dev")
    (repo / "extra.txt").write_text("x\n", encoding="utf-8", newline="\n")
    _run_git(repo, "add", "extra.txt")
    assert _run_git(repo, "commit", "-m", "dev extra", extra_env=base_env).returncode == 0
    new_dev = _run_git(repo, "rev-parse", "refs/heads/dev").stdout.strip()
    assert new_dev != dev_oid
    r_case = _run_git(repo, "update-ref", "refs/heads/MAIN", new_dev, extra_env=base_env)
    assert r_case.returncode != 0
    assert "MAIN" in (r_case.stdout + "\n" + r_case.stderr)


def test_hook_detects_non_ascii_protected_file(tmp_path: Path) -> None:
    repo = tmp_path / "unicode"
    _bootstrap_repo(repo, python_repo=False)
    shim = _make_runner_shim(tmp_path)
    base_env = {"MAXWELL_BIN": str(shim)}

    (repo / "maxwell.toml").write_text(
        '[docs]\nallowed_md = ["AGENTS.md", "README.md", "doc/*.md", "架构.md"]\n'
        '[code]\nmode = "off"\n'
        '[main_gate]\nbranches = ["main"]\nprotected_files = ["架构.md"]\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo / "架构.md").write_text("# 架构\n", encoding="utf-8", newline="\n")
    _run_git(repo, "add", "maxwell.toml", "架构.md")
    r_first = _run_git(repo, "commit", "-m", "add unicode protected file", extra_env=base_env)
    comb_first = r_first.stdout + "\n" + r_first.stderr
    assert r_first.returncode != 0
    assert "[WARNING] Protected core file(s) modified: 架构.md" in comb_first
    match = _ACK_RE.search(comb_first)
    assert match is not None
    r_ok = _run_git(
        repo,
        "commit",
        "-m",
        "add unicode protected file",
        extra_env={**base_env, "MAIN_CHECKLIST_ACK": match.group(1)},
    )
    assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr
    assert "[WARNING] Protected core file(s) modified: 架构.md" in (r_ok.stdout + r_ok.stderr)

    # Modify existing non-ASCII protected file (covers git diff path, not just diff-tree)
    (repo / "架构.md").write_text("# 架构 v2\n", encoding="utf-8", newline="\n")
    _run_git(repo, "add", "架构.md")
    r_mod = _run_git(repo, "commit", "-m", "update unicode protected file", extra_env=base_env)
    comb_mod = r_mod.stdout + "\n" + r_mod.stderr
    assert r_mod.returncode != 0
    assert "[WARNING] Protected core file(s) modified: 架构.md" in comb_mod
