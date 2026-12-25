# repo-guard

零运行时依赖（Python 3.11+ 标准库）的仓库防熵增工具包，将四层防护抽为声明式配置与 CLI：

- **文档门禁**：全仓 `.md` 分段通配符白名单、行数上限、相对链接/锚点与本机路径检测。
- **磁盘门禁**：`.build/` 白名单与目录预算、`__pycache__`、临时目录、孤立 Git 对象、大文件跟踪检测及安全清理（绝不执行 `git clean -fdX`）。
- **代码门禁**：Python AST 检查（DAG 依赖方向、循环依赖、退役符号、重复辅助函数、圈复杂度棘轮、`dead_code` 未使用 import / 私有死函数）；非 Python 仓库自动跳过。
- **`main` 事务闸门**：单一 `reference-transaction` 钩子拦截所有改写 `main` 的本地操作（提交、合并、快进、`--no-verify`、`cherry-pick`、`revert`、`rebase`、`reset`、`branch -f`），兼容人工 `/dev/tty` 交互确认与 AI 代理 `MAIN_CHECKLIST_ACK=<12位tree哈希>` 两步自检。

## 安装

从本仓库目录安装（推荐 `uv tool` 全局安装或开发可编辑安装）：

```powershell
uv tool install --editable .
# 或在指定虚拟环境中：
pip install -e .
```

## 快速接入新仓库

在新仓库根目录执行：

```powershell
repo-guard init
```

该命令会按仓库是否包含 Python 源码生成最小 `repo_guard.toml`、`AGENTS.md`、`doc/ARCHITECTURE.md`（已存在文件默认跳过，可用 `--force` 覆盖），并安装本地 `reference-transaction` 钩子。

## 常用命令

```powershell
repo-guard init [path] [--force] [--hooks-path local|githooks] [--no-hook]
repo-guard install-hook [path] [--hooks-path local|githooks]
repo-guard check [path] [--only code,doc,disk] [--strict] [--json] [--config PATH]
repo-guard prune [path] [--strict] [--config PATH]
```

- `--hooks-path local`（默认）：写入 `<common_git_dir>/hooks/reference-transaction`，不改动仓库跟踪文件。
- `--hooks-path githooks`：写入 `.githooks/reference-transaction` 并设置本地 `core.hooksPath=.githooks`。
- `prune` 仅清理 `pycache_roots` 下的 `__pycache__`、`ephemeral_root_dirs` 及 `build_dir` 中非白名单杂散项，绝不触碰 `.git/`、`.venv/` 或正式数据目录。

## 配置与自检说明

所有规则通过仓库根目录 `repo_guard.toml` 配置（`[docs]`、`[code]`、`[code.dag]`、`[disk]`、`[main_gate]`）。无配置文件时按内置安全默认值运行。

- 钩子默认使用 POSIX `#!/bin/sh`（LF 无 BOM），兼容 Windows MinGit 与 Linux/macOS。
- 非交互环境中若 `MAIN_CHECKLIST_ACK` 与目标代码树 12 位（或完整）tree 哈希一致则放行；代码改动 1 字节即失效，须重新自检。
- 若需自定义钩子调用路径，可设置环境变量 `REPO_GUARD_BIN` 指向 `repo-guard` 可执行文件。
