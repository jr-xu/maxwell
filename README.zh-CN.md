# repo-guard

[English](README.md) | [架构](doc/ARCHITECTURE.md)

零运行时依赖（仅 Python 3.11+ 标准库）的仓库防熵增工具包，通过 `repo_guard.toml` 声明式配置四层防护：

- **文档门禁**：全仓 `.md` 分段通配符白名单、`.gitignore` 跳过、`ignore_files`、行数上限、相对链接/锚点与 Windows/macOS/Linux 本机路径泄漏检测。
- **磁盘门禁**：`.build/` 白名单与目录预算、`__pycache__`、临时根目录、孤立 Git 对象、大文件检测（支持 `ignore_large_files`）及防 junction 越界的安全清理 `prune`。
- **代码门禁**：Python AST 检查（`syntax_error`、包/模块级 `dag`、`cycles`、`tokens`、`duplicates`、`complexity`、可选 `file_lines`、`dead_code`）；非 Python 仓自动跳过。
- **自定义门禁**：`[[custom_checks]]` 可接入 `ruff`、`eslint`、`tsc`、`pytest` 等任意命令。
- **基线棘轮**：`repo-guard baseline` 以行号无关语义指纹的多重集冻结存量告警，存量仓当日即可 0 阻断接入并严防新增回归。
- **分支事务闸门**：单一高速 POSIX `/bin/sh` `reference-transaction` 钩子拦截所有改写受保护分支的本地操作，支持人工 `/dev/tty` `[y/N]` 确认与 AI 代理树哈希自检放行（单次 Python 调用、fail-closed、支持多分支原子校验）。

## 安装

需要 Python 3.11+ 与 Git：

```bash
uv tool install --editable .
# 若 ~/.local/bin 不在 PATH 中，执行一次并重开终端：
uv tool update-shell

# 或安装到指定虚拟环境：
pip install -e .
```

## 快速接入

```bash
# 新仓库（全严格，中文模板）
repo-guard init --preset strict --lang zh

# 存量仓库（保留严格规则 + 自动生成基线）
repo-guard init --preset ratchet --lang zh

# 极简 / 非 Python 仓库
repo-guard init --preset minimal --lang zh
```

## 常用命令与退出码

```bash
repo-guard --version
repo-guard init [path] [--preset strict|ratchet|minimal] [--lang en|zh] [--force] [--hooks-path local|githooks] [--no-hook]
repo-guard install-hook [path] [--hooks-path local|githooks]
repo-guard baseline [path] [--only code,doc,disk,custom] [--config PATH] [--output PATH]
repo-guard check [path] [--only code,doc,disk,custom] [--strict] [--json] [--baseline PATH] [--no-baseline]
repo-guard prune [path] [--strict] [--config PATH]
```

退出码：`0` 通过；`1` `--strict` 下存在阻断级告警；`2` 配置、参数或文件缺失错误。

## 许可证

采用 **MIT License (Excluding Anthropic)**，详见 [LICENSE](LICENSE)。
