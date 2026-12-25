"""Tests for multiset baseline ratchet and [[custom_checks]] runner."""

from __future__ import annotations

import json
from pathlib import Path
import sys

from maxwell.baseline import apply_baseline, extract_baseline_counts, load_baseline, save_baseline
from maxwell.cli import main
from maxwell.config import CustomCheckConfig
from maxwell.custom_gate import check_custom


def test_baseline_ratchet_line_shift_new_warning_and_stale(tmp_path: Path, capsys) -> None:
    (tmp_path / "maxwell.toml").write_text(
        '[baseline]\nfile = ".maxwell_baseline.json"\n[docs]\nline_limits = {}\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("import json\nVALUE = 1\n", encoding="utf-8")
    (tmp_path / "PLAN.md").write_text("# legacy\n", encoding="utf-8")

    # Freeze existing 2 warnings
    assert main(["baseline", str(tmp_path)]) == 0
    capsys.readouterr()
    assert main(["check", str(tmp_path), "--strict", "--json"]) == 0
    p1 = json.loads(capsys.readouterr().out)
    assert p1["warnings"] == 2
    assert p1["blocking_warnings"] == 0
    assert p1["baselined_warnings"] == 2
    assert p1["stale_baseline"] == 0

    # Shift line number of existing unused import -> stays baselined!
    (tmp_path / "src" / "a.py").write_text("\n\nimport json\nVALUE = 1\n", encoding="utf-8")
    capsys.readouterr()
    assert main(["check", str(tmp_path), "--strict", "--json"]) == 0
    p2 = json.loads(capsys.readouterr().out)
    assert p2["blocking_warnings"] == 0

    # Add a NEW warning -> blocks!
    (tmp_path / "NEW.md").write_text("# new\n", encoding="utf-8")
    capsys.readouterr()
    assert main(["check", str(tmp_path), "--strict", "--json"]) == 1
    p3 = json.loads(capsys.readouterr().out)
    assert p3["blocking_warnings"] == 1
    assert p3["baselined_warnings"] == 2

    # --no-baseline exposes full debt
    capsys.readouterr()
    assert main(["check", str(tmp_path), "--no-baseline", "--strict", "--json"]) == 1
    p4 = json.loads(capsys.readouterr().out)
    assert p4["blocking_warnings"] == 3

    # Fix legacy PLAN.md and NEW.md -> stale_baseline increments
    (tmp_path / "PLAN.md").unlink()
    (tmp_path / "NEW.md").unlink()
    capsys.readouterr()
    assert main(["check", str(tmp_path), "--strict", "--json"]) == 0
    p5 = json.loads(capsys.readouterr().out)
    assert p5["stale_baseline"] == 1


def test_baseline_multiset_counts_duplicate_fingerprints(tmp_path: Path) -> None:
    gates = [{
        "gate": "doc",
        "checks": [
            {"gate": "doc", "rule": "local_path", "level": "warning", "blocking": True, "target": "README.md", "fingerprint": "doc|local_path|README.md"},
        ],
    }]
    counts = extract_baseline_counts(gates)
    bpath = tmp_path / "b.json"
    save_baseline(bpath, counts)
    loaded = load_baseline(bpath)
    assert loaded == {"doc|local_path|README.md": 1}

    # Now 2 identical fingerprints appear -> 1 baselined, 1 blocking!
    gates_two = [{
        "gate": "doc",
        "checks": [
            {"gate": "doc", "rule": "local_path", "level": "warning", "blocking": True, "target": "README.md", "fingerprint": "doc|local_path|README.md"},
            {"gate": "doc", "rule": "local_path", "level": "warning", "blocking": True, "target": "README.md", "fingerprint": "doc|local_path|README.md"},
        ],
    }]
    stats = apply_baseline(gates_two, loaded)
    assert stats == {"matched": 1, "stale": 0}
    assert gates_two[0]["baselined_warnings"] == 1
    assert gates_two[0]["blocking_warnings"] == 1


def test_custom_checks_modes_and_errors(tmp_path: Path) -> None:
    assert check_custom(tmp_path, ())["skipped"] is True
    res = check_custom(
        tmp_path,
        (
            CustomCheckConfig(name="pass", command=(sys.executable, "-c", "pass"), mode="strict"),
            CustomCheckConfig(name="fail_strict", command=(sys.executable, "-c", "import sys; print('boom'); sys.exit(2)"), mode="strict"),
            CustomCheckConfig(name="fail_warn", command=(sys.executable, "-c", "import sys; sys.exit(3)"), mode="warn"),
            CustomCheckConfig(name="skipped_off", command=("nonexistent_cmd_xyz",), mode="off"),
            CustomCheckConfig(name="missing_bin", command=("nonexistent_cmd_xyz",), mode="strict"),
            CustomCheckConfig(name="bad_cwd", command=(sys.executable, "-V"), mode="strict", cwd=".."),
        ),
    )
    assert res["skipped"] is False
    assert res["metrics"]["executed"] == 5
    by_name = {c["rule"]: c for c in res["checks"]}
    assert set(by_name) == {"fail_strict", "fail_warn", "missing_bin", "bad_cwd"}
    assert by_name["fail_strict"]["blocking"] is True
    assert "boom" in by_name["fail_strict"]["message"]
    assert by_name["fail_warn"]["blocking"] is False
    assert by_name["missing_bin"]["blocking"] is True
    assert by_name["bad_cwd"]["blocking"] is True
    assert res["warnings"] == 4
    assert res["blocking_warnings"] == 3


def test_baseline_partial_only_preserves_other_gates_and_custom_cmd_oserror(tmp_path: Path) -> None:
    (tmp_path / "maxwell.toml").write_text(
        '[baseline]\nfile = ".maxwell_baseline.json"\n[docs]\nline_limits = {}\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("import json\n", encoding="utf-8")
    (tmp_path / "PLAN.md").write_text("# legacy\n", encoding="utf-8")

    assert main(["baseline", str(tmp_path)]) == 0
    assert main(["baseline", str(tmp_path), "--only", "code"]) == 0
    saved = json.loads((tmp_path / ".maxwell_baseline.json").read_text(encoding="utf-8"))
    assert "doc|unexpected_md|PLAN.md" in saved["counts"]
    assert "code|dead_code|import|src/a.py|json" in saved["counts"]
    assert main(["baseline", str(tmp_path), "--only", ""]) == 2
    assert main(["check", str(tmp_path), "--only", "", "--strict"]) == 2

    non_exec = tmp_path / "not_exec.md"
    non_exec.write_text("# hi\n", encoding="utf-8")
    extra_checks = [CustomCheckConfig(name="not_exec", command=(str(non_exec),), mode="strict")]
    if sys.platform == "win32":
        shim = tmp_path / "win_ok.cmd"
        shim.write_text("@echo off\r\nexit /b 0\r\n", encoding="utf-8")
        extra_checks.append(CustomCheckConfig(name="win_cmd", command=(str(shim),), mode="strict"))
    custom_res = check_custom(tmp_path, tuple(extra_checks))
    names = {c["rule"] for c in custom_res["checks"]}
    assert "not_exec" in names
    assert "win_cmd" not in names
