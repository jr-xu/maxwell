# 架构

`repo-guard` 是零运行时依赖的防熵增工具包（仅依赖 Python 3.11+ 标准库）。模块依赖只从高层指向低层。

| 模块 | 直接依赖 | 职责 |
|---|---|---|
| `config` | 无仓内依赖 | 配置模型、共享分段 glob 匹配、`repo_guard.toml` 加载与默认检查清单 |
| `baseline` | 无仓内依赖 | 多重集存量基线棘轮：冻结历史告警并仅阻断新增回归 |
| `doc_gate` | `config` | Markdown 白名单、`.gitignore` 豁免、路径忽略、行数上限、链接/锚点与本机路径检测 |
| `code_gate` | `config` | Python AST 检查（DAG、循环、禁用词、重复函数、CC、可选文件行数、死代码） |
| `disk_gate` | `config` | 构建目录白名单、目录预算、`__pycache__`、临时目录、Git 垃圾对象与大文件豁免/清理 |
| `custom_gate` | `config` | 运行 `[[custom_checks]]` 自定义命令门禁（如 `ruff`/`eslint`/`tsc`） |
| `templates` | `config` | 按 `--preset strict\|ratchet\|minimal` 生成配置与核心文档 |
| `hook` | `config` | 渲染与安装 POSIX `/bin/sh` `reference-transaction` 钩子（自动探测 `~/.local/bin`） |
| `cli` | 全部模块 | 暴露 `init`、`install-hook`、`baseline`、`check`、`prune` 与 `_hook-config` |

## 受保护分支事务闸门流程

1. Git 在 `prepared` 阶段调用 `reference-transaction`；仅拦截受保护分支（默认 `main`）的实质性更新。
2. 读取 `main_gate.enabled`（`false` 直接放行），再执行 `repo-guard check --strict` 硬阻断（支持基线棘轮与 `warn`/`off` 分级）。
3. 核对 `protected_files` 与 `require_checklist`；触及核心文件时打印 `[重要提醒]`。
4. 按 `allow_agent_ack`、`protected_files_require_tty` 与 `ack_env_var` 选择交互 `/dev/tty` `[y/N]` 或非交互树哈希自检放行。
