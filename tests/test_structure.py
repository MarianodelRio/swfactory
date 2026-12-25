"""Structural rules for swfactory, enforced with stdlib ast only (fast, no subprocess).

To regenerate the shrink-only allow-lists (ALLOWED_CYCLE_EDGES, ALLOWED_PRIVATE_USES,
ALLOWED_UPWARD_EDGES, SIZE_LIMITS, ALLOWED_PROVIDER_LITERALS) after a rebase or refactor, run:

    uv run python tests/test_structure.py
"""

import ast
from functools import cache
from pathlib import Path

ROOT = Path(__file__).parent.parent
SRC = ROOT / "src" / "swfactory"

# Keyed by dotted module id relative to src/swfactory (e.g. "tasks", later "app.tasks.verify").
PROCESS_ALLOWLIST: dict[str, str] = {
    "board": "starts the detached board server subprocess",
    "git": "runs git and gh",
    "launcher": "runs agent programs (claude, codex, agy)",
    "orca": "runs the orca CLI",
    "runner": "runs the repository's check commands",
    "system": "process helpers shared by the modules above",
    "tasks": "runs the task's setup and check commands",
    "terminals": "runs terminal programs (wt, gnome-terminal, osascript, xdotool...)",
    "workspaces": "runs the workspace setup commands",
}

FORMAT_ONLY: dict[str, str] = {
    "adapters.agents.antigravity": "imports subprocess only for subprocess.list2cmdline",
    "adapters.agents.codex": "imports subprocess only for subprocess.list2cmdline",
}

FORBIDDEN_PROCESS_IMPORTS = {"subprocess", "pty", "multiprocessing"}

CLI_LITERAL_ALLOWLIST = {"git", "orca"}
CLI_BINARIES = {"git", "gh", "orca"}
# Module-level TOML config table/key constants whose tuples happen to start with "git"/"orca".
NON_ARGV_CONSTANTS = {("init_config", "RECONCILED_TABLES"), ("init_config", "UNWRITTEN_KEYS")}

# Directed import edges (importer, imported) that lie inside today's import cycles.
# Shrink-only: never add new edges; remove entries as cycles are broken.
ALLOWED_CYCLE_EDGES: set[tuple[str, str]] = set()

# Cross-module uses of another module's private names: (caller_module_id, "target_module_id._name").
# Shrink-only: expose a public function instead of adding new entries.
ALLOWED_PRIVATE_USES: set[tuple[str, str]] = {
    ('board', 'design._task_block'),
    ('planning', 'design._refuse_rejected'),
    ('trial', 'facts._read_meminfo'),
}

# Target layer hierarchy (lower number = lower layer; imports may only point downward or sideways).
LAYERS: dict[str, int] = {
    "core": 0,
    "domain": 1,
    "adapters": 2,
    "store": 3,
    "app": 4,
    "supervisor": 5,
    "board": 6,
    "cli": 7,
    "entry": 8,
    "__main__": 8,
}

# While modules are flat, map each non-folder module id -> its target layer in LAYERS.
# Shrink-only: remove entries as modules move into their layer folders.
FLAT_LAYER: dict[str, str] = {
    "": "entry",
    "activity": "app",
    "agent_events": "app",
    "agents": "adapters",
    "antigravity": "adapters",
    "board_actions": "board",
    "board_actions.design": "board",
    "board_actions.idea": "board",
    "board_actions.improve": "board",
    "board_actions.registry": "board",
    "board_actions.run": "board",
    "board_actions.spec": "board",
    "board_actions.task": "board",
    "board_audit": "board",
    "board_merges": "board",
    "board_page": "board",
    "board_starts": "board",
    "clock": "core",
    "config": "store",
    "critiques": "store",
    "design": "app",
    "design_model": "domain",
    "facts": "app",
    "file_policy": "core",
    "freshness": "app",
    "git": "adapters",
    "hosts": "adapters",
    "improve": "app",
    "improve_run": "app",
    "init": "app",
    "init_apply": "app",
    "init_config": "app",
    "init_detect": "app",
    "init_docs": "app",
    "init_files": "app",
    "init_plan": "app",
    "init_skills": "app",
    "init_warnings": "app",
    "landing": "app",
    "language": "domain",
    "launcher": "supervisor",
    "limit_text": "domain",
    "limits": "app",
    "locks": "store",
    "memory": "app",
    "models": "app",
    "names": "core",
    "orca": "adapters",
    "output": "core",
    "paths": "store",
    "planning": "app",
    "pr_body": "app",
    "proof": "domain",
    "quick": "app",
    "quick_records": "app",
    "records": "domain",
    "replies": "app",
    "report": "app",
    "review_policy": "domain",
    "review_status": "app",
    "reviewers": "app",
    "reviews": "app",
    "runner": "adapters",
    "runs": "store",
    "sensitive": "domain",
    "sessions": "app",
    "spawn": "app",
    "state": "store",
    "sync": "app",
    "system": "core",
    "task_approvals": "app",
    "task_blocks": "app",
    "task_branch": "app",
    "task_cards": "app",
    "task_catalog": "app",
    "task_claim": "app",
    "task_cleanup": "app",
    "task_context": "app",
    "task_evidence": "app",
    "task_execution": "app",
    "task_finish": "app",
    "task_launch": "app",
    "task_merges": "app",
    "task_publish": "app",
    "task_recover": "app",
    "task_remote_checks": "app",
    "task_resume": "app",
    "task_states": "domain",
    "task_verify": "app",
    "task_views": "app",
    "tasks": "app",
    "telemetry": "adapters",
    "terminals": "adapters",
    "tokens": "app",
    "transcripts": "adapters",
    "trial": "app",
    "trust": "app",
    "verification": "domain",
    "workspaces": "app",
}

# Directed import edges (importer, imported) where importer's layer is strictly below imported's layer.
# Shrink-only: never add new upward edges; remove entries as dependencies are inverted or moved.
ALLOWED_UPWARD_EDGES: set[tuple[str, str]] = {
    ('activity', 'launcher'),
    ('adapters.agents.antigravity', 'runs'),
    ('adapters.agents.base', 'runs'),
    ('adapters.agents.claude', 'runs'),
    ('git', 'config'),
    ('git', 'state'),
    ('names', 'adapters.agents'),
    ('planning', 'launcher'),
    ('replies', 'launcher'),
    ('review_policy', 'state'),
    ('reviews', 'launcher'),
    ('task_blocks', 'launcher'),
    ('task_recover', 'launcher'),
    ('task_resume', 'launcher'),
    ('task_states', 'state'),
    ('verification', 'config'),
}

DEFAULT_SRC_MAX_LINES = 800
DEFAULT_TEST_MAX_LINES = 1000

# Current largest files (POSIX relative path -> limit rounded up to the next 50 lines).
SIZE_LIMITS: dict[str, int] = {
    'src/swfactory/board.py': 1700,
    'src/swfactory/design.py': 850,
    'src/swfactory/improve.py': 1050,
    'src/swfactory/launcher.py': 900,
    'tests/test_board.py': 3050,
}


# Provider names ("claude", "codex", "antigravity", "agy") as string constants outside `adapters/agents`
# (POSIX path under src/swfactory -> count). Shrink-only: the provider port moves them into the adapters.
PROVIDER_LITERALS = frozenset({"claude", "codex", "antigravity", "agy"})
ALLOWED_PROVIDER_LITERALS: dict[str, int] = {
    'improve.py': 17,
    'orca.py': 3,
}


def _discover_modules(pkg_root: Path) -> dict[str, Path]:
    """Return {module_id: path} for every .py under pkg_root, excluding templates/."""
    modules: dict[str, Path] = {}
    for path in sorted(pkg_root.rglob("*.py")):
        rel = path.relative_to(pkg_root)
        if "templates" in rel.parts:
            continue
        if rel.name == "__init__.py":
            mod_id = ".".join(rel.parent.parts)
        else:
            mod_id = ".".join(rel.with_suffix("").parts)
        modules[mod_id] = path
    return modules


@cache
def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), str(path))


@cache
def _walk(path: Path) -> list[ast.AST]:
    return list(ast.walk(_parse(path)))


def _line_count(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines())


def _round_up_50(lines: int) -> int:
    return ((lines + 49) // 50) * 50


def _is_private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _is_forbidden_os_call(name: str) -> bool:
    return name in {"system", "popen", "startfile"} or name.startswith(("exec", "spawn", "posix_spawn"))


def _longest_module(parts: tuple[str, ...], mod_ids: set[str]) -> str | None:
    for end in range(len(parts), 0, -1):
        candidate = ".".join(parts[:end])
        if candidate in mod_ids:
            return candidate
    return None


def _attr_chain(node: ast.expr) -> list[str] | None:
    parts: list[str] = []
    cur: ast.expr = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        parts.reverse()
        return parts
    return None


def _resolve_imports(
    nodes: list[ast.AST],
    src_mod: str,
    pkg_parts: tuple[str, ...],
    mod_ids: set[str],
    pkg_name: str = "swfactory",
) -> tuple[set[str], dict[str, str], set[str]]:
    """Return (imported_module_ids, alias_to_module_id, private_from_imports)."""
    targets: set[str] = set()
    mod_aliases: dict[str, str] = {}
    private_imports: set[str] = set()
    prefix = f"{pkg_name}."

    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(prefix):
                    parts = tuple(alias.name[len(prefix) :].split("."))
                    target = _longest_module(parts, mod_ids)
                    if target and target != src_mod:
                        targets.add(target)
                        if alias.asname:
                            mod_aliases[alias.asname] = target
        elif isinstance(node, ast.ImportFrom):
            base_parts: tuple[str, ...] | None = None
            if node.level >= 1:
                up = node.level - 1
                if up <= len(pkg_parts):
                    base_parts = pkg_parts[: len(pkg_parts) - up]
                    if node.module:
                        base_parts = base_parts + tuple(node.module.split("."))
            elif node.module == pkg_name:
                base_parts = ()
            elif node.module and node.module.startswith(prefix):
                base_parts = tuple(node.module[len(prefix) :].split("."))
            if base_parts is None:
                continue

            for alias in node.names:
                sub = _longest_module(base_parts + (alias.name,), mod_ids)
                if sub == ".".join(base_parts + (alias.name,)):
                    if sub != src_mod:
                        targets.add(sub)
                        mod_aliases[alias.asname or alias.name] = sub
                else:
                    target = _longest_module(base_parts, mod_ids)
                    if target and target != src_mod:
                        targets.add(target)
                        if _is_private(alias.name):
                            private_imports.add(f"{target}.{alias.name}")
    return targets, mod_aliases, private_imports


def _import_graph(pkg_root: Path, pkg_name: str = "swfactory") -> dict[str, set[str]]:
    modules = _discover_modules(pkg_root)
    mod_ids = set(modules)
    edges: dict[str, set[str]] = {m: set() for m in mod_ids}
    for mod_id, path in modules.items():
        pkg_parts = path.relative_to(pkg_root).parent.parts
        targets, _, _ = _resolve_imports(_walk(path), mod_id, pkg_parts, mod_ids, pkg_name)
        edges[mod_id] = targets
    return edges


def _find_sccs(graph: dict[str, set[str]]) -> set[frozenset[str]]:
    index = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    sccs: set[frozenset[str]] = set()

    def strongconnect(node: str) -> None:
        nonlocal index
        indices[node] = lowlink[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)
        for nxt in sorted(graph[node]):
            if nxt not in indices:
                strongconnect(nxt)
                lowlink[node] = min(lowlink[node], lowlink[nxt])
            elif nxt in on_stack:
                lowlink[node] = min(lowlink[node], indices[nxt])
        if lowlink[node] == indices[node]:
            comp: set[str] = set()
            while True:
                member = stack.pop()
                on_stack.remove(member)
                comp.add(member)
                if member == node:
                    break
            if len(comp) > 1:
                sccs.add(frozenset(comp))

    for node in sorted(graph):
        if node not in indices:
            strongconnect(node)
    return sccs


def _cycle_edges(pkg_root: Path, pkg_name: str = "swfactory") -> set[tuple[str, str]]:
    edges = _import_graph(pkg_root, pkg_name)
    return {(u, v) for scc in _find_sccs(edges) for u in scc for v in edges[u] if v in scc}


def _module_layer(mod_id: str) -> str | None:
    head = mod_id.split(".", 1)[0]
    if head in LAYERS:
        return head
    return FLAT_LAYER.get(mod_id)


def _upward_edges(pkg_root: Path, pkg_name: str = "swfactory") -> set[tuple[str, str]]:
    edges = _import_graph(pkg_root, pkg_name)
    upward: set[tuple[str, str]] = set()
    for importer, targets in edges.items():
        src_layer = _module_layer(importer)
        if src_layer is None:
            continue
        for imported in targets:
            dst_layer = _module_layer(imported)
            if dst_layer is not None and LAYERS[src_layer] < LAYERS[dst_layer]:
                upward.add((importer, imported))
    return upward


def _private_uses(pkg_root: Path, pkg_name: str = "swfactory") -> set[tuple[str, str]]:
    modules = _discover_modules(pkg_root)
    mod_ids = set(modules)
    uses: set[tuple[str, str]] = set()
    for mod_id, path in modules.items():
        pkg_parts = path.relative_to(pkg_root).parent.parts
        nodes = _walk(path)
        _, mod_aliases, private_imports = _resolve_imports(nodes, mod_id, pkg_parts, mod_ids, pkg_name)
        for item in private_imports:
            uses.add((mod_id, item))
        for node in nodes:
            if not isinstance(node, ast.Attribute) or not _is_private(node.attr):
                continue
            chain = _attr_chain(node.value)
            if not chain:
                continue
            if chain[0] in mod_aliases:
                full = ".".join((*mod_aliases[chain[0]].split("."), *chain[1:]))
                if full in mod_ids and full != mod_id:
                    uses.add((mod_id, f"{full}.{node.attr}"))
            elif chain[0] == pkg_name and len(chain) >= 2:
                full = ".".join(chain[1:])
                if full in mod_ids and full != mod_id:
                    uses.add((mod_id, f"{full}.{node.attr}"))
    return uses


def test_scanned_module_count() -> None:
    modules = _discover_modules(SRC)
    assert len(modules) >= 40, (
        f"Expected at least 40 modules under src/swfactory, found {len(modules)}; "
        f"check _discover_modules in tests/test_structure.py"
    )


def test_import_resolver_handles_subpackages(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    (pkg / "a").mkdir(parents=True)
    (pkg / "d").mkdir(parents=True)
    (pkg / "templates").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "c.py").write_text("from swfactory.d import helper\n_secret = 1\n", encoding="utf-8")
    (pkg / "a" / "__init__.py").write_text("from . import b\n", encoding="utf-8")
    (pkg / "a" / "b.py").write_text(
        "from ..c import _secret\nimport swfactory.d.e\nfrom swfactory.d import f\n",
        encoding="utf-8",
    )
    (pkg / "d" / "__init__.py").write_text("helper = 1\n", encoding="utf-8")
    (pkg / "d" / "e.py").write_text("", encoding="utf-8")
    (pkg / "d" / "f.py").write_text("", encoding="utf-8")
    (pkg / "templates" / "ignored.py").write_text("import swfactory.c\n", encoding="utf-8")

    modules = _discover_modules(pkg)
    assert set(modules) == {"", "c", "a", "a.b", "d", "d.e", "d.f"}
    edges = _import_graph(pkg)
    assert edges["a"] == {"a.b"}
    assert edges["a.b"] == {"c", "d.e", "d.f"}
    assert edges["c"] == {"d"}
    assert _private_uses(pkg) == {("a.b", "c._secret")}


def test_process_boundaries() -> None:
    violations: list[str] = []
    for mod_id, path in _discover_modules(SRC).items():
        rel = path.relative_to(ROOT).as_posix()
        in_process = mod_id in PROCESS_ALLOWLIST
        in_format_only = mod_id in FORMAT_ONLY
        sub_aliases: set[str] = set()
        os_aliases: set[str] = set()
        asyncio_aliases: set[str] = set()
        direct_calls: dict[str, str] = {}
        calls: list[ast.Call] = []
        seq_literals: list[ast.List | ast.Tuple] = []
        ignored_seq_ids: set[int] = set()

        for node in _walk(path):
            if isinstance(node, ast.Assign):
                if any(
                    isinstance(t, ast.Name) and (mod_id, t.id) in NON_ARGV_CONSTANTS
                    for t in node.targets
                ):
                    ignored_seq_ids.update(id(n) for n in ast.walk(node.value))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    local = alias.asname or alias.name
                    root_name = alias.name.split(".")[0]
                    if alias.name == "subprocess":
                        sub_aliases.add(local)
                    # `import os.path` binds `os` too, so `os.system` must still be seen
                    elif alias.name == "os" or (alias.asname is None and root_name == "os"):
                        os_aliases.add(local if alias.name == "os" else "os")
                    elif alias.name == "asyncio" or (alias.asname is None and root_name == "asyncio"):
                        asyncio_aliases.add(local if alias.name == "asyncio" else "asyncio")
                    if not in_process and (
                        root_name in FORBIDDEN_PROCESS_IMPORTS
                        or alias.name == "asyncio.subprocess"
                        or alias.name.startswith("asyncio.subprocess.")
                    ):
                        if not (in_format_only and alias.name == "subprocess"):
                            violations.append(
                                f"{rel}:{node.lineno}: imports {alias.name}; only modules in "
                                f"PROCESS_ALLOWLIST (or FORMAT_ONLY for subprocess.list2cmdline) may import it"
                            )
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                root_name = node.module.split(".")[0]
                is_async_sub = (
                    node.module == "asyncio.subprocess"
                    or node.module.startswith("asyncio.subprocess.")
                    or (node.module == "asyncio" and any(a.name in {"subprocess", "*"} for a in node.names))
                )
                if not in_process and (root_name in FORBIDDEN_PROCESS_IMPORTS or is_async_sub):
                    only_l2c = (
                        in_format_only
                        and node.module == "subprocess"
                        and all(a.name == "list2cmdline" for a in node.names)
                    )
                    if not only_l2c:
                        violations.append(
                            f"{rel}:{node.lineno}: imports from {node.module}; only modules in "
                            f"PROCESS_ALLOWLIST (or FORMAT_ONLY for subprocess.list2cmdline) may import it"
                        )
                if node.module == "subprocess":
                    for alias in node.names:
                        if alias.name != "list2cmdline":
                            direct_calls[alias.asname or alias.name] = f"subprocess.{alias.name}"
                elif node.module == "os":
                    for alias in node.names:
                        if _is_forbidden_os_call(alias.name):
                            direct_calls[alias.asname or alias.name] = f"os.{alias.name}"
                elif node.module == "asyncio":
                    for alias in node.names:
                        if alias.name.startswith("create_subprocess"):
                            direct_calls[alias.asname or alias.name] = f"asyncio.{alias.name}"
            elif isinstance(node, ast.Call):
                if not in_process:
                    calls.append(node)
            elif isinstance(node, (ast.List, ast.Tuple)):
                if mod_id not in CLI_LITERAL_ALLOWLIST and node.elts:
                    seq_literals.append(node)

        for call in calls:
            fn = call.func
            hit: str | None = None
            if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
                if fn.value.id in sub_aliases and fn.attr != "list2cmdline":
                    hit = f"subprocess.{fn.attr}"
                elif fn.value.id in os_aliases and _is_forbidden_os_call(fn.attr):
                    hit = f"os.{fn.attr}"
                elif fn.value.id in asyncio_aliases and fn.attr.startswith("create_subprocess"):
                    hit = f"asyncio.{fn.attr}"
            elif isinstance(fn, ast.Name) and fn.id in direct_calls:
                hit = direct_calls[fn.id]
            if hit:
                violations.append(
                    f"{rel}:{call.lineno}: calls {hit}; route process execution through a module in "
                    f"PROCESS_ALLOWLIST (see AGENTS.md Critical rules)"
                )

        for seq in seq_literals:
            if id(seq) in ignored_seq_ids:
                continue
            first = seq.elts[0]
            if isinstance(first, ast.Constant) and first.value in CLI_BINARIES:
                violations.append(
                    f"{rel}:{seq.lineno}: argv[0] literal {first.value!r} is only allowed in "
                    f"CLI_LITERAL_ALLOWLIST modules ({', '.join(sorted(CLI_LITERAL_ALLOWLIST))})"
                )
    assert not violations, "\n".join(violations)


def test_no_new_import_cycles() -> None:
    modules = _discover_modules(SRC)
    actual = _cycle_edges(SRC)
    unexpected = sorted(actual - ALLOWED_CYCLE_EDGES)
    disappeared = sorted(ALLOWED_CYCLE_EDGES - actual)
    messages: list[str] = []
    for u, v in unexpected:
        rel = modules[u].relative_to(ROOT).as_posix()
        messages.append(
            f"{rel}: new cycle edge ({u!r}, {v!r}) — break the cycle (not in ALLOWED_CYCLE_EDGES)"
        )
    for u, v in disappeared:
        messages.append(f"remove ({u!r}, {v!r}) from ALLOWED_CYCLE_EDGES")
    assert not messages, "\n".join(messages)


def test_no_new_cross_module_private_uses() -> None:
    modules = _discover_modules(SRC)
    actual = _private_uses(SRC)
    unexpected = sorted(actual - ALLOWED_PRIVATE_USES)
    disappeared = sorted(ALLOWED_PRIVATE_USES - actual)
    messages: list[str] = []
    for mod, name in unexpected:
        rel = modules[mod].relative_to(ROOT).as_posix()
        messages.append(
            f"{rel}: uses private {name}; expose a public helper instead (not in ALLOWED_PRIVATE_USES)"
        )
    for mod, name in disappeared:
        messages.append(f"remove ({mod!r}, {name!r}) from ALLOWED_PRIVATE_USES")
    assert not messages, "\n".join(messages)


def test_every_module_has_a_layer() -> None:
    modules = _discover_modules(SRC)
    missing = sorted(mod_id for mod_id in modules if _module_layer(mod_id) is None)
    assert not missing, (
        f"Modules not in a LAYERS folder or FLAT_LAYER: {missing}; "
        f"place each in a layer folder or add it to FLAT_LAYER in tests/test_structure.py"
    )
    stale = sorted(
        mod_id
        for mod_id in FLAT_LAYER
        if mod_id not in modules or mod_id.split(".", 1)[0] in LAYERS
    )
    assert not stale, (
        f"Stale entries in FLAT_LAYER (removed or already in a LAYERS folder): {stale}; "
        f"remove them from FLAT_LAYER in tests/test_structure.py"
    )
    unknown = sorted(
        (mod_id, layer) for mod_id, layer in FLAT_LAYER.items() if layer not in LAYERS
    )
    assert not unknown, f"Unknown layer names in FLAT_LAYER: {unknown}"


def test_no_new_upward_imports() -> None:
    modules = _discover_modules(SRC)
    actual = _upward_edges(SRC)
    unexpected = sorted(actual - ALLOWED_UPWARD_EDGES)
    disappeared = sorted(ALLOWED_UPWARD_EDGES - actual)
    messages: list[str] = []
    for importer, imported in unexpected:
        rel = modules[importer].relative_to(ROOT).as_posix()
        src_layer = _module_layer(importer)
        dst_layer = _module_layer(imported)
        messages.append(
            f"{rel}: upward import ({importer!r} [{src_layer}] -> {imported!r} [{dst_layer}]) "
            f"— move or invert the dependency (not in ALLOWED_UPWARD_EDGES)"
        )
    for importer, imported in disappeared:
        messages.append(f"remove ({importer!r}, {imported!r}) from ALLOWED_UPWARD_EDGES")
    assert not messages, "\n".join(messages)


def test_file_size_ratchet() -> None:
    violations: list[str] = []
    checked: set[str] = set()
    for rel, limit in sorted(SIZE_LIMITS.items()):
        path = ROOT / rel
        checked.add(rel)
        if not path.exists():
            violations.append(f"{rel} no longer exists: remove it from SIZE_LIMITS")
            continue
        lines = _line_count(path)
        if lines > limit:
            violations.append(
                f"{rel} has {lines} lines (limit {limit}): split it instead of growing it "
                f"(see docs/maintaining.md); limit is in SIZE_LIMITS"
            )
        elif limit - lines > 100:
            violations.append(
                f"{rel} has {lines} lines (limit {limit}): lower its SIZE_LIMITS entry to "
                f"{_round_up_50(lines)}"
            )
    for path in _discover_modules(SRC).values():
        rel = path.relative_to(ROOT).as_posix()
        if rel in checked:
            continue
        lines = _line_count(path)
        if lines > DEFAULT_SRC_MAX_LINES:
            violations.append(
                f"{rel} has {lines} lines (limit {DEFAULT_SRC_MAX_LINES}): split it instead of "
                f"growing it (see docs/maintaining.md) or add to SIZE_LIMITS"
            )
    for path in sorted((ROOT / "tests").glob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel in checked:
            continue
        lines = _line_count(path)
        if lines > DEFAULT_TEST_MAX_LINES:
            violations.append(
                f"{rel} has {lines} lines (limit {DEFAULT_TEST_MAX_LINES}): split it instead of "
                f"growing it (see docs/maintaining.md) or add to SIZE_LIMITS"
            )
    assert not violations, "\n".join(violations)


def _provider_literals(pkg_root: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    adapters = pkg_root / "adapters" / "agents"
    for path in _discover_modules(pkg_root).values():
        if path.is_relative_to(adapters):
            continue
        found = sum(1 for node in _walk(path)
                    if isinstance(node, ast.Constant) and node.value in PROVIDER_LITERALS)
        if found:
            counts[path.relative_to(pkg_root).as_posix()] = found
    return counts


def test_no_new_provider_literals() -> None:
    """A provider's name belongs to its adapter: no new ones elsewhere, and the list only shrinks."""
    actual = _provider_literals(SRC)
    grew = {f: n for f, n in actual.items() if n > ALLOWED_PROVIDER_LITERALS.get(f, 0)}
    shrank = {f: n for f, n in ALLOWED_PROVIDER_LITERALS.items() if actual.get(f, 0) < n}
    assert not grew, f"provider names added outside adapters/agents: {grew} (allowed {ALLOWED_PROVIDER_LITERALS})"
    assert not shrank, f"fewer provider names than allowed, lower ALLOWED_PROVIDER_LITERALS: {shrank} -> {actual}"


def _print_allowlists() -> None:
    print("ALLOWED_CYCLE_EDGES: set[tuple[str, str]] = {")
    for u, v in sorted(_cycle_edges(SRC)):
        print(f"    ({u!r}, {v!r}),")
    print("}\n")

    print("ALLOWED_PRIVATE_USES: set[tuple[str, str]] = {")
    for mod, name in sorted(_private_uses(SRC)):
        print(f"    ({mod!r}, {name!r}),")
    print("}\n")

    print("ALLOWED_UPWARD_EDGES: set[tuple[str, str]] = {")
    for importer, imported in sorted(_upward_edges(SRC)):
        print(f"    ({importer!r}, {imported!r}),")
    print("}\n")

    limits: dict[str, int] = {}
    for path in _discover_modules(SRC).values():
        lines = _line_count(path)
        if lines > DEFAULT_SRC_MAX_LINES:
            limits[path.relative_to(ROOT).as_posix()] = _round_up_50(lines)
    board_html = SRC / "templates" / "board" / "board.html"
    if board_html.exists():
        limits[board_html.relative_to(ROOT).as_posix()] = _round_up_50(_line_count(board_html))
    for path in sorted((ROOT / "tests").glob("*.py")):
        lines = _line_count(path)
        if lines > DEFAULT_TEST_MAX_LINES:
            limits[path.relative_to(ROOT).as_posix()] = _round_up_50(lines)
    print("SIZE_LIMITS: dict[str, int] = {")
    for rel, limit in sorted(limits.items()):
        print(f"    {rel!r}: {limit},")
    print("}\n")

    print("ALLOWED_PROVIDER_LITERALS: dict[str, int] = {")
    for rel, count in sorted(_provider_literals(SRC).items()):
        print(f"    {rel!r}: {count},")
    print("}")


if __name__ == "__main__":
    _print_allowlists()
