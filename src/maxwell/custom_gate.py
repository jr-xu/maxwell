"""External command gate runner for ``[[custom_checks]]``."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

from maxwell.config import CustomCheckConfig


def _last_output_line(stdout: str, stderr: str) -> str:
    lines = [line.strip() for line in (stderr + "\n" + stdout).splitlines() if line.strip()]
    if not lines:
        return ""
    snippet = lines[-1]
    return snippet if len(snippet) <= 160 else snippet[:157] + "..."


def _warning(cfg: CustomCheckConfig, message: str) -> dict[str, object]:
    return {
        "gate": "custom",
        "rule": cfg.name,
        "level": "warning",
        "blocking": cfg.mode == "strict",
        "target": cfg.name,
        "fingerprint": f"custom|{cfg.name}",
        "message": message,
    }


def _resolve_command(command: tuple[str, ...], workdir: Path) -> list[str]:
    cmd = list(command)
    exe = cmd[0]
    if "/" in exe or "\\" in exe:
        candidate = Path(exe) if Path(exe).is_absolute() else workdir / exe
        found = shutil.which(str(candidate))
        if found:
            cmd[0] = found
        return cmd
    found = shutil.which(exe)
    if found:
        cmd[0] = found
    return cmd


def _run_one(resolved: Path, cfg: CustomCheckConfig) -> dict[str, object] | None:
    workdir = (resolved / cfg.cwd).resolve()
    if not workdir.is_relative_to(resolved) or not workdir.is_dir():
        return _warning(cfg, f"Invalid cwd '{cfg.cwd}' (must stay inside repository root)")
    cmd = _resolve_command(cfg.command, workdir)
    try:
        completed = subprocess.run(
            cmd,
            cwd=workdir,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=cfg.timeout_sec,
            check=False,
        )
    except FileNotFoundError:
        return _warning(cfg, f"Command not found: {cfg.command[0]}")
    except subprocess.TimeoutExpired:
        return _warning(cfg, f"Command timed out after {cfg.timeout_sec:g}s")
    except OSError as exc:
        return _warning(cfg, f"Failed to execute '{cfg.command[0]}': {exc}")
    if completed.returncode == 0:
        return None
    tail = _last_output_line(completed.stdout, completed.stderr)
    return _warning(cfg, f"exit {completed.returncode}: {tail}" if tail else f"exit {completed.returncode}")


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
    checks = [item for cfg in active if (item := _run_one(resolved, cfg)) is not None]
    return {
        "gate": "custom",
        "mode": "strict" if any(cfg.mode == "strict" for cfg in active) else "warn",
        "skipped": False,
        "warnings": len(checks),
        "blocking_warnings": sum(1 for item in checks if item["blocking"]),
        "baselined_warnings": 0,
        "info": 0,
        "checks": checks,
        "metrics": {"configured": len(configs), "executed": len(active)},
    }
