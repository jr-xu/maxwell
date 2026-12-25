# 架构

`repo-guard` 是零运行时依赖的防熵增工具包（仅依赖 Python 3.11+ 标准库）。模块依赖只从高层指向低层。

| 模块 | 直接依赖 | 职责 |
|---|---|---|
| `config` | 无仓内依赖 | 配置数据模型、`repo_guard.toml` 加载与默认 9 条检查清单 |
| `doc_gate` | `config` | 全仓 Markdown 分段通配符白名单、行数上限、链接/锚点与本机路径检测 |
| `code_gate` | `config` | Python AST 检查（DAG、循环依赖、禁用符号、重复函数、复杂度、死代码）；非 Python 仓自动跳过 |
| `disk_gate` | `config` | 构建目录白名单、目录预算、`__pycache__`、临时目录、Git 垃圾对象与大文件检测/安全清理 |
| `templates` | `config` | 生成新仓库所需的 `AGENTS.md`、`doc/ARCHITECTURE.md` 与 `repo_guard.toml` |
| `hook` | `config` | 渲染与安装 POSIX `/bin/sh` `reference-transaction` 钩子 |
| `cli` | 全部模块 | 暴露 `init`、`install-hook`、`check`、`prune` 与内部 `_hook-config` 子命令 |

## `main` 分支事务闸门流程

1. Git 在 `prepared` 阶段调用 `reference-transaction`；仅拦截对受保护分支（默认 `main`）的实质性更新。
2. 先以 `-B -X utf8` 执行 `repo-guard check --strict`（清除 `GIT_DIR`/`GIT_WORK_TREE`/`GIT_INDEX_FILE`），任一告警立即原子中止且不可跳过。
3. 读取 `protected_files` 与 `checklist`，若触及受保护核心文件则打印 `[重要提醒]` 高亮提示。
4. 交互终端通过 `/dev/tty` 请求 `[y/N]`；非交互终端输出 9 条清单与 `MAIN_CHECKLIST_ACK=<12位tree哈希>`，代理审阅 Diff 后重试放行。
