"""Markdown whitelist, line limits, link/anchor, and local-path checks."""

from __future__ import annotations

from functools import cache
from html import unescape
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import unquote

from maxwell.config import DocsConfig, is_junction_path, match_glob_path


_LOCAL_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]"
    r"|(?<![A-Za-z0-9_./:-])[\\/]Users[\\/][A-Za-z0-9._-]+"
    r"|(?<![A-Za-z0-9_./:-])[\\/]home[\\/][a-z_][a-z0-9._-]*[\\/]",
    re.ASCII,
)
_REGEX_EXAMPLE_RE = re.compile(
    r"""(?:\bre\.compile\(\s*r?|(?:正则(?:表达式)?|\bregex)\s*[：:]?\s*)(['"`]).*?\1""",
    re.I,
)
_LINK_RE = re.compile(
    r'(?:\]\(\s*|^\s{0,3}\[[^\]]+\]:\s*)'
    r'(?:<([^>]+)>|((?:[^\s()]|\([^()]*\))+))'
)
_EXPLICIT_ANCHOR_RE = re.compile(
    r"""<[\w-]+\b[^>]*?\s(?:id|name)\s*=\s*["']?([^\s"'>]+)""",
    re.I,
)
_URL_RE = re.compile(r"https?://[^\s)]+", re.I)


def match_md_pattern(parts: tuple[str, ...], pattern: str) -> bool:
    """Match relative path segments against a POSIX glob where ``*`` never crosses ``/``."""
    return match_glob_path("/".join(parts), pattern)


def _is_ignored(rel_posix: str, patterns: tuple[str, ...]) -> bool:
    return any(match_glob_path(rel_posix, pat) for pat in patterns)


def _is_allowed_path(root: Path, path: Path, skip_fold: set[str]) -> bool:
    if not path.is_relative_to(root):
        return False
    parts = path.relative_to(root).parts
    if any(
        part.rstrip(". ").casefold() in skip_fold or part.casefold().endswith(".egg-info")
        for part in parts
    ):
        return False
    cursor = root
    for part in parts:
        cursor = cursor / part
        if cursor.is_symlink() or is_junction_path(cursor):
            return False
    return True


def _iter_files(directory: Path, skip_fold: set[str]):
    with os.scandir(directory) as entries:
        for entry in entries:
            lowered = entry.name.casefold()
            if lowered in skip_fold or lowered.endswith(".egg-info") or entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                if not is_junction_path(entry.path):
                    yield from _iter_files(Path(entry.path), skip_fold)
            elif entry.is_file(follow_symlinks=False):
                yield Path(entry.path)


def _is_closing_fence(line: str, fence: str) -> bool:
    closing = re.match(r"^ {0,3}(`{3,}|~{3,})[ \t]*$", line)
    return closing is not None and closing[1][0] == fence[0] and len(closing[1]) >= len(fence)


def _iter_markdown_lines(lines: list[str]):
    fence = ""
    for number, line in enumerate(lines, 1):
        if fence:
            if _is_closing_fence(line, fence):
                fence = ""
            continue
        opening = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if opening and not (opening[1][0] == "`" and "`" in opening[2]):
            fence = opening[1]
        else:
            yield number, line


def _strip_inline_code(line: str) -> str:
    out: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        if line[i] != "`":
            out.append(line[i])
            i += 1
            continue
        j = i
        while j < n and line[j] == "`":
            j += 1
        ticks = line[i:j]
        close_re = re.compile(r"(?<!`)" + re.escape(ticks) + r"(?!`)")
        match = close_re.search(line, j)
        if match is not None:
            i = match.end()
        else:
            out.append(ticks)
            i = j
    return "".join(out)


def _extract_anchors(lines: list[str]) -> set[str]:
    result: set[str] = set()
    for _, line in _iter_markdown_lines(lines):
        result.update(_EXPLICIT_ANCHOR_RE.findall(_strip_inline_code(line)))
        heading = re.match(r"^ {0,3}#{1,6}\s+(.+)", line)
        if not heading:
            continue
        title = re.sub(r"\s+#+\s*$", "", heading[1]).strip()
        custom = re.search(r"\s*\{#([^}]+)\}$", title)
        if custom:
            result.add(custom[1])
            title = title[: custom.start()]
        title = re.sub(r"\[([^]]+)\]\([^)]*\)|<[^>]*>", r"\1", title)
        base = re.sub(r"[^\w -]", "", unescape(title).lower()).replace(" ", "-")
        slug = base
        suffix = 0
        while slug in result:
            suffix += 1
            slug = f"{base}-{suffix}"
        result.add(slug)
    return result


def _check_links(root: Path, source: Path, lines: list[str], skip_fold: set[str], get_anchors):
    for number, line in _iter_markdown_lines(lines):
        for match in _LINK_RE.finditer(_strip_inline_code(line)):
            href = unescape(match[1] or match[2])
            if re.match(r"^(?:[a-zA-Z][\w+.-]*:|[/\\])", href):
                continue
            location, _, fragment = href.partition("#")
            location = unquote(location.partition("?")[0]).replace("\\", "/")
            target = Path(os.path.normpath(source.parent / location)) if location else source
            if not _is_allowed_path(root, target, skip_fold):
                continue
            if not target.exists():
                yield href, f"line {number}: broken link target '{href}'"
            elif fragment and target.suffix.lower() == ".md" and target.is_file():
                frag = unquote(fragment)
                anchors = get_anchors(target)
                if frag not in anchors and frag.lower() not in anchors:
                    yield href, f"line {number}: missing anchor '{href}'"


def _gitignored_paths(root: Path, rel_paths: list[str]) -> set[str]:
    if not rel_paths or not (root / ".git").exists():
        return set()
    try:
        completed = subprocess.run(
            ["git", "-C", str(root), "check-ignore", "--stdin", "-z"],
            input="\0".join(rel_paths).encode("utf-8"),
            capture_output=True,
            check=False,
        )
    except FileNotFoundError:
        return set()
    if completed.returncode not in (0, 1):
        return set()
    return {
        raw.decode("utf-8", errors="replace").replace("\\", "/")
        for raw in completed.stdout.split(b"\0")
        if raw
    }


def _check_local_paths(lines: list[str]):
    for number, line in enumerate(lines, 1):
        cleaned = _REGEX_EXAMPLE_RE.sub("", _URL_RE.sub("", line))
        if _LOCAL_PATH_RE.search(cleaned):
            yield f"line {number}: contains local machine path"


def _make_reporter(checks: list[dict[str, object]], is_blocking: bool):
    def report(rule: str, level: str, target: str, message: str, fingerprint: str) -> None:
        checks.append({
            "gate": "doc",
            "rule": rule,
            "level": level,
            "blocking": is_blocking if level == "warning" else False,
            "target": target,
            "fingerprint": fingerprint,
            "message": message,
        })
    return report


def _discover_markdown_files(
    resolved: Path,
    config: DocsConfig,
    skip_fold: set[str],
    report,
) -> tuple[int, list[Path]]:
    discovered = [
        (path, path.relative_to(resolved).as_posix())
        for path in sorted(_iter_files(resolved, skip_fold))
        if path.name.lower().endswith(".md")
    ]
    ignored_md = (
        _gitignored_paths(resolved, [rel for _, rel in discovered])
        if config.ignore_gitignored
        else set()
    )
    allowed_files: list[Path] = []
    md_count = 0
    for path, rel_posix in discovered:
        if rel_posix in ignored_md or _is_ignored(rel_posix, config.ignore_files):
            continue
        md_count += 1
        if any(match_glob_path(rel_posix, pat) for pat in config.allowed_md):
            allowed_files.append(path)
        else:
            report(
                "unexpected_md",
                "warning",
                rel_posix,
                "Markdown file is outside allowed_md whitelist",
                f"doc|unexpected_md|{rel_posix}",
            )
    return md_count, allowed_files


def _check_line_limits(
    resolved: Path,
    config: DocsConfig,
    skip_fold: set[str],
    read_lines,
    report,
) -> None:
    for rel_str, limit in sorted(config.line_limits.items()):
        if _is_ignored(rel_str, config.ignore_files):
            continue
        path = resolved / rel_str
        if not _is_allowed_path(resolved, path, skip_fold) or not path.is_file():
            report("entry_lines", "info", rel_str, "entry document missing", f"doc|entry_lines|{rel_str}")
            continue
        count = len(read_lines(path))
        if count > limit:
            report(
                "entry_lines",
                "warning",
                rel_str,
                f"{count} lines exceeds limit {limit}",
                f"doc|entry_lines|{rel_str}",
            )


def _check_content(
    resolved: Path,
    config: DocsConfig,
    allowed_files: list[Path],
    skip_fold: set[str],
    read_lines,
    get_anchors,
    report,
) -> None:
    for path in allowed_files:
        rel_str = path.relative_to(resolved).as_posix()
        lines = read_lines(path)
        if config.check_links:
            for href, message in _check_links(resolved, path, lines, skip_fold, get_anchors):
                report("broken_link", "warning", rel_str, message, f"doc|broken_link|{rel_str}|{href}")
        if config.check_local_paths:
            for message in _check_local_paths(lines):
                report("local_path", "warning", rel_str, message, f"doc|local_path|{rel_str}")
    if not config.check_local_paths:
        return
    for rel_str in config.path_scan_extra:
        if _is_ignored(rel_str, config.ignore_files):
            continue
        path = resolved / rel_str
        if not _is_allowed_path(resolved, path, skip_fold) or not path.is_file():
            continue
        for message in _check_local_paths(read_lines(path)):
            report("local_path", "warning", rel_str, message, f"doc|local_path|{rel_str}")


def check_docs(root: Path, config: DocsConfig) -> dict[str, object]:
    """Run read-only documentation checks under ``root``."""
    resolved = Path(root).resolve()
    if config.mode == "off":
        return {
            "gate": "doc",
            "mode": "off",
            "skipped": True,
            "reason": "disabled by config",
            "warnings": 0,
            "blocking_warnings": 0,
            "baselined_warnings": 0,
            "info": 0,
            "checks": [],
            "metrics": {"markdown_files": 0},
        }

    skip_fold = {name.casefold() for name in config.skip_dirs}
    checks: list[dict[str, object]] = []
    report = _make_reporter(checks, config.mode == "strict")

    @cache
    def read_lines(path: Path) -> list[str]:
        return path.read_text(encoding="utf-8-sig", errors="replace").splitlines()

    @cache
    def get_anchors(path: Path) -> set[str]:
        return _extract_anchors(read_lines(path))

    md_count, allowed_files = _discover_markdown_files(resolved, config, skip_fold, report)
    _check_line_limits(resolved, config, skip_fold, read_lines, report)
    _check_content(resolved, config, allowed_files, skip_fold, read_lines, get_anchors, report)

    warnings = sum(1 for item in checks if item["level"] == "warning")
    blocking = sum(1 for item in checks if item["level"] == "warning" and item["blocking"])
    return {
        "gate": "doc",
        "mode": config.mode,
        "skipped": False,
        "warnings": warnings,
        "blocking_warnings": blocking,
        "baselined_warnings": 0,
        "info": len(checks) - warnings,
        "checks": checks,
        "metrics": {"markdown_files": md_count, "allowed_files": len(allowed_files)},
    }
