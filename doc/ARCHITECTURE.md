# Architecture

`repo-guard` is a zero-runtime-dependency anti-entropy toolkit (Python 3.11+ standard library only). Module dependencies flow strictly top-down.

| Module | Direct Deps | Responsibility |
|---|---|---|
| `config` | none | Config model, strict TOML validation, segment globber, Python 3.11+ safe FS helpers, default checklists |
| `baseline` | none | Multiset baseline ratchet: freeze existing debt and block only new regressions |
| `doc_gate` | `config` | Markdown whitelist, `.gitignore` skip, path ignores, line limits, links/anchors, local-path detection |
| `code_gate` | `config` | Python AST checks (syntax, DAG, cycles, tokens, duplicates, CC, func/file lines, dead code) |
| `disk_gate` | `config` | Build whitelist, dir budgets, `__pycache__`, ephemeral roots, Git temp objects, large-file ignores, safe prune |
| `custom_gate` | `config` | Execute `[[custom_checks]]` external commands with cwd containment and timeouts |
| `templates` | `config` | Render starter docs and configs for `--preset strict\|ratchet\|minimal` and `--lang en\|zh` |
| `hook` | `config` | Render and install POSIX `/bin/sh` `reference-transaction` hooks (single Python call per update) |
| `cli` | all modules | Expose `init`, `install-hook`, `baseline`, `check`, `prune`, and internal `_hook-evaluate` |

## Protected-Branch Transaction Flow

1. Git invokes `reference-transaction` during `prepared`; the shell pre-filter exits `0` immediately when no configured branch changes substantively.
2. For one or more matched branch updates, the hook invokes `repo-guard _hook-evaluate` once (clearing `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`).
3. `_hook-evaluate` runs configured gates with baseline ratcheting, checks `protected_files`, and verifies `allow_agent_ack` / `protected_files_require_tty` / `ack_env_var`.
4. Exit `0` approves, exit `42` triggers `/dev/tty` `[y/N]` confirmation in the shell, and any other exit fails closed and aborts the transaction atomically.
