"""Render and install POSIX ``reference-transaction`` hooks."""

from __future__ import annotations

import os
from pathlib import Path
import stat
import subprocess

from repo_guard.config import MainGateConfig


def _branch_case_arms(branches: tuple[str, ...]) -> str:
    refs = [f"refs/heads/{name.removeprefix('refs/heads/')}" for name in branches if name.strip()]
    if not refs:
        refs = ["refs/heads/main"]
    return "|".join(refs)


def render_reference_transaction(config: MainGateConfig) -> str:
    """Render a POSIX ``/bin/sh`` hook guarding configured branches."""
    branch_pattern = _branch_case_arms(config.branches)
    return f"""#!/bin/sh
set -eu

# 仅在 ref 事务 prepared 阶段拦截，非零退出即可原子中止分支更新
if [ "${{1:-}}" != "prepared" ]; then
  exit 0
fi

TARGET_REF=""
TARGET_OID=""

while read -r OLD_OID NEW_OID REF_NAME || [ -n "${{REF_NAME:-}}" ]; do
  case "$REF_NAME" in
    {branch_pattern}) ;;
    *) continue ;;
  esac
  # 跳过全零新 OID（ref 删除或 pack-refs/gc 清理 loose ref）
  case "$NEW_OID" in
    ""|*[!0]*) ;;
    *) continue ;;
  esac
  CURRENT_OID="$(git rev-parse --verify -q "$REF_NAME" 2>/dev/null || true)"
  if [ "$OLD_OID" = "$NEW_OID" ] || [ "$NEW_OID" = "$CURRENT_OID" ]; then
    continue
  fi
  TARGET_REF="$REF_NAME"
  TARGET_OID="$NEW_OID"
done

if [ -z "$TARGET_OID" ]; then
  exit 0
fi

REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || true)"
COMMON_DIR="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
MAIN_ROOT=""
if [ -n "$COMMON_DIR" ] && [ -d "$COMMON_DIR/.." ]; then
  MAIN_ROOT="$(CDPATH= cd -- "$COMMON_DIR/.." && (pwd -W 2>/dev/null || pwd))"
fi

# 查找 repo-guard 运行入口（支持主仓、linked worktree、PATH、uv tool 默认目录与环境变量覆盖）
RG_MODE=""
RG_BIN=""
if [ -n "${{REPO_GUARD_BIN:-}}" ] && [ -x "$REPO_GUARD_BIN" ]; then
  RG_MODE="bin"
  RG_BIN="$REPO_GUARD_BIN"
elif [ -n "$REPO_ROOT" ] && [ -x "$REPO_ROOT/.venv/Scripts/repo-guard.exe" ]; then
  RG_MODE="bin"
  RG_BIN="$REPO_ROOT/.venv/Scripts/repo-guard.exe"
elif [ -n "$REPO_ROOT" ] && [ -x "$REPO_ROOT/.venv/bin/repo-guard" ]; then
  RG_MODE="bin"
  RG_BIN="$REPO_ROOT/.venv/bin/repo-guard"
elif [ -n "$MAIN_ROOT" ] && [ -x "$MAIN_ROOT/.venv/Scripts/repo-guard.exe" ]; then
  RG_MODE="bin"
  RG_BIN="$MAIN_ROOT/.venv/Scripts/repo-guard.exe"
elif [ -n "$MAIN_ROOT" ] && [ -x "$MAIN_ROOT/.venv/bin/repo-guard" ]; then
  RG_MODE="bin"
  RG_BIN="$MAIN_ROOT/.venv/bin/repo-guard"
elif command -v repo-guard >/dev/null 2>&1; then
  RG_MODE="bin"
  RG_BIN="$(command -v repo-guard)"
elif [ -n "${{HOME:-}}" ] && [ -x "$HOME/.local/bin/repo-guard.exe" ]; then
  RG_MODE="bin"
  RG_BIN="$HOME/.local/bin/repo-guard.exe"
elif [ -n "${{HOME:-}}" ] && [ -x "$HOME/.local/bin/repo-guard" ]; then
  RG_MODE="bin"
  RG_BIN="$HOME/.local/bin/repo-guard"
elif [ -n "$REPO_ROOT" ] && [ -x "$REPO_ROOT/.venv/Scripts/python.exe" ]; then
  RG_MODE="py"
  RG_BIN="$REPO_ROOT/.venv/Scripts/python.exe"
elif [ -n "$MAIN_ROOT" ] && [ -x "$MAIN_ROOT/.venv/Scripts/python.exe" ]; then
  RG_MODE="py"
  RG_BIN="$MAIN_ROOT/.venv/Scripts/python.exe"
elif [ -n "$REPO_ROOT" ] && [ -x "$REPO_ROOT/.venv/bin/python" ]; then
  RG_MODE="py"
  RG_BIN="$REPO_ROOT/.venv/bin/python"
elif [ -n "$MAIN_ROOT" ] && [ -x "$MAIN_ROOT/.venv/bin/python" ]; then
  RG_MODE="py"
  RG_BIN="$MAIN_ROOT/.venv/bin/python"
fi

if [ -z "$RG_BIN" ]; then
  echo "错误：未找到 repo-guard 或包含它的虚拟环境，已中止更新 ${{TARGET_REF}}。" >&2
  exit 1
fi

run_rg() {{
  if [ "$RG_MODE" = "bin" ]; then
    env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 "$RG_BIN" "$@"
  else
    env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 "$RG_BIN" -B -m repo_guard "$@"
  fi
}}

CR="$(printf '\\r')"
get_policy() {{
  VAL="$(run_rg _hook-config --root "$REPO_ROOT" --field "$1" 2>/dev/null || true)"
  printf '%s' "${{VAL%"$CR"}}"
}}

GATE_ENABLED="$(get_policy enabled)"
if [ "$GATE_ENABLED" = "false" ]; then
  exit 0
fi

# 1. 先执行严格机械门禁（不可被确认环境变量或 y 跳过）
if ! GATE_OUT="$(run_rg check --root "$REPO_ROOT" --strict 2>&1)"; then
  cat >&2 <<EOF

[repo-guard 机械门禁失败] 已中止更新 ${{TARGET_REF}}：
${{GATE_OUT}}
EOF
  exit 1
fi

# 2. 检查本次更新是否触及受保护核心文件
BASE_OID="$(git rev-parse --verify -q "$TARGET_REF" 2>/dev/null || true)"
if [ -n "$BASE_OID" ]; then
  CHANGED_FILES="$(git diff --name-only "$BASE_OID" "$TARGET_OID" 2>/dev/null || true)"
else
  CHANGED_FILES="$(git diff-tree --no-commit-id --name-only -r --root "$TARGET_OID" 2>/dev/null || true)"
fi

PROTECTED_LIST="$(run_rg _hook-config --root "$REPO_ROOT" --field protected-files 2>/dev/null || true)"
PROTECTED_HITS=""
if [ -n "$PROTECTED_LIST" ]; then
  while IFS= read -r PROTECTED; do
    PROTECTED="${{PROTECTED%"$CR"}}"
    if [ -z "$PROTECTED" ]; then
      continue
    fi
    if printf '%s\\n' "$CHANGED_FILES" | grep -Fxq -- "$PROTECTED"; then
      if [ -n "$PROTECTED_HITS" ]; then
        PROTECTED_HITS="${{PROTECTED_HITS}}, ${{PROTECTED}}"
      else
        PROTECTED_HITS="$PROTECTED"
      fi
    fi
  done <<EOF
$PROTECTED_LIST
EOF
fi

REQUIRE_CHECKLIST="$(get_policy require-checklist)"
if [ "$REQUIRE_CHECKLIST" = "false" ]; then
  if [ -n "$PROTECTED_HITS" ]; then
    echo "[重要提醒] 本次放行包含受保护核心文件: ${{PROTECTED_HITS}}" >&2
  fi
  exit 0
fi

ALLOW_AGENT_ACK="$(get_policy allow-agent-ack)"
[ -n "$ALLOW_AGENT_ACK" ] || ALLOW_AGENT_ACK="true"
PROTECTED_REQUIRE_TTY="$(get_policy protected-files-require-tty)"
[ -n "$PROTECTED_REQUIRE_TTY" ] || PROTECTED_REQUIRE_TTY="false"
ACK_ENV_VAR="$(get_policy ack-env-var)"
if ! printf '%s' "$ACK_ENV_VAR" | grep -Eq '^[A-Za-z_][A-Za-z0-9_]*$'; then
  ACK_ENV_VAR="MAIN_CHECKLIST_ACK"
fi
eval "ACK=\\${{${{ACK_ENV_VAR}}:-}}"

CAN_USE_AGENT_ACK="$ALLOW_AGENT_ACK"
if [ "$PROTECTED_REQUIRE_TTY" = "true" ] && [ -n "$PROTECTED_HITS" ]; then
  CAN_USE_AGENT_ACK="false"
fi

TARGET_TREE_FULL="$(git rev-parse --verify -q "${{TARGET_OID}}^{{tree}}" 2>/dev/null || printf '%s' "$TARGET_OID")"
TARGET_TREE="$(printf '%s' "$TARGET_TREE_FULL" | cut -c1-12)"

# 3. 非交互代理两步自检放行（绑定目标代码树快照哈希）
if [ "$CAN_USE_AGENT_ACK" = "true" ] && [ -n "$ACK" ] && {{ [ "$ACK" = "$TARGET_TREE" ] || [ "$ACK" = "$TARGET_TREE_FULL" ]; }}; then
  if [ -n "$PROTECTED_HITS" ]; then
    echo "[重要提醒] 本次放行包含受保护核心文件: ${{PROTECTED_HITS}}" >&2
  fi
  echo "已通过代码树快照 ${{TARGET_TREE}} 确认检查清单，放行 ${{TARGET_REF}} 更新。" >&2
  exit 0
fi

if [ -n "$PROTECTED_HITS" ]; then
  cat >&2 <<EOF

========================================
[重要提醒] 本次改动触及受保护核心文件: ${{PROTECTED_HITS}}
请重点核对相关 Diff（核心原则、架构边界或依赖配置未经人工确认不得改写）。
========================================
EOF
fi

CHECKLIST_TEXT="$(run_rg _hook-config --root "$REPO_ROOT" --field checklist 2>/dev/null || true)"
if [ -n "$CHECKLIST_TEXT" ]; then
  printf '\\n%s\\n' "$CHECKLIST_TEXT" >&2
fi

if ! (exec </dev/tty >/dev/tty) 2>/dev/null; then
  if [ "$CAN_USE_AGENT_ACK" = "true" ]; then
    cat >&2 <<EOF
错误：非交互式终端，已中止更新 ${{TARGET_REF}}。
若由代理自检后提交，请先审阅本次 Diff 并逐项核对以上清单（并在回复中说明核对结果），全部满足后设置环境变量重试：
  ${{ACK_ENV_VAR}}=${{TARGET_TREE}}
EOF
  elif [ "$PROTECTED_REQUIRE_TTY" = "true" ] && [ -n "$PROTECTED_HITS" ]; then
    echo "错误：本次改动触及受保护核心文件（${{PROTECTED_HITS}}），已配置须在交互式终端人工确认后才能更新 ${{TARGET_REF}}。" >&2
  else
    echo "错误：已禁用非交互确认，须在交互式终端人工确认后才能更新 ${{TARGET_REF}}。" >&2
  fi
  exit 1
fi

printf "以上检查项是否已全部确认？[y/N]: " > /dev/tty
CONFIRM=""
read -r CONFIRM < /dev/tty || true
CONFIRM="${{CONFIRM%"$CR"}}"

case "$CONFIRM" in
  [yY]|[yY][eE][sS])
    exit 0
    ;;
  *)
    echo "已取消更新 ${{TARGET_REF}}。" > /dev/tty
    exit 1
    ;;
esac
"""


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
    elif mode == "githooks":
        hooks_dir = resolved / ".githooks"
        subprocess.run(
            ["git", "-C", str(resolved), "config", "--local", "core.hooksPath", ".githooks"],
            check=True,
        )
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
