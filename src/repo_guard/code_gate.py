"""Zero-dependency Python AST code health checks."""

from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path
import re

from repo_guard.config import CodeConfig, match_glob_path


VALID_RULES = ("dag", "cycles", "tokens", "duplicates", "complexity", "file_lines", "dead_code")
_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")


def _matches_any(rel_path: str, patterns: tuple[str, ...]) -> bool:
    return any(match_glob_path(rel_path, pat) for pat in patterns)


def _iter_py_files(base_dir: Path, skip_dirs: set[str]) -> list[Path]:
    result: list[Path] = []
    for path in sorted(base_dir.rglob("*.py")):
        rel_parts = path.relative_to(base_dir).parts
        if any(part in skip_dirs or part.endswith(".egg-info") for part in rel_parts):
            continue
        result.append(path)
    return result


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
        ast.If,
        ast.For,
        ast.AsyncFor,
        ast.While,
        ast.ExceptHandler,
        ast.With,
        ast.AsyncWith,
        ast.IfExp,
        ast.Assert,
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
        if not target:
            return
        top = target.split(".")[0]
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
            base = (
                _resolve_relative(current_module, is_pkg, node.level, node.module)
                if node.level > 0
                else node.module
            )
            if not base:
                continue
            top = base.split(".")[0]
            if top not in known_packages:
                continue
            matched_submodules = False
            all_aliases_are_submodules = bool(node.names)
            for alias in node.names:
                sub = f"{base}.{alias.name}" if alias.name != "*" else ""
                if sub and sub in all_modules:
                    internal_packages.add(top)
                    internal_modules.add(sub)
                    matched_submodules = True
                else:
                    all_aliases_are_submodules = False
            if not (matched_submodules and all_aliases_are_submodules):
                add_target(base)
    return internal_modules, internal_packages


def _is_private_name(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _collect_all_exports(tree: ast.Module) -> set[str]:
    exports: set[str] = set()
    for stmt in tree.body:
        target_is_all = (
            isinstance(stmt, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "__all__" for t in stmt.targets)
        ) or (
            isinstance(stmt, ast.AugAssign)
            and isinstance(stmt.target, ast.Name)
            and stmt.target.id == "__all__"
        )
        if not target_is_all:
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


def _collect_annotation_idents(root_node: ast.AST) -> set[str]:
    idents: set[str] = set()
    for node in ast.walk(root_node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _collect_string_idents(node.returns, idents)
            args = node.args
            for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
                _collect_string_idents(arg.annotation, idents)
            if args.vararg is not None:
                _collect_string_idents(args.vararg.annotation, idents)
            if args.kwarg is not None:
                _collect_string_idents(args.kwarg.annotation, idents)
        elif isinstance(node, ast.AnnAssign):
            _collect_string_idents(node.annotation, idents)
        elif isinstance(node, ast.Call) and node.args:
            func = node.func
            is_cast = (
                (isinstance(func, ast.Name) and func.id == "cast")
                or (isinstance(func, ast.Attribute) and func.attr == "cast")
            )
            if is_cast:
                _collect_string_idents(node.args[0], idents)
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
            text = path.read_text(encoding="utf-8-sig", errors="replace")
            try:
                tree = ast.parse(text, filename=str(path))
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


def _iter_checked_imports(
    stmts: list[ast.stmt],
    *,
    recurse_control_flow: bool,
) -> list[ast.Import | ast.ImportFrom]:
    imports: list[ast.Import | ast.ImportFrom] = []
    stack: list[ast.stmt] = list(reversed(stmts))
    while stack:
        stmt = stack.pop()
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            imports.append(stmt)
        elif isinstance(stmt, ast.If):
            if recurse_control_flow or _is_type_checking_guard(stmt.test):
                stack.extend(reversed(stmt.orelse))
                stack.extend(reversed(stmt.body))
        elif recurse_control_flow:
            if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith)):
                if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
                    stack.extend(reversed(stmt.orelse))
                stack.extend(reversed(stmt.body))
            elif isinstance(stmt, ast.Match):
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
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.asname == alias.name:
                    continue
                bound = alias.asname or alias.name.split(".")[0]
                if bound not in refs:
                    out.append({"file": rel_path, "line": stmt.lineno, "name": bound, "target": alias.name})
        elif stmt.module != "__future__":
            for alias in stmt.names:
                if alias.name == "*" or alias.asname == alias.name:
                    continue
                bound = alias.asname or alias.name
                if bound not in refs:
                    target = f"{stmt.module}.{alias.name}" if stmt.module else alias.name
                    out.append({"file": rel_path, "line": stmt.lineno, "name": bound, "target": target})


def _scan_dead_code(
    tree: ast.Module,
    path: Path,
    rel_path: str,
    external_refs: dict[str, set[Path]],
    unused_imports: list[dict[str, object]],
    unused_private_functions: list[dict[str, object]],
) -> None:
    exports = _collect_all_exports(tree)
    mod_refs = _collect_name_loads(tree) | _collect_annotation_idents(tree) | exports
    if path.name != "__init__.py":
        mod_imports = _iter_checked_imports(tree.body, recurse_control_flow=False)
        _record_unused_imports(mod_imports, mod_refs, rel_path, unused_imports)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_imports = _iter_checked_imports(node.body, recurse_control_flow=True)
                if fn_imports:
                    fn_refs = _collect_name_loads(node) | _collect_annotation_idents(node)
                    _record_unused_imports(fn_imports, fn_refs, rel_path, unused_imports)
    resolved = path.resolve()
    for stmt in tree.body:
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not _is_private_name(stmt.name) or stmt.name in exports:
            continue
        if stmt.name in _collect_name_loads(tree, exclude=stmt):
            continue
        if any(ref_path != resolved for ref_path in external_refs.get(stmt.name, ())):
            continue
        unused_private_functions.append({"file": rel_path, "line": stmt.lineno, "function": stmt.name})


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


def _build_checks(
    active_rules: set[str],
    effective_mode: str,
    warn_rules: set[str],
    rule_ignores: dict[str, tuple[str, ...]],
    dag_violations: list[dict[str, str]],
    package_cycles: list[list[str]],
    module_cycles: list[list[str]],
    forbidden_hits: list[dict[str, object]],
    duplicate_helpers: dict[str, list[str]],
    high_complexity: list[dict[str, object]],
    long_files: list[dict[str, object]],
    unused_imports: list[dict[str, object]],
    unused_private_functions: list[dict[str, object]],
    max_cc: int,
    max_file_lines: int,
) -> list[dict[str, object]]:
    checks: list[dict[str, object]] = []

    def add(rule: str, target: str, message: str, fingerprint: str, file_path: str = "") -> None:
        if file_path and _matches_any(file_path, rule_ignores.get(rule, ())):
            return
        checks.append({
            "gate": "code",
            "rule": rule,
            "level": "warning",
            "blocking": effective_mode == "strict" and rule not in warn_rules,
            "target": target,
            "fingerprint": fingerprint,
            "message": message,
        })

    if "dag" in active_rules:
        for item in dag_violations:
            pair = f"{item['source']} -> {item['target']}"
            add("dag", pair, f"Disallowed dependency {pair}", f"code|dag|{item['source']}->{item['target']}")
    if "cycles" in active_rules:
        for scc in package_cycles:
            joined = ",".join(scc)
            add("cycles", "package_scc", f"Package cycle: {' <-> '.join(scc)}", f"code|cycles|package|{joined}")
        for scc in module_cycles:
            joined = ",".join(scc)
            add("cycles", "module_scc", f"Module cycle ({len(scc)}): {', '.join(scc)}", f"code|cycles|module|{joined}")
    if "tokens" in active_rules:
        for hit in forbidden_hits:
            rel = str(hit["file"])
            tok = str(hit["token"])
            add("tokens", f"{rel}:{hit['line']}", f"Forbidden token '{tok}'", f"code|tokens|{rel}|{tok}", rel)
    if "duplicates" in active_rules:
        for name, files in duplicate_helpers.items():
            add("duplicates", name, f"Helper '{name}' defined in {len(files)} files: {', '.join(files)}", f"code|duplicates|{name}")
    if "complexity" in active_rules:
        for item in high_complexity:
            rel = str(item["file"])
            fn = str(item["function"])
            add("complexity", f"{rel}:{item['line']}", f"Function '{fn}' has CC={item['cc']} > {max_cc}", f"code|complexity|{rel}|{fn}", rel)
    if "file_lines" in active_rules and max_file_lines > 0:
        for item in long_files:
            rel = str(item["file"])
            add("file_lines", rel, f"{item['lines']} lines exceeds max_file_lines={max_file_lines}", f"code|file_lines|{rel}", rel)
    if "dead_code" in active_rules:
        for item in unused_imports:
            rel = str(item["file"])
            name = str(item["name"])
            add("dead_code", f"{rel}:{item['line']}", f"Unused import '{name}' ({item['target']})", f"code|dead_code|import|{rel}|{name}", rel)
        for item in unused_private_functions:
            rel = str(item["file"])
            fn = str(item["function"])
            add("dead_code", f"{rel}:{item['line']}", f"Unused private function '{fn}'", f"code|dead_code|func|{rel}|{fn}", rel)
    return checks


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


def _scan_file_metrics(
    tree: ast.Module,
    lines: list[str],
    rel_path: str,
    token_re: re.Pattern[str] | None,
    max_cc: int,
    max_func_lines: int,
    max_file_lines: int,
    forbidden_hits: list[dict[str, object]],
    high_complexity: list[dict[str, object]],
    long_functions: list[dict[str, object]],
    long_files: list[dict[str, object]],
) -> None:
    if max_file_lines > 0 and len(lines) > max_file_lines:
        long_files.append({"file": rel_path, "lines": len(lines)})
    if token_re is not None:
        for lineno, line in enumerate(lines, 1):
            for match in token_re.finditer(line):
                forbidden_hits.append({"file": rel_path, "line": lineno, "token": match.group(0)})
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            cc = _cyclomatic_complexity(node)
            if cc > max_cc:
                high_complexity.append({"file": rel_path, "function": node.name, "line": node.lineno, "cc": cc})
            length = (node.end_lineno or node.lineno) - node.lineno + 1
            if length > max_func_lines:
                long_functions.append({"file": rel_path, "function": node.name, "line": node.lineno, "lines": length})


def check_code(root: Path, config: CodeConfig) -> dict[str, object]:
    """Run Python AST checks; automatically skips when no Python sources exist."""
    resolved = Path(root).resolve()
    effective_mode = "off" if not config.enabled else config.mode
    if effective_mode == "off":
        return _skipped_result("disabled by config", "off")

    skip_dirs = set(config.skip_dirs)
    file_modules: dict[Path, str] = {}
    for rel_root in config.source_roots:
        src_dir = resolved / rel_root
        if not src_dir.is_dir():
            continue
        for path in _iter_py_files(src_dir, skip_dirs):
            rel_posix = path.relative_to(resolved).as_posix()
            if _matches_any(rel_posix, config.ignore_files):
                continue
            file_modules[path] = _module_name(src_dir, path)

    if not file_modules:
        return _skipped_result("no Python source files", effective_mode)

    active_rules = {r for r in config.rules if r in VALID_RULES}
    all_modules = set(file_modules.values())
    packages = sorted({mod.split(".")[0] for mod in all_modules if mod})
    package_graph: dict[str, set[str]] = {pkg: set() for pkg in packages}
    module_graph: dict[str, set[str]] = {mod: set() for mod in all_modules if mod}
    helper_names = set(config.duplicate_helpers)
    duplicate_defs: dict[str, list[str]] = defaultdict(list)
    forbidden_hits: list[dict[str, object]] = []
    high_complexity: list[dict[str, object]] = []
    long_functions: list[dict[str, object]] = []
    long_files: list[dict[str, object]] = []
    unused_imports: list[dict[str, object]] = []
    unused_private_functions: list[dict[str, object]] = []
    token_re = re.compile("|".join(re.escape(t) for t in config.forbidden_tokens)) if config.forbidden_tokens else None
    ref_roots = tuple(dict.fromkeys((*config.source_roots, *config.extra_reference_roots)))
    external_refs = _collect_repo_external_refs(resolved, ref_roots, skip_dirs)
    total_lines = 0

    for path, mod in sorted(file_modules.items()):
        rel_path = path.relative_to(resolved).as_posix()
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        lines = text.splitlines()
        total_lines += len(lines)
        tree = ast.parse(text, filename=rel_path)

        _scan_file_metrics(
            tree, lines, rel_path, token_re, config.max_cc, config.max_func_lines,
            config.max_file_lines, forbidden_hits, high_complexity, long_functions, long_files,
        )
        _scan_dead_code(tree, path, rel_path, external_refs, unused_imports, unused_private_functions)

        src_pkg = mod.split(".")[0] if mod else ""
        imp_mods, imp_pkgs = _collect_imports(tree, mod, path.name == "__init__.py", all_modules)
        if src_pkg in package_graph:
            package_graph[src_pkg].update(p for p in imp_pkgs if p != src_pkg)
        if mod in module_graph:
            module_graph[mod].update(m for m in imp_mods if m != mod)

        if helper_names:
            seen: set[str] = set()
            for stmt in tree.body:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name in helper_names and stmt.name not in seen:
                    seen.add(stmt.name)
                    duplicate_defs[stmt.name].append(rel_path)

    package_cycles = _tarjan_sccs(package_graph)
    module_cycles = _tarjan_sccs(module_graph)
    dag_violations = _check_dag(config.dag, package_graph, module_graph)
    duplicate_helpers = {k: sorted(v) for k, v in sorted(duplicate_defs.items()) if len(v) > 1}
    high_complexity.sort(key=lambda i: (-int(i["cc"]), str(i["file"]), int(i["line"])))
    long_functions.sort(key=lambda i: (-int(i["lines"]), str(i["file"]), int(i["line"])))
    long_files.sort(key=lambda i: (-int(i["lines"]), str(i["file"])))
    unused_imports.sort(key=lambda i: (str(i["file"]), int(i["line"]), str(i["name"])))
    unused_private_functions.sort(key=lambda i: (str(i["file"]), int(i["line"]), str(i["function"])))

    checks = _build_checks(
        active_rules, effective_mode, set(config.warn_rules), config.rule_ignores,
        dag_violations, package_cycles, module_cycles, forbidden_hits,
        duplicate_helpers, high_complexity, long_files, unused_imports,
        unused_private_functions, config.max_cc, config.max_file_lines,
    )
    blocking = sum(1 for item in checks if item["blocking"])
    return {
        "gate": "code",
        "mode": effective_mode,
        "skipped": False,
        "warnings": len(checks),
        "blocking_warnings": blocking,
        "baselined_warnings": 0,
        "info": 0,
        "checks": checks,
        "metrics": {
            "packages": packages,
            "file_count": len(file_modules),
            "line_count": total_lines,
            "dag_violations": dag_violations,
            "package_cycles": package_cycles,
            "module_cycles": module_cycles,
            "forbidden_tokens": forbidden_hits,
            "duplicate_helpers": duplicate_helpers,
            "high_complexity": high_complexity,
            "long_functions": long_functions,
            "long_files": long_files,
            "unused_imports": unused_imports,
            "unused_private_functions": unused_private_functions,
        },
    }
