"""Render and install fast, fail-closed POSIX ``reference-transaction`` hooks."""

from __future__ import annotations

import os
from pathlib import Path
import stat
import subprocess
import sys

from maxwell.config import MainGateConfig


def _branch_case_arms(branches: tuple[str, ...], *, lower: bool = False) -> str:
    refs = [f"refs/heads/{name.removeprefix('refs/heads/')}" for name in branches if name.strip()]
    if not refs:
        refs = ["refs/heads/main"]
    if lower:
        refs = [ref.lower() for ref in refs]
    return "|".join(refs)


_HOOK_TEMPLATE = """#!/bin/sh
set -eu

# Intercept only the prepared phase so non-zero exit aborts the ref transaction atomically.
if [ "${1:-}" != "prepared" ]; then
  exit 0
fi

IGNORE_CASE="$(git config --bool core.ignorecase 2>/dev/null || echo false)"
UPDATES=""
while read -r OLD_OID NEW_OID REF_NAME || [ -n "${REF_NAME:-}" ]; do
  case "$REF_NAME" in
    [rR][eE][fF][sS]/[hH][eE][aA][dD][sS]/*) ;;
    *) continue ;;
  esac
  if [ "$IGNORE_CASE" = "true" ]; then
    MATCH_REF="$(printf '%s' "$REF_NAME" | tr '[:upper:]' '[:lower:]')"
    case "$MATCH_REF" in
      __BRANCH_PATTERN_LOWER__) ;;
      *) continue ;;
    esac
  else
    case "$REF_NAME" in
      __BRANCH_PATTERN__) ;;
      *) continue ;;
    esac
  fi
  # Block symbolic-ref mutations targeting a protected branch.
  case "$NEW_OID" in
    ref:*)
      echo "maxwell: error: symbolic-ref update on protected branch '$REF_NAME' ($NEW_OID) is blocked." >&2
      exit 1
      ;;
  esac
  # Skip all-zero new OID (ref deletion or loose-ref pruning by pack-refs/gc).
  case "$NEW_OID" in
    ""|*[!0]*) ;;
    *) continue ;;
  esac
  CURRENT_OID="$(git rev-parse --verify -q "$REF_NAME" 2>/dev/null || true)"
  if [ "$OLD_OID" = "$NEW_OID" ] || [ "$NEW_OID" = "$CURRENT_OID" ]; then
    continue
  fi
  if [ -n "$UPDATES" ]; then
    UPDATES="${UPDATES}
${REF_NAME} ${NEW_OID}"
  else
    UPDATES="${REF_NAME} ${NEW_OID}"
  fi
done

if [ -z "$UPDATES" ]; then
  exit 0
fi

REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || true)"
if [ -z "$REPO_ROOT" ]; then
  echo "maxwell: error: bare repository unsupported; aborting protected branch update." >&2
  exit 1
fi
COMMON_DIR="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
MAIN_ROOT=""
if [ -n "$COMMON_DIR" ] && [ -d "$COMMON_DIR/.." ]; then
  MAIN_ROOT="$(CDPATH= cd -- "$COMMON_DIR/.." && (pwd -W 2>/dev/null || pwd))"
fi

MW_MODE=""
MW_BIN=""
for CAND in \\
  "${MAXWELL_BIN:-}" \\
  "$REPO_ROOT/.venv/Scripts/maxwell.exe" \\
  "$REPO_ROOT/.venv/bin/maxwell" \\
  "$MAIN_ROOT/.venv/Scripts/maxwell.exe" \\
  "$MAIN_ROOT/.venv/bin/maxwell" \\
  "$(command -v maxwell 2>/dev/null || true)" \\
  "${HOME:-}/.local/bin/maxwell.exe" \\
  "${HOME:-}/.local/bin/maxwell"
do
  if [ -n "$CAND" ] && [ -f "$CAND" ] && [ -x "$CAND" ]; then
    MW_MODE="bin"
    MW_BIN="$CAND"
    break
  fi
done

if [ -z "$MW_BIN" ]; then
  for PY in \\
    "$REPO_ROOT/.venv/Scripts/python.exe" \\
    "$MAIN_ROOT/.venv/Scripts/python.exe" \\
    "$REPO_ROOT/.venv/bin/python" \\
    "$MAIN_ROOT/.venv/bin/python"
  do
    if [ -n "$PY" ] && [ -f "$PY" ] && [ -x "$PY" ] && "$PY" -B -c "import maxwell" >/dev/null 2>&1; then
      MW_MODE="py"
      MW_BIN="$PY"
      break
    fi
  done
fi

if [ -z "$MW_BIN" ]; then
  echo "maxwell: error: executable not found; aborting protected branch update." >&2
  exit 1
fi

run_mw() {
  if [ "$MW_MODE" = "bin" ]; then
    env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 "$MW_BIN" "$@"
  else
    env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 "$MW_BIN" -B -m maxwell "$@"
  fi
}

HAS_TTY=0
if (exec </dev/tty >/dev/tty) 2>/dev/null; then
  HAS_TTY=1
fi

EVAL_RC=0
printf '%s\\n' "$UPDATES" | run_mw _hook-evaluate --root "$REPO_ROOT" --tty "$HAS_TTY" || EVAL_RC=$?
if [ "$EVAL_RC" -eq 0 ]; then
  exit 0
fi
if [ "$EVAL_RC" -ne 42 ]; then
  exit 1
fi

printf "Confirm all checklist items above? [y/N]: " > /dev/tty
CONFIRM=""
read -r CONFIRM < /dev/tty || true
CR="$(printf '\\r')"
CONFIRM="${CONFIRM%"$CR"}"

case "$CONFIRM" in
  [yY]|[yY][eE][sS])
    exit 0
    ;;
  *)
    echo "Aborted protected branch update." > /dev/tty
    exit 1
    ;;
esac
"""


def render_reference_transaction(config: MainGateConfig) -> str:
    """Render a POSIX ``/bin/sh`` hook guarding all configured branches atomically."""
    return (
        _HOOK_TEMPLATE
        .replace("__BRANCH_PATTERN_LOWER__", _branch_case_arms(config.branches, lower=True))
        .replace("__BRANCH_PATTERN__", _branch_case_arms(config.branches))
    )


def _resolve_repo_toplevel(root: Path) -> Path:
    completed = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if completed.returncode != 0 or not completed.stdout.strip():
        raise RuntimeError(f"Not inside a Git working tree: {root}")
    return Path(completed.stdout.strip())


def _resolve_common_git_dir(root: Path) -> Path:
    completed = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if completed.returncode != 0 or not completed.stdout.strip():
        raise RuntimeError(f"Not a Git repository: {root}")
    return Path(completed.stdout.strip())


def install_hook(root: Path, config: MainGateConfig, *, mode: str = "local") -> Path:
    """Write ``reference-transaction`` in either ``local`` or ``githooks`` mode."""
    resolved = Path(root).resolve()
    if mode == "local":
        hooks_dir = _resolve_common_git_dir(resolved) / "hooks"
        cfg_hp = subprocess.run(
            ["git", "-C", str(resolved), "config", "--get", "core.hooksPath"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if cfg_hp.returncode == 0 and cfg_hp.stdout.strip():
            print(
                f"maxwell: warning: core.hooksPath is set to '{cfg_hp.stdout.strip()}'; "
                "Git will ignore hooks in .git/hooks.",
                file=sys.stderr,
            )
    elif mode == "githooks":
        toplevel = _resolve_repo_toplevel(resolved)
        hooks_dir = toplevel / ".githooks"
        res = subprocess.run(
            ["git", "-C", str(toplevel), "config", "--local", "core.hooksPath", ".githooks"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Failed to set core.hooksPath: {res.stderr.strip() or res.stdout.strip()}")
    else:
        raise ValueError(f"Unsupported hooks path mode: {mode!r} (expected 'local' or 'githooks')")

    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / "reference-transaction"
    hook_path.write_text(render_reference_transaction(config), encoding="utf-8", newline="\n")
    try:
        current_mode = hook_path.stat().st_mode
        os.chmod(hook_path, current_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        pass
    return hook_path
