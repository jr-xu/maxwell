"""Multiset baseline ratchet: freeze existing debt and block only new regressions."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path


BASELINE_VERSION = 1


def _item_fingerprint(item: dict[str, object]) -> str:
    raw = item.get("fingerprint")
    if isinstance(raw, str) and raw:
        return raw
    return f"{item.get('gate', '')}|{item.get('rule', '')}|{item.get('target', '')}"


def extract_baseline_counts(gates: list[dict[str, object]]) -> dict[str, int]:
    """Count warning fingerprints across gate results."""
    counts: Counter[str] = Counter()
    for gate in gates:
        for item in gate.get("checks", ()):
            if item.get("level") == "warning":
                counts[_item_fingerprint(item)] += 1
    return {key: counts[key] for key in sorted(counts)}


def load_baseline(path: Path) -> dict[str, int]:
    """Load baseline counts from JSON file; returns empty dict if file does not exist."""
    if not path.is_file():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict) or not isinstance(payload.get("counts"), dict):
        raise ValueError(f"Invalid baseline file format: {path}")
    return {str(k): int(v) for k, v in payload["counts"].items() if int(v) > 0}


def save_baseline(path: Path, counts: dict[str, int]) -> None:
    """Persist baseline counts deterministically as UTF-8 LF JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": BASELINE_VERSION,
        "counts": {key: int(counts[key]) for key in sorted(counts)},
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def apply_baseline(
    gates: list[dict[str, object]],
    baseline_counts: dict[str, int],
) -> dict[str, int]:
    """Suppress matching historical warnings while keeping new warnings blocking."""
    remaining = {k: int(v) for k, v in baseline_counts.items() if int(v) > 0}
    matched = 0
    for gate in gates:
        checks = gate.get("checks", [])
        for item in checks:
            if item.get("level") != "warning":
                continue
            fp = _item_fingerprint(item)
            if remaining.get(fp, 0) > 0:
                remaining[fp] -= 1
                item["baselined"] = True
                item["blocking"] = False
                matched += 1
            else:
                item["baselined"] = False
        gate["blocking_warnings"] = sum(
            1 for item in checks if item.get("level") == "warning" and item.get("blocking", True)
        )
        gate["baselined_warnings"] = sum(1 for item in checks if item.get("baselined"))
    return {"matched": matched, "stale": sum(remaining.values())}
