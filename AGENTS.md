# Repository Rules

Define acceptance criteria first and keep every diff strictly minimal. Fix root causes instead of patching single cases.

## Core Principles

1. **Goal & Scope First**: Clarify expected behavior and edge cases; avoid drive-by refactors or unrelated edits.
2. **Restrained Abstraction, Zero Bloat**: Do not add speculative configs, hooks, layers, or extra dependencies.
3. **Root-Cause Fixes, No Special Cases**: Fix underlying rules and logic; never hardcode single-case branches.

## Engineering & Doc Boundaries

- `AGENTS.md` and [Architecture](doc/ARCHITECTURE.md) are human-owned; do not rewrite principles or layer boundaries without approval.
- Keep zero runtime dependencies (Python 3.11+ standard library only).
- Do not add Markdown files outside `repo_guard.toml`'s `allowed_md` whitelist.
- Perform development in an isolated sibling `git worktree` (`../wt-<task>`) and remove it right after merging to `main`.
- Before committing, pass `python -B -m pytest -q -o cache_dir=.build/pytest-cache` and `python -B -m repo_guard check --strict` (or set `PYTHONDONTWRITEBYTECODE=1`).
- Never commit local usernames, absolute drive/home paths, or secrets.
