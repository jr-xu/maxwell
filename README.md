# maxwell

[中文文档](https://github.com/jr-xu/maxwell/blob/main/README.zh-CN.md) | [Architecture](https://github.com/jr-xu/maxwell/blob/main/doc/ARCHITECTURE.md)

Zero-dependency anti-entropy guardrails for repositories (Python 3.11+ standard library only; distributed as `maxwell-demon`, providing the `maxwell` CLI). Configure all four layers declaratively via `maxwell.toml`:

- **Doc gate**: repo-wide Markdown segment-glob whitelist, `.gitignore` skip, `ignore_files`, line limits, relative link/anchor checks, and Windows/macOS/Linux local-path leak detection.
- **Disk gate**: `.build/` whitelist and directory budgets, `__pycache__`, ephemeral root dirs, orphaned Git temp objects, tracked large-file detection (`ignore_large_files`), and junction-safe `prune`.
- **Code gate**: Python AST checks (`dag`, `cycles`, `tokens`, `duplicates`, `complexity`, `func_lines`, optional `file_lines`, `dead_code`; `syntax_error` is always enabled); auto-skips on non-Python repos.
- **Custom gate**: `[[custom_checks]]` wraps `ruff`, `eslint`, `tsc`, `pytest`, or any command.
- **Baseline ratchet**: `maxwell baseline` freezes existing warnings as a multiset of line-shift-stable fingerprints so legacy repos adopt strict checks on day 1 and block only new regressions.
- **Branch transaction hook**: a single fast POSIX `/bin/sh` `reference-transaction` hook guards every local update to configured branches (commit, amend, merge, FF, `--no-verify`, cherry-pick, revert, rebase, reset, `branch -f`), with human `/dev/tty` `[y/N]` and optional agent tree-hash ack.

## Install

Requires Python 3.11+ and Git 2.31+.

```bash
# From PyPI (once published)
uv tool install maxwell-demon
# Or: pip install maxwell-demon

# From GitHub
uv tool install git+https://github.com/jr-xu/maxwell

# From a local checkout (recommended for development)
uv tool install --editable .
# If ~/.local/bin is not yet on PATH:
uv tool update-shell
```

## Quick Start

```bash
# New repository (strict defaults, English templates)
maxwell init --preset strict

# Existing / brownfield repository (strict rules + auto-generated baseline)
maxwell init --preset ratchet

# Minimal / non-Python repository (docs + disk + hook)
maxwell init --preset minimal

# Use Chinese starter docs and checklist
maxwell init --preset strict --lang zh
```

## CLI Reference

```bash
maxwell --version
maxwell init [path] [--preset strict|ratchet|minimal] [--lang en|zh] [--force] [--hooks-path local|githooks] [--no-hook]
maxwell install-hook [path] [--hooks-path local|githooks]
maxwell baseline [path] [--only code,doc,disk,custom] [--config PATH] [--output PATH]
maxwell check [path] [--only code,doc,disk,custom] [--strict] [--json] [--baseline PATH] [--no-baseline]
maxwell prune [path] [--strict] [--config PATH]
```

### Exit Codes

- `0`: success (or no blocking warnings under `--strict`).
- `1`: blocking warnings found under `--strict`.
- `2`: configuration, CLI argument, or missing file error.

## Configuration Overview (`maxwell.toml`)

- `[docs]`: `mode` (`strict|warn|off`), `allowed_md`, `line_limits`, `ignore_gitignored`, `ignore_files`, `check_links`, `check_local_paths`, `path_scan_extra`
- `[code]`: `mode`, `source_roots`, `extra_reference_roots`, `rules`, `warn_rules`, `max_cc`, `max_func_lines`, `max_file_lines`, `forbidden_tokens`, `duplicate_helpers`, `ignore_files`, `[code.rule_ignores]`, `[code.dag]`
- `[disk]`: `mode`, `build_dir`, `allowed_build_entries`, `build_limit_mb`, `[disk.dir_budgets]`, `pycache_roots`, `ephemeral_root_dirs`, `check_git_garbage`, `max_tracked_file_kb`, `ignore_large_files`
- `[baseline]`: `file = ".maxwell_baseline.json"`
- `[[custom_checks]]`: `name`, `command = [...]`, `mode`, `cwd`, `timeout_sec`
- `[main_gate]`: `enabled`, `branches`, `protected_files`, `require_checklist`, `allow_agent_ack`, `protected_files_require_tty`, `ack_env_var`, `checklist`

Unknown sections or keys fail fast with exit code `2` so typos are never silently ignored.

## Hook Resolution

The generated POSIX `#!/bin/sh` hook (LF, no BOM) works on Linux, macOS, and Windows MinGit. It checks `$MAXWELL_BIN`, `<repo>/.venv`, `<main_repo>/.venv`, `PATH`, and `~/.local/bin`, then executes a single `_hook-evaluate` call. All checks fail closed on errors.

The hook evaluates gates against the current working tree alongside the target commit diff (`protected_files`) and tree snapshot hash (`ack_env_var`). When running `maxwell check --strict` against an editable checkout without `PYTHONPYCACHEPREFIX`, pass `PYTHONDONTWRITEBYTECODE=1` or use `python -B -m maxwell`.

## License

Licensed under **MIT License (Excluding Anthropic)** — see [LICENSE](https://github.com/jr-xu/maxwell/blob/main/LICENSE).
