"""External command gate runner for ``[[custom_checks]]``."""

from __future__ import annotations

from pathlib import Path
import subprocess

from repo_guard.config import CustomCheckConfig


def _last_output_line(stdout: str, stderr: str) -> str:
    lines = [line.strip() for line in (stderr + "\n" + stdout).splitlines() if line.strip()]
    if not lines:
        return ""
    snippet = lines[-1]
    return snippet if len(snippet) <= 160 else snippet[:157] + "..."


def check_custom(root: Path, configs: tuple[CustomCheckConfig, ...]) -> dict[str, object]:
    """Run configured external command checks inside ``root``."""
    resolved = Path(root).resolve()
    active = [cfg for cfg in configs if cfg.mode != "off"]
    if not active:
        return {
            "gate": "custom",
            "mode": "off",
            "skipped": True,
            "reason": "no custom_checks configured",
            "warnings": 0,
            "blocking_warnings": 0,
            "baselined_warnings": 0,
            "info": 0,
            "checks": [],
            "metrics": {"configured": len(configs), "executed": 0},
        }

    checks: list[dict[str, object]] = []
    for cfg in active:
        workdir = (resolved / cfg.cwd).resolve()
        if not workdir.is_relative_to(resolved) or not workdir.is_dir():
            checks.append({
                "gate": "custom",
                "rule": cfg.name,
                "level": "warning",
                "blocking": cfg.mode == "strict",
                "target": cfg.name,
                "fingerprint": f"custom|{cfg.name}",
                "message": f"Invalid cwd '{cfg.cwd}' (must stay inside repository root)",
            })
            continue
        try:
            completed = subprocess.run(
                list(cfg.command),
                cwd=workdir,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=cfg.timeout_sec,
                check=False,
            )
        except FileNotFoundError:
            checks.append({
                "gate": "custom",
                "rule": cfg.name,
                "level": "warning",
                "blocking": cfg.mode == "strict",
                "target": cfg.name,
                "fingerprint": f"custom|{cfg.name}",
                "message": f"Command not found: {cfg.command[0]}",
            })
            continue
        except subprocess.TimeoutExpired:
            checks.append({
                "gate": "custom",
                "rule": cfg.name,
                "level": "warning",
                "blocking": cfg.mode == "strict",
                "target": cfg.name,
                "fingerprint": f"custom|{cfg.name}",
                "message": f"Command timed out after {cfg.timeout_sec:.0f}s",
            })
            continue
        if completed.returncode != 0:
            tail = _last_output_line(completed.stdout, completed.stderr)
            detail = f": {tail}" if tail else ""
            checks.append({
                "gate": "custom",
                "rule": cfg.name,
                "level": "warning",
                "blocking": cfg.mode == "strict",
                "target": cfg.name,
                "fingerprint": f"custom|{cfg.name}",
                "message": f"exit {completed.returncode}{detail}",
            })

    warnings = len(checks)
    blocking = sum(1 for item in checks if item.get("blocking", True))
    mode = "strict" if any(cfg.mode == "strict" for cfg in active) else "warn"
    return {
        "gate": "custom",
        "mode": mode,
        "skipped": False,
        "warnings": warnings,
        "blocking_warnings": blocking,
        "baselined_warnings": 0,
        "info": 0,
        "checks": checks,
        "metrics": {"configured": len(configs), "executed": len(active)},
    }
