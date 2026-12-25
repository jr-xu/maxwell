# maxwell

[English](README.md) | [架构](doc/ARCHITECTURE.md)

零运行时依赖（仅 Python 3.11+ 标准库）的仓库防熵增工具包（发行包名 `maxwell-demon`，命令行入口 `maxwell`），通过 `maxwell.toml` 声明式配置四层防护：

- **文档门禁**：全仓 `.md` 分段通配符白名单、`.gitignore` 跳过、`ignore_files`、行数上限、相对链接/锚点与 Windows/macOS/Linux 本机路径泄漏检测。
- **磁盘门禁**：`.build/` 白名单与目录预算、`__pycache__`、临时根目录、孤立 Git 对象、大文件检测（支持 `ignore_large_files`）及防 junction 越界的安全清理 `prune`。
- **代码门禁**：Python AST 检查（`syntax_error`、包/模块级 `dag`、`cycles`、`tokens`、`duplicates`、`complexity`、`func_lines`、可选 `file_lines`、`dead_code`）；非 Python 仓自动跳过。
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
maxwell --version
maxwell init [path] [--preset strict|ratchet|minimal] [--lang en|zh] [--force] [--hooks-path local|githooks] [--no-hook]
maxwell install-hook [path] [--hooks-path local|githooks]
maxwell baseline [path] [--only code,doc,disk,custom] [--config PATH] [--output PATH]
maxwell check [path] [--only code,doc,disk,custom] [--strict] [--json] [--baseline PATH] [--no-baseline]
maxwell prune [path] [--strict] [--config PATH]
```

退出码：`0` 通过；`1` `--strict` 下存在阻断级告警；`2` 配置、参数或文件缺失错误。

## 配置项速查（`maxwell.toml`）

- `[docs]`：`mode`（`strict|warn|off`）、`allowed_md`、`line_limits`、`ignore_gitignored`、`ignore_files`、`check_links`、`check_local_paths`、`path_scan_extra`
- `[code]`：`mode`、`source_roots`、`extra_reference_roots`、`rules`、`warn_rules`、`max_cc`、`max_func_lines`、`max_file_lines`、`forbidden_tokens`、`duplicate_helpers`、`ignore_files`、`[code.rule_ignores]`、`[code.dag]`
- `[disk]`：`mode`、`build_dir`、`allowed_build_entries`、`build_limit_mb`、`[disk.dir_budgets]`、`pycache_roots`、`ephemeral_root_dirs`、`check_git_garbage`、`max_tracked_file_kb`、`ignore_large_files`
- `[baseline]`：`file = ".maxwell_baseline.json"`
- `[[custom_checks]]`：`name`、`command = [...]`、`mode`、`cwd`、`timeout_sec`
- `[main_gate]`：`enabled`、`branches`、`protected_files`、`require_checklist`、`allow_agent_ack`、`protected_files_require_tty`、`ack_env_var`、`checklist`

未知配置段或字段直接以退出码 `2` 失败，避免拼写错误被静默忽略。

## 钩子行为说明

钩子对**当前工作区**执行门禁检查，同时基于目标提交 diff 识别受保护文件变更，并对目标树快照哈希（`ack_env_var`）做确认校验；任何错误均 fail-closed 中止事务。在未设置 `PYTHONPYCACHEPREFIX` 的环境下对可编辑源码仓执行自检时，请设置 `PYTHONDONTWRITEBYTECODE=1` 或使用 `python -B -m maxwell check --strict`。

## 许可证

采用 **MIT License (Excluding Anthropic)**，详见 [LICENSE](LICENSE)。
