"""Tests for doc_gate whitelist, segment globbing, line limits, links, and local paths."""

from __future__ import annotations

from pathlib import Path
import subprocess

from maxwell.config import DocsConfig
from maxwell.doc_gate import check_docs, match_md_pattern


def _put(root: Path, rel: str, text: str = "") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def test_match_md_pattern_segment_semantics() -> None:
    assert match_md_pattern(("doc", "ARCHITECTURE.md"), "doc/*.md")
    assert not match_md_pattern(("doc", "nested", "x.md"), "doc/*.md")
    assert match_md_pattern(("doc", "a", "b", "x.md"), "doc/**/*.md")
    assert match_md_pattern(("doc", "x.md"), "doc/**/*.md")
    assert match_md_pattern(("doc", "evidence", "exp1", "summary.md"), "doc/evidence/*/*.md")
    assert not match_md_pattern(("doc", "evidence", "exp1", "sub", "deep.md"), "doc/evidence/*/*.md")


def test_whitelist_and_skipped_dirs(tmp_path: Path) -> None:
    for rel in (
        "AGENTS.md",
        "README.md",
        "doc/ARCHITECTURE.md",
        "doc/evidence/README.md",
        "doc/evidence/exp1/summary.md",
        ".pytest_cache/README.md",
        "node_modules/pkg/README.md",
        "src/demo.egg-info/NOTES.md",
    ):
        _put(tmp_path, rel, "# ok\n")
    for rel in ("PLAN.md", "doc/nested/x.md", "src/NOTES.md", "doc/evidence/loose.md"):
        _put(tmp_path, rel, "# bad\n")

    res = check_docs(tmp_path, DocsConfig())
    warns = {(c["rule"], c["target"]) for c in res["checks"] if c["level"] == "warning"}
    assert warns == {
        ("unexpected_md", "PLAN.md"),
        ("unexpected_md", "doc/nested/x.md"),
        ("unexpected_md", "src/NOTES.md"),
        ("unexpected_md", "doc/evidence/loose.md"),
    }


def test_line_limits_links_and_anchors(tmp_path: Path) -> None:
    _put(tmp_path, "AGENTS.md", "line\n" * 6)
    _put(
        tmp_path,
        "doc/ARCHITECTURE.md",
        '## 接口 API！\n## 接口 API！\n<a id="custom"></a>\n',
    )
    _put(tmp_path, "doc/prd/a b.md", "## 章节\n")
    _put(
        tmp_path,
        "README.md",
        (
            "# Start\n"
            "[ok](#start) [upper](#Start) [h](doc/ARCHITECTURE.md#接口-api) "
            "[dup](doc/ARCHITECTURE.md#接口-api-1) [id](doc/ARCHITECTURE.md#custom) "
            "[sp](doc/prd/a%20b.md#%E7%AB%A0%E8%8A%82) [ext](https://example.org#x)\n"
            "`[ignored](missing.md)`\n"
            "~~~\n[ignored](missing.md)\n~~~\n"
            "[bad](missing.md) [noanchor](doc/ARCHITECTURE.md#gone)\n"
        ),
    )
    cfg = DocsConfig(line_limits={"AGENTS.md": 5, "README.md": 80, "doc/ARCHITECTURE.md": 60})
    res = check_docs(tmp_path, cfg)
    warns = [(c["rule"], c["target"]) for c in res["checks"] if c["level"] == "warning"]
    assert ("entry_lines", "AGENTS.md") in warns
    assert warns.count(("broken_link", "README.md")) == 2
    assert len(warns) == 3


def test_local_path_detection(tmp_path: Path) -> None:
    drive = "Z" + ":"
    users = "/" + "Users" + "/"
    home = "/" + "home" + "/"
    _put(
        tmp_path,
        "README.md",
        (
            f"`{drive}\\work`\n"
            f"{users}alice/proj\n"
            f"{home}alice/proj\n"
            "GET /users/profile\n"
            "/users/{id}\n"
            "/home/dashboard\n"
            f"[web](https://example.org{users}a)\n"
        ),
    )
    _put(tmp_path, "cfg.toml", f'path = "{drive}/secret"\n')
    cfg = DocsConfig(path_scan_extra=("cfg.toml",), line_limits={})
    res = check_docs(tmp_path, cfg)
    warns = [(c["rule"], c["target"]) for c in res["checks"] if c["level"] == "warning"]
    assert warns == [
        ("local_path", "README.md"),
        ("local_path", "README.md"),
        ("local_path", "README.md"),
        ("local_path", "cfg.toml"),
    ]


def test_skips_gitignored_markdown_files(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    _put(tmp_path, ".gitignore", "/persona.md\n")
    _put(tmp_path, "persona.md", "# local ignored\n")
    _put(tmp_path, "PLAN.md", "# stray tracked candidate\n")
    _put(tmp_path, "README.md", "# ok\n")
    res = check_docs(tmp_path, DocsConfig(line_limits={}))
    warns = {(c["rule"], c["target"]) for c in res["checks"] if c["level"] == "warning"}
    assert warns == {("unexpected_md", "PLAN.md")}


def test_doc_warn_mode_and_ignore_files(tmp_path: Path) -> None:
    _put(tmp_path, "docs/legacy/old.md", "# old\n")
    _put(tmp_path, "NOTES.md", "# note\n")
    cfg = DocsConfig(mode="warn", ignore_files=("docs/legacy/**",), line_limits={})
    res = check_docs(tmp_path, cfg)
    assert res["warnings"] == 1
    assert res["blocking_warnings"] == 0
    assert res["checks"][0]["target"] == "NOTES.md"
    assert res["checks"][0]["blocking"] is False


def test_markdown_fence_and_double_backtick_parsing(tmp_path: Path) -> None:
    _put(
        tmp_path,
        "README.md",
        (
            "```code``` is inline and must not swallow the rest\n"
            "``[ignored](missing_double.md)``\n"
            "```md\n"
            "    ```\n"
            "[still_fenced](missing_inside.md)\n"
            "```\n"
            "[real_broken](missing_after.md)\n"
        ),
    )
    res = check_docs(tmp_path, DocsConfig(line_limits={}))
    msgs = [str(c["message"]) for c in res["checks"] if c["rule"] == "broken_link"]
    assert len(msgs) == 1
    assert "missing_after.md" in msgs[0]
