"""Allow invoking the CLI via ``python -m repo_guard``."""

from repo_guard.cli import main

raise SystemExit(main())
