# maxwell

[English](README.md) | [架构](doc/ARCHITECTURE.md)

零运行时依赖（仅 Python 3.11+ 标准库）的仓库防熵增工具包（发行包名 `maxwell-demon`，命令行入口 `maxwell`），通过 `maxwell.toml` 声明式配置四层防护：

- **文档门禁**：全仓 `.md` 分段通配符白名单、`.gitignore` 跳过、`ignore_files`、行数上限、相对链接/锚点与 Windows/macOS/Linux 本机路径泄漏检测。
- **磁盘门禁**：`.build/` 白名单与目录预算、`__pycache__`、临时根目录、孤立 Git 对象、大文件检测（支持 `ignore_large_files`）及防 junction 越界的安全清理 `prune`。
- **代码门禁**：Python AST 检查（`dag`、`cycles`、`tokens`、`duplicates`、`complexity`、`func_lines`、可选 `file_lines`、`dead_code`；`syntax_error` 始终启用）；非 Python 仓自动跳过。
- **自定义门禁**：`[[custom_checks]]` 可接入 `ruff`、`eslint`、`tsc`、`pytest` 等任意命令。
- **基线棘轮**：`maxwell baseline` 以行号无关语义指纹的多重集冻结存量告警，存量仓当日即可 0 阻断接入并严防新增回归。
- **分支事务闸门**：单一高速 POSIX `/bin/sh` `reference-transaction` 钩子拦截所有改写受保护分支的本地操作，支持人工 `/dev/tty` `[y/N]` 确认与 AI 代理树哈希自检放行（单次 Python 调用、fail-closed、支持多分支原子校验）。

## 安装

需要 Python 3.11+ 与 Git 2.31+：

```bash
# 从 PyPI 安装（发布后）
uv tool install maxwell-demon
# 或：pip install maxwell-demon

# 从 GitHub 安装
uv tool install git+https://github.com/jr-xu/maxwell

# 从本地源码可编辑安装
uv tool install --editable .
# 若 ~/.local/bin 不在 PATH 中，执行一次并重开终端：
uv tool update-shell
```

## 快速接入

```bash
# 新仓库（全严格，中文模板）
maxwell init --preset strict --lang zh

# 存量仓库（保留严格规则 + 自动生成基线）
maxwell init --preset ratchet --lang zh

# 极简 / 非 Python 仓库
maxwell init --preset minimal --lang zh
```

## 常用命令与退出码

```bash
maxwell -V | --version
maxwell init [path] [--preset strict|ratchet|minimal] [--lang en|zh] [--force] [--hooks-path local|githooks] [--no-hook]
maxwell install-hook [path] [--hooks-path local|githooks]
maxwell baseline [path] [--root PATH] [--only code,doc,disk,custom] [--config PATH] [--output PATH]
maxwell check [path] [--root PATH] [--only code,doc,disk,custom] [--config PATH] [--strict] [--json] [--baseline PATH] [--no-baseline]
maxwell prune [path] [--root PATH] [--strict] [--config PATH]
```

退出码：`0` 通过；`1` `--strict` 下存在阻断级告警；`2` 配置、参数或文件缺失错误。

## 配置项速查（`maxwell.toml`）

- `[docs]`：`mode`（`strict|warn|off`）、`allowed_md`、`line_limits`、`ignore_gitignored`、`ignore_files`、`check_links`、`check_local_paths`、`path_scan_extra`
- `[code]`：`mode`、`source_roots`、`extra_reference_roots`、`rules`、`warn_rules`、`max_cc`、`max_func_lines`、`max_file_lines`、`forbidden_tokens`、`duplicate_helpers`、`ignore_files`、`[code.rule_ignores]`、`[code.dag]`
- `[disk]`：`mode`、`build_dir`、`allowed_build_entries`、`build_limit_mb`、`[disk.dir_budgets]`、`pycache_roots`、`ephemeral_root_dirs`、`check_git_garbage`、`max_tracked_file_kb`、`ignore_large_files`
- `[baseline]`：`file = ".maxwell_baseline.json"`
- `[[custom_checks]]`：`name`、`command = [...]`、`mode`、`cwd`、`timeout_sec`
- `[main_gate]`：`enabled`、`branches`、`protected_files`、`require_checklist`、`allow_agent_ack`、`protected_files_require_tty`、`ack_env_var`、`checklist`

未知配置段或字段直接以退出码 `2` 失败，避免拼写错误被静默忽略。典型配置片段（完整自举配置见 [maxwell.toml](maxwell.toml)）：

```toml
[code.dag]
"pkg.core" = []
"pkg.app" = ["pkg.core"]

[baseline]
file = ".maxwell_baseline.json"

[[custom_checks]]
name = "ruff"
command = ["ruff", "check", "."]

[main_gate]
branches = ["main"]
protected_files = ["AGENTS.md", "doc/ARCHITECTURE.md", "pyproject.toml", "maxwell.toml"]
```

## 钩子解析与行为说明

生成的 POSIX `#!/bin/sh` 钩子按 `$MAXWELL_BIN` → `<repo>/.venv` → `<main_repo>/.venv` → `PATH` → `~/.local/bin` → `.venv` Python `-m maxwell` 顺序探测可执行文件，单次调用 `_hook-evaluate`，任何异常均 fail-closed 中止事务。

钩子对**当前工作区**执行门禁检查，同时基于目标提交 diff 识别受保护文件变更，并对目标树快照哈希（`ack_env_var`）做确认校验。注意：`install-hook` 会覆盖既有 `reference-transaction` 钩子，`--hooks-path githooks` 会将 `core.hooksPath` 设为 `.githooks`。未设 `PYTHONPYCACHEPREFIX` 时对可编辑仓自检，请设 `PYTHONDONTWRITEBYTECODE=1` 或用 `python -B -m maxwell check --strict`。

```text
$ git commit -m "feat: add parser"
[WARNING] Protected core file(s) modified: pyproject.toml
Error: non-interactive terminal; aborting update to refs/heads/main.
  MAIN_CHECKLIST_ACK=a1b2c3d4e5f6
$ MAIN_CHECKLIST_ACK=a1b2c3d4e5f6 git commit -m "feat: add parser"
Approved refs/heads/main via tree snapshot a1b2c3d4e5f6.
```

## 许可证

采用 **MIT License (Excluding Anthropic)**，详见 [LICENSE](LICENSE)。
