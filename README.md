# repo-guard

零运行时依赖（Python 3.11+ 标准库）的仓库防熵增工具包，通过 `repo_guard.toml` 声明式配置四层防护：

- **文档门禁**：全仓 `.md` 分段通配符白名单、`.gitignore` 自动跳过、`ignore_files`、行数上限、相对链接/锚点与本机路径检测。
- **磁盘门禁**：`.build/` 白名单与目录预算、`__pycache__`、临时目录、孤立 Git 对象、大文件检测（支持 `ignore_large_files`）及安全清理 `prune`。
- **代码门禁**：Python AST 检查（DAG、循环依赖、禁用符号、重复函数、圈复杂度、可选 `max_file_lines`、`dead_code`）；非 Python 仓自动跳过；支持 `warn_rules` 与 `rule_ignores`。
- **自定义门禁**：`[[custom_checks]]` 可接入 `ruff`、`eslint`、`tsc`、`pytest` 等任意命令。
- **基线棘轮与分级**：各门禁支持 `mode = "strict" | "warn" | "off"`；`repo-guard baseline` 冻结存量告警，仅阻断新增回归。
- **分支事务闸门**：单一 `reference-transaction` 钩子覆盖所有改写 `main` 的本地操作，支持 `enabled`、`require_checklist`、`allow_agent_ack`、`protected_files_require_tty`、`ack_env_var` 配置。

## 安装

```powershell
uv tool install --editable .
# 如提示 ~/.local/bin 不在 PATH 中，执行一次并重开终端：
uv tool update-shell
```

## 快速接入新仓库 / 存量仓库

```powershell
# 新仓库（全严格）
repo-guard init --preset strict

# 存量仓库（保留严格规则 + 自动生成基线，当日即可 0 阻断落地）
repo-guard init --preset ratchet

# 极简/非 Python 仓库（仅文档 + 磁盘 + 钩子）
repo-guard init --preset minimal
```

## 常用命令

```powershell
repo-guard init [path] [--preset strict|ratchet|minimal] [--force] [--hooks-path local|githooks] [--no-hook]
repo-guard install-hook [path] [--hooks-path local|githooks]
repo-guard baseline [path] [--only code,doc,disk,custom] [--output PATH]
repo-guard check [path] [--only code,doc,disk,custom] [--strict] [--json] [--baseline PATH] [--no-baseline]
repo-guard prune [path] [--strict]
```

## 配置概览（`repo_guard.toml`）

- `[docs]`：`mode`、`allowed_md`、`line_limits`、`ignore_gitignored`、`ignore_files`、`check_links`、`check_local_paths`
- `[code]`：`mode`、`source_roots`、`rules`、`warn_rules`、`max_cc`、`max_func_lines`、`max_file_lines`、`ignore_files`、`[code.rule_ignores]`、`[code.dag]`
- `[disk]`：`mode`、`build_dir`、`allowed_build_entries`、`dir_budgets`、`max_tracked_file_kb`、`ignore_large_files`
- `[baseline]`：`file = ".repo_guard_baseline.json"`
- `[[custom_checks]]`：`name`、`command = [...]`、`mode = "strict"|"warn"|"off"`、`cwd`、`timeout_sec`
- `[main_gate]`：`enabled`、`branches`、`protected_files`、`require_checklist`、`allow_agent_ack`、`protected_files_require_tty`、`ack_env_var`、`checklist`

钩子使用 POSIX `#!/bin/sh`（LF 无 BOM），自动探测主仓/worktree `.venv`、`PATH`、`~/.local/bin` 与 `REPO_GUARD_BIN`。
