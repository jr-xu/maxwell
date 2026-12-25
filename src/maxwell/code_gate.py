"""Zero-dependency Python AST code health checks."""

from __future__ import annotations

import ast
from collections import defaultdict
from dataclasses import dataclass, field
import os
from pathlib import Path
import re

from maxwell.config import DEFAULT_CODE_RULES, CodeConfig, is_junction_path, match_glob_path


VALID_RULES = DEFAULT_CODE_RULES
_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")


@dataclass
class _ScanState:
    package_graph: dict[str, set[str]]
    module_graph: dict[str, set[str]]
    duplicate_defs: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    syntax_errors: list[dict[str, object]] = field(default_factory=list)
    forbidden_hits: list[dict[str, object]] = field(default_factory=list)
    high_complexity: list[dict[str, object]] = field(default_factory=list)
    long_functions: list[dict[str, object]] = field(default_factory=list)
    long_files: list[dict[str, object]] = field(default_factory=list)
    unused_imports: list[dict[str, object]] = field(default_factory=list)
    unused_private_functions: list[dict[str, object]] = field(default_factory=list)
    total_lines: int = 0


def _matches_any(rel_path: str, patterns: tuple[str, ...]) -> bool:
    return any(match_glob_path(rel_path, pat) for pat in patterns)


def _iter_py_files(base_dir: Path, skip_dirs: set[str]) -> list[Path]:
    result: list[Path] = []
    skip_fold = {name.casefold() for name in skip_dirs}
    stack: list[Path] = [base_dir]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    lowered = entry.name.casefold()
                    if lowered in skip_fold or lowered.endswith(".egg-info") or entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if not is_junction_path(entry.path):
                            stack.append(Path(entry.path))
                    elif lowered.endswith(".py") and entry.is_file(follow_symlinks=False):
                        result.append(Path(entry.path))
        except OSError:
            continue
    return sorted(result)


def _module_name(src_root: Path, path: Path) -> str:
    parts = list(path.relative_to(src_root).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _resolve_relative(current_module: str, is_pkg: bool, level: int, module: str | None) -> str | None:
    if not current_module:
        return module
    parts = current_module.split(".")
    base = parts if is_pkg else parts[:-1]
    drop = level - 1
    if drop > len(base):
        return None
    prefix = base[: len(base) - drop] if drop > 0 else base
    if module:
        return ".".join([*prefix, module]) if prefix else module
    return ".".join(prefix) if prefix else None


def _tarjan_sccs(graph: dict[str, set[str]]) -> list[list[str]]:
    index = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlinks: dict[str, int] = {}
    sccs: list[list[str]] = []

    def strongconnect(node: str) -> None:
        nonlocal index
        indices[node] = index
        lowlinks[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)
        for neighbor in sorted(graph.get(node, ())):
            if neighbor not in graph:
                continue
            if neighbor not in indices:
                strongconnect(neighbor)
                lowlinks[node] = min(lowlinks[node], lowlinks[neighbor])
            elif neighbor in on_stack:
                lowlinks[node] = min(lowlinks[node], indices[neighbor])
        if lowlinks[node] == indices[node]:
            component: list[str] = []
            while True:
                item = stack.pop()
                on_stack.remove(item)
                component.append(item)
                if item == node:
                    break
            if len(component) > 1:
                sccs.append(sorted(component))

    for node in sorted(graph):
        if node not in indices:
            strongconnect(node)
    return sorted(sccs)


def _cyclomatic_complexity(func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    cc = 1
    stack: list[ast.AST] = list(func_node.body)
    branch_nodes = (
        ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler,
        ast.With, ast.AsyncWith, ast.IfExp, ast.Assert,
    )
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, branch_nodes):
            cc += 1
        elif isinstance(node, ast.BoolOp):
            cc += max(0, len(node.values) - 1)
        elif isinstance(node, ast.comprehension):
            cc += len(node.ifs)
        elif isinstance(node, ast.Match):
            cc += len(node.cases)
        stack.extend(ast.iter_child_nodes(node))
    return cc


def _collect_imports(
    tree: ast.Module,
    current_module: str,
    is_pkg: bool,
    all_modules: set[str],
) -> tuple[set[str], set[str]]:
    internal_modules: set[str] = set()
    internal_packages: set[str] = set()
    known_packages = {mod.split(".")[0] for mod in all_modules if mod}

    def add_target(target: str) -> None:
        top = target.split(".")[0] if target else ""
        if top not in known_packages:
            return
        internal_packages.add(top)
        parts = target.split(".")
        while parts:
            candidate = ".".join(parts)
            if candidate in all_modules:
                internal_modules.add(candidate)
                return
            parts.pop()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                add_target(alias.name)
        elif isinstance(node, ast.ImportFrom):
            base = _resolve_relative(current_module, is_pkg, node.level, node.module) if node.level > 0 else node.module
            if not base or base.split(".")[0] not in known_packages:
                continue
            matched = False
            all_submods = bool(node.names)
            for alias in node.names:
                sub = f"{base}.{alias.name}" if alias.name != "*" else ""
                if sub and sub in all_modules:
                    internal_packages.add(base.split(".")[0])
                    internal_modules.add(sub)
                    matched = True
                else:
                    all_submods = False
            if not (matched and all_submods):
                add_target(base)
    return internal_modules, internal_packages


def _is_private_name(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _collect_all_exports(tree: ast.Module) -> set[str]:
    exports: set[str] = set()
    for stmt in tree.body:
        is_all = (
            (
                isinstance(stmt, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "__all__" for t in stmt.targets)
            )
            or (
                isinstance(stmt, ast.AugAssign)
                and isinstance(stmt.target, ast.Name)
                and stmt.target.id == "__all__"
            )
            or (
                isinstance(stmt, ast.AnnAssign)
                and isinstance(stmt.target, ast.Name)
                and stmt.target.id == "__all__"
                and stmt.value is not None
            )
        )
        if not is_all or stmt.value is None:
            continue
        for node in ast.walk(stmt.value):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                exports.add(node.value)
    return exports


def _collect_string_idents(expr: ast.AST | None, out: set[str]) -> None:
    if expr is None:
        return
    for node in ast.walk(expr):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            out.update(_IDENT_RE.findall(node.value))


def _collect_type_param_idents(node: ast.AST, idents: set[str]) -> None:
    for param in getattr(node, "type_params", ()):
        _collect_string_idents(getattr(param, "bound", None), idents)
        _collect_string_idents(getattr(param, "default_value", None), idents)


def _collect_call_annotation_idents(node: ast.Call, idents: set[str]) -> None:
    func = node.func
    name = func.id if isinstance(func, ast.Name) else (func.attr if isinstance(func, ast.Attribute) else "")
    if name == "cast" and node.args:
        _collect_string_idents(node.args[0], idents)
    elif name in ("TypeVar", "ParamSpec", "TypeVarTuple"):
        for arg in node.args[1:]:
            _collect_string_idents(arg, idents)
        for kw in node.keywords:
            if kw.arg in ("bound", "default"):
                _collect_string_idents(kw.value, idents)


def _collect_annotation_idents(root_node: ast.AST) -> set[str]:
    idents: set[str] = set()
    for node in ast.walk(root_node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _collect_type_param_idents(node, idents)
            _collect_string_idents(node.returns, idents)
            args = node.args
            for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
                _collect_string_idents(arg.annotation, idents)
            _collect_string_idents(args.vararg.annotation if args.vararg else None, idents)
            _collect_string_idents(args.kwarg.annotation if args.kwarg else None, idents)
        elif isinstance(node, ast.ClassDef):
            _collect_type_param_idents(node, idents)
            for base in node.bases:
                if isinstance(base, ast.Subscript):
                    _collect_string_idents(base.slice, idents)
        elif isinstance(node, ast.AnnAssign):
            _collect_string_idents(node.annotation, idents)
        elif type(node).__name__ == "TypeAlias":
            _collect_type_param_idents(node, idents)
            _collect_string_idents(getattr(node, "value", None), idents)
        elif isinstance(node, ast.Call):
            _collect_call_annotation_idents(node, idents)
    return idents


def _collect_name_loads(root_node: ast.AST, *, exclude: ast.AST | None = None) -> set[str]:
    loads: set[str] = set()
    stack: list[ast.AST] = [root_node]
    while stack:
        node = stack.pop()
        if node is exclude:
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            loads.add(node.id)
        stack.extend(ast.iter_child_nodes(node))
    return loads


def _collect_repo_external_refs(root: Path, scan_roots: tuple[str, ...], skip_dirs: set[str]) -> dict[str, set[Path]]:
    refs: dict[str, set[Path]] = defaultdict(set)
    for rel_root in scan_roots:
        base_dir = root / rel_root
        if not base_dir.is_dir():
            continue
        for path in _iter_py_files(base_dir, skip_dirs):
            resolved = path.resolve()
            try:
                tree = ast.parse(path.read_text(encoding="utf-8-sig", errors="replace"), filename=str(path))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        if alias.name != "*":
                            refs[alias.name].add(resolved)
                elif isinstance(node, ast.Attribute):
                    refs[node.attr].add(resolved)
    return refs


def _is_type_checking_guard(test: ast.expr) -> bool:
    return (
        (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING")
        or (isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")
    )


def _iter_checked_imports(stmts: list[ast.stmt], *, recurse_control_flow: bool) -> list[ast.Import | ast.ImportFrom]:
    imports: list[ast.Import | ast.ImportFrom] = []
    stack: list[ast.stmt] = list(reversed(stmts))
    while stack:
        stmt = stack.pop()
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            imports.append(stmt)
        elif isinstance(stmt, ast.If) and (recurse_control_flow or _is_type_checking_guard(stmt.test)):
            stack.extend(reversed(stmt.orelse))
            stack.extend(reversed(stmt.body))
        elif recurse_control_flow and isinstance(stmt, (ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith)):
            if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
                stack.extend(reversed(stmt.orelse))
            stack.extend(reversed(stmt.body))
        elif recurse_control_flow and isinstance(stmt, ast.Match):
            for case in reversed(stmt.cases):
                stack.extend(reversed(case.body))
    return imports


def _record_unused_imports(
    import_stmts: list[ast.Import | ast.ImportFrom],
    refs: set[str],
    rel_path: str,
    out: list[dict[str, object]],
) -> None:
    for stmt in import_stmts:
        if isinstance(stmt, ast.ImportFrom) and stmt.module == "__future__":
            continue
        is_from = isinstance(stmt, ast.ImportFrom)
        for alias in stmt.names:
            if alias.asname == alias.name or (is_from and alias.name == "*"):
                continue
            bound = alias.asname or (alias.name if is_from else alias.name.split(".")[0])
            if bound not in refs:
                target = f"{stmt.module}.{alias.name}" if (is_from and stmt.module) else alias.name
                out.append({"file": rel_path, "line": stmt.lineno, "name": bound, "target": target})


def _scan_dead_code(
    tree: ast.Module,
    path: Path,
    rel_path: str,
    external_refs: dict[str, set[Path]],
    state: _ScanState,
) -> None:
    exports = _collect_all_exports(tree)
    mod_refs = _collect_name_loads(tree) | _collect_annotation_idents(tree) | exports
    if path.name != "__init__.py":
        mod_imports = _iter_checked_imports(tree.body, recurse_control_flow=False)
        _record_unused_imports(mod_imports, mod_refs, rel_path, state.unused_imports)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_imports = _iter_checked_imports(node.body, recurse_control_flow=True)
                if fn_imports:
                    fn_refs = _collect_name_loads(node) | _collect_annotation_idents(node)
                    _record_unused_imports(fn_imports, fn_refs, rel_path, state.unused_imports)
    resolved = path.resolve()
    for stmt in tree.body:
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if stmt.decorator_list or not _is_private_name(stmt.name) or stmt.name in exports:
            continue
        if stmt.name in _collect_name_loads(tree, exclude=stmt):
            continue
        if any(ref_path != resolved for ref_path in external_refs.get(stmt.name, ())):
            continue
        state.unused_private_functions.append({"file": rel_path, "line": stmt.lineno, "function": stmt.name})


def _check_dag(
    dag_rules: dict[str, tuple[str, ...]],
    package_graph: dict[str, set[str]],
    module_graph: dict[str, set[str]],
) -> list[dict[str, str]]:
    violations: list[dict[str, str]] = []
    for source, allowed in sorted(dag_rules.items()):
        allowed_set = set(allowed)
        graph = module_graph if "." in source else package_graph
        if source not in graph:
            continue
        for target in sorted(dep for dep in graph[source] if dep not in allowed_set):
            violations.append({"source": source, "target": target})
    return violations


def _record_func_metrics(tree: ast.Module, rel_path: str, config: CodeConfig, state: _ScanState) -> None:
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        cc = _cyclomatic_complexity(node)
        if cc > config.max_cc:
            state.high_complexity.append({"file": rel_path, "function": node.name, "line": node.lineno, "cc": cc})
        length = (node.end_lineno or node.lineno) - node.lineno + 1
        if config.max_func_lines > 0 and length > config.max_func_lines:
            state.long_functions.append({"file": rel_path, "function": node.name, "line": node.lineno, "lines": length})


def _analyze_file(
    resolved: Path,
    path: Path,
    mod: str,
    all_modules: set[str],
    config: CodeConfig,
    token_re: re.Pattern[str] | None,
    helper_names: set[str],
    external_refs: dict[str, set[Path]],
    state: _ScanState,
) -> None:
    rel_path = path.relative_to(resolved).as_posix()
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    lines = text.splitlines()
    state.total_lines += len(lines)
    if config.max_file_lines > 0 and len(lines) > config.max_file_lines:
        state.long_files.append({"file": rel_path, "lines": len(lines)})
    if token_re is not None:
        for lineno, line in enumerate(lines, 1):
            for match in token_re.finditer(line):
                state.forbidden_hits.append({"file": rel_path, "line": lineno, "token": match.group(0)})
    try:
        tree = ast.parse(text, filename=rel_path)
    except SyntaxError as exc:
        state.syntax_errors.append({"file": rel_path, "line": exc.lineno or 1, "message": exc.msg})
        return
    _record_func_metrics(tree, rel_path, config, state)
    _scan_dead_code(tree, path, rel_path, external_refs, state)
    src_pkg = mod.split(".")[0] if mod else ""
    imp_mods, imp_pkgs = _collect_imports(tree, mod, path.name == "__init__.py", all_modules)
    if src_pkg in state.package_graph:
        state.package_graph[src_pkg].update(p for p in imp_pkgs if p != src_pkg)
    if mod in state.module_graph:
        state.module_graph[mod].update(m for m in imp_mods if m != mod)
    if helper_names:
        for name in {
            stmt.name
            for stmt in tree.body
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name in helper_names
        }:
            state.duplicate_defs[name].append(rel_path)


def _add_structure_checks(add, active_rules: set[str], dag_violations, pkg_cycles, mod_cycles, dup_helpers) -> None:
    if "dag" in active_rules:
        for item in dag_violations:
            pair = f"{item['source']} -> {item['target']}"
            add("dag", pair, f"Disallowed dependency {pair}", f"code|dag|{item['source']}->{item['target']}")
    if "cycles" in active_rules:
        for scc in pkg_cycles:
            add("cycles", "package_scc", f"Package cycle: {' <-> '.join(scc)}", f"code|cycles|package|{','.join(scc)}")
        for scc in mod_cycles:
            add("cycles", "module_scc", f"Module cycle ({len(scc)}): {', '.join(scc)}", f"code|cycles|module|{','.join(scc)}")
    if "duplicates" in active_rules:
        for name, files in dup_helpers.items():
            add("duplicates", name, f"Helper '{name}' defined in {len(files)} files: {', '.join(files)}", f"code|duplicates|{name}")


def _add_file_checks(add, active_rules: set[str], config: CodeConfig, state: _ScanState) -> None:
    for err in state.syntax_errors:
        rel = str(err["file"])
        add("syntax_error", f"{rel}:{err['line']}", f"Syntax error: {err['message']}", f"code|syntax_error|{rel}", rel)
    if "tokens" in active_rules:
        for hit in state.forbidden_hits:
            rel, tok = str(hit["file"]), str(hit["token"])
            add("tokens", f"{rel}:{hit['line']}", f"Forbidden token '{tok}'", f"code|tokens|{rel}|{tok}", rel)
    if "complexity" in active_rules:
        for item in state.high_complexity:
            rel, fn = str(item["file"]), str(item["function"])
            add("complexity", f"{rel}:{item['line']}", f"Function '{fn}' has CC={item['cc']} > {config.max_cc}", f"code|complexity|{rel}|{fn}", rel)
    if "func_lines" in active_rules and config.max_func_lines > 0:
        for item in state.long_functions:
            rel, fn = str(item["file"]), str(item["function"])
            add("func_lines", f"{rel}:{item['line']}", f"Function '{fn}' has {item['lines']} lines > {config.max_func_lines}", f"code|func_lines|{rel}|{fn}", rel)
    if "file_lines" in active_rules and config.max_file_lines > 0:
        for item in state.long_files:
            rel = str(item["file"])
            add("file_lines", rel, f"{item['lines']} lines exceeds max_file_lines={config.max_file_lines}", f"code|file_lines|{rel}", rel)
    if "dead_code" in active_rules:
        for item in state.unused_imports:
            rel, name = str(item["file"]), str(item["name"])
            add("dead_code", f"{rel}:{item['line']}", f"Unused import '{name}' ({item['target']})", f"code|dead_code|import|{rel}|{name}", rel)
        for item in state.unused_private_functions:
            rel, fn = str(item["file"]), str(item["function"])
            add("dead_code", f"{rel}:{item['line']}", f"Unused private function '{fn}'", f"code|dead_code|func|{rel}|{fn}", rel)


def _skipped_result(reason: str, mode: str) -> dict[str, object]:
    return {
        "gate": "code",
        "mode": mode,
        "skipped": True,
        "reason": reason,
        "warnings": 0,
        "blocking_warnings": 0,
        "baselined_warnings": 0,
        "info": 0,
        "checks": [],
        "metrics": {"file_count": 0, "line_count": 0},
    }


def _discover_source_modules(resolved: Path, config: CodeConfig, skip_dirs: set[str]) -> dict[Path, str]:
    file_modules: dict[Path, str] = {}
    for rel_root in config.source_roots:
        src_dir = resolved / rel_root
        if not src_dir.is_dir():
            continue
        for path in _iter_py_files(src_dir, skip_dirs):
            if not _matches_any(path.relative_to(resolved).as_posix(), config.ignore_files):
                file_modules.setdefault(path, _module_name(src_dir, path))
    return file_modules


def check_code(root: Path, config: CodeConfig) -> dict[str, object]:
    """Run Python AST checks; automatically skips when no Python sources exist."""
    resolved = Path(root).resolve()
    if config.mode == "off":
        return _skipped_result("disabled by config", "off")
    skip_dirs = set(config.skip_dirs)
    file_modules = _discover_source_modules(resolved, config, skip_dirs)
    if not file_modules:
        return _skipped_result("no Python source files", config.mode)

    all_modules = set(file_modules.values())
    packages = sorted({mod.split(".")[0] for mod in all_modules if mod})
    state = _ScanState(
        package_graph={pkg: set() for pkg in packages},
        module_graph={mod: set() for mod in all_modules if mod},
    )
    token_re = re.compile("|".join(re.escape(t) for t in config.forbidden_tokens)) if config.forbidden_tokens else None
    helper_names = set(config.duplicate_helpers)
    ref_roots = tuple(dict.fromkeys((*config.source_roots, *config.extra_reference_roots)))
    external_refs = _collect_repo_external_refs(resolved, ref_roots, skip_dirs)

    for path, mod in sorted(file_modules.items()):
        _analyze_file(resolved, path, mod, all_modules, config, token_re, helper_names, external_refs, state)

    dup_ignores = config.rule_ignores.get("duplicates", ())
    duplicate_helpers = {
        k: sorted(f for f in v if not _matches_any(f, dup_ignores))
        for k, v in sorted(state.duplicate_defs.items())
    }
    duplicate_helpers = {k: v for k, v in duplicate_helpers.items() if len(v) > 1}
    package_cycles = _tarjan_sccs(state.package_graph)
    module_cycles = _tarjan_sccs(state.module_graph)
    dag_violations = _check_dag(config.dag, state.package_graph, state.module_graph)

    state.high_complexity.sort(key=lambda i: (-int(i["cc"]), str(i["file"]), int(i["line"])))
    state.long_functions.sort(key=lambda i: (-int(i["lines"]), str(i["file"]), int(i["line"])))
    state.long_files.sort(key=lambda i: (-int(i["lines"]), str(i["file"])))
    state.unused_imports.sort(key=lambda i: (str(i["file"]), int(i["line"]), str(i["name"])))
    state.unused_private_functions.sort(key=lambda i: (str(i["file"]), int(i["line"]), str(i["function"])))

    checks: list[dict[str, object]] = []
    warn_rules = set(config.warn_rules)

    def add(rule: str, target: str, message: str, fingerprint: str, file_path: str = "") -> None:
        if file_path and _matches_any(file_path, config.rule_ignores.get(rule, ())):
            return
        checks.append({
            "gate": "code",
            "rule": rule,
            "level": "warning",
            "blocking": config.mode == "strict" and rule not in warn_rules,
            "target": target,
            "fingerprint": fingerprint,
            "message": message,
        })

    active_rules = {r for r in config.rules if r in VALID_RULES}
    _add_structure_checks(add, active_rules, dag_violations, package_cycles, module_cycles, duplicate_helpers)
    _add_file_checks(add, active_rules, config, state)
    return {
        "gate": "code",
        "mode": config.mode,
        "skipped": False,
        "warnings": len(checks),
        "blocking_warnings": sum(1 for item in checks if item["blocking"]),
        "baselined_warnings": 0,
        "info": 0,
        "checks": checks,
        "metrics": {
            "packages": packages,
            "file_count": len(file_modules),
            "line_count": state.total_lines,
            "syntax_errors": state.syntax_errors,
            "dag_violations": dag_violations,
            "package_cycles": package_cycles,
            "module_cycles": module_cycles,
            "forbidden_tokens": state.forbidden_hits,
            "duplicate_helpers": duplicate_helpers,
            "high_complexity": state.high_complexity,
            "long_functions": state.long_functions,
            "long_files": state.long_files,
            "unused_imports": state.unused_imports,
            "unused_private_functions": state.unused_private_functions,
        },
    }
