#!/usr/bin/env python3
"""Move swfactory modules into other packages and rewrite every reference to them.

Standard library only. Run from the checkout root on a clean branch:

    uv run scripts/dev/move_modules.py output=core.output task_states=domain.task_states [--dry-run]

Each `OLD=NEW` pair is a dotted module id under `src/swfactory` (`output`, `board_actions.run`).
For each pair the tool:

- moves `src/swfactory/OLD.py` to `src/swfactory/NEW.py` with `git mv`, creating empty `__init__.py`
  files for new packages (an empty `__init__` keeps imports fast);
- rewrites imports in `src/`, `tests/`, `scripts/` and `.github/scripts/`:
  `from swfactory import OLD` -> `from swfactory.PKG import LEAF` (with `as OLD` when the leaf name
  changes, so the code that uses the module is untouched), `from swfactory.OLD import x` and
  `import swfactory.OLD`;
- rewrites dotted names and paths in text (strings, docs): `swfactory.OLD` -> `swfactory.NEW` and
  `src/swfactory/OLD.py` -> `src/swfactory/NEW.py`;
- updates the module ids in the allow-lists of `tests/test_structure.py` and removes moved modules
  from its `FLAT_LAYER`.

It is idempotent: a pair that was already applied changes nothing, so after a conflicted rebase it can
simply run again. Afterwards run `uv run ruff check --fix .` (import order), mypy and the tests.
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from pathlib import Path

PACKAGE = "swfactory"
CODE_DIRS = ("src", "tests", "scripts", ".github/scripts")
TEXT_DIRS = ("src", "tests", "scripts", ".github", "docs")
TEXT_FILES = ("AGENTS.md", "CONTRIBUTING.md", "README.md", "pyproject.toml")
TEXT_SUFFIXES = {".py", ".md", ".toml", ".json", ".yml", ".yaml", ".txt", ".cfg"}
# Constants of tests/test_structure.py whose strings are module ids (or paths under src/swfactory).
STRUCTURE_ID_CONSTANTS = ("PROCESS_ALLOWLIST", "FORMAT_ONLY", "CLI_LITERAL_ALLOWLIST", "NON_ARGV_CONSTANTS",
                          "ALLOWED_PRIVATE_USES", "ALLOWED_CYCLE_EDGES")
STRUCTURE_PATH_CONSTANTS = ("ALLOWED_PROVIDER_LITERALS",)


def parse_moves(pairs: list[str]) -> dict[str, str]:
    moves: dict[str, str] = {}
    for pair in pairs:
        old, sep, new = pair.partition("=")
        if not sep or not old or not new or old == new:
            raise SystemExit(f"bad move {pair!r}: use OLD=NEW with two different dotted module ids")
        moves[old] = new
    return moves


def _module_path(root: Path, mod_id: str) -> Path:
    return root / "src" / PACKAGE / Path(*mod_id.split(".")).with_suffix(".py")


def move_files(root: Path, moves: dict[str, str], dry_run: bool) -> list[str]:
    done = []
    for old, new in moves.items():
        src, dst = _module_path(root, old), _module_path(root, new)
        if not src.exists() and (src.with_suffix("") / "__init__.py").exists():  # a package: move its folder
            src, dst = src.with_suffix(""), dst.with_suffix("")
        elif not src.exists() and (dst.with_suffix("") / "__init__.py").exists():
            continue  # a package already moved
        if not src.exists():
            if dst.exists():
                continue  # already moved
            raise SystemExit(f"{src} does not exist")
        if dst.exists():
            raise SystemExit(f"{dst} already exists")
        done.append(f"{src.relative_to(root)} -> {dst.relative_to(root)}")
        if dry_run:
            continue
        package = dst.parent
        while package != root / "src" / PACKAGE and not (package / "__init__.py").exists():
            package.mkdir(parents=True, exist_ok=True)
            (package / "__init__.py").write_text("", encoding="utf-8")
            subprocess.run(["git", "add", str(package / "__init__.py")], cwd=root, check=True)
            package = package.parent
        subprocess.run(["git", "mv", str(src), str(dst)], cwd=root, check=True)
    return done


def _new_name(name: str, moves: dict[str, str]) -> str | None:
    """The new dotted id of `name` (a module id, or something inside a moved module), or None."""
    for old, new in moves.items():
        if name == old or name.startswith(old + "."):
            return new + name[len(old):]
    return None


def _render_from(module: str, names: list[tuple[str, str | None]], indent: str) -> str:
    parts = [f"{n} as {a}" if a else n for n, a in names]  # `x as x` stays: it marks a re-export
    line = f"{indent}from {module} import {', '.join(parts)}"
    if len(line) <= 100:
        return line
    body = "".join(f"{indent}    {p},\n" for p in parts)
    return f"{indent}from {module} import (\n{body}{indent})"


def rewrite_imports(source: str, moves: dict[str, str]) -> str:
    """Rewrite the import statements of one Python file. Comments outside the statements survive."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source
    lines = source.splitlines(keepends=True)
    edits: list[tuple[int, int, str]] = []  # (first line, last line, replacement), 1-based
    for node in ast.walk(tree):
        indent = " " * getattr(node, "col_offset", 0)
        if isinstance(node, ast.ImportFrom) and node.level == 0 and (
                node.module == PACKAGE or (node.module or "").startswith(PACKAGE + ".")):
            base = (node.module or "").removeprefix(PACKAGE).removeprefix(".")
            moved_base = _new_name(base, moves) if base else None
            if moved_base is not None:  # `from swfactory.OLD import x`
                names = [(a.name, a.asname) for a in node.names]
                edits.append((node.lineno, node.end_lineno or node.lineno,
                              _render_from(f"{PACKAGE}.{moved_base}", names, indent)))
                continue
            groups: dict[str, list[tuple[str, str | None]]] = {}
            changed = False
            for alias in node.names:  # `from swfactory[.PKG] import OLD`
                new = _new_name(f"{base}.{alias.name}" if base else alias.name, moves)
                if new is None:
                    groups.setdefault(node.module or PACKAGE, []).append((alias.name, alias.asname))
                    continue
                changed = True
                parent, _, leaf = new.rpartition(".")
                bound = alias.asname or (alias.name.rpartition(".")[2] if leaf != alias.name else None)
                groups.setdefault(f"{PACKAGE}.{parent}" if parent else PACKAGE, []).append((leaf, bound))
            if changed:
                text = "\n".join(_render_from(mod, names, indent) for mod, names in groups.items())
                edits.append((node.lineno, node.end_lineno or node.lineno, text))
        elif isinstance(node, ast.Import):
            out, changed = [], False
            for alias in node.names:
                new = _new_name(alias.name.removeprefix(PACKAGE + "."), moves) \
                    if alias.name.startswith(PACKAGE + ".") else None
                if new is None:
                    out.append(alias.name + (f" as {alias.asname}" if alias.asname else ""))
                else:
                    changed = True
                    out.append(f"{PACKAGE}.{new}" + (f" as {alias.asname}" if alias.asname else ""))
            if changed:
                edits.append((node.lineno, node.end_lineno or node.lineno, f"{indent}import {', '.join(out)}"))
    for first, last, text in sorted(edits, reverse=True):
        ending = "\n" if lines[last - 1].endswith("\n") else ""
        lines[first - 1:last] = [text + ending]
    return "".join(lines)


def rewrite_text(text: str, moves: dict[str, str]) -> str:
    """Dotted names and source paths anywhere in a file (strings, comments, docs)."""
    for old, new in moves.items():
        text = re.sub(rf"(?<![\w.]){PACKAGE}\.{re.escape(old)}(?![\w])", f"{PACKAGE}.{new}", text)
        parent, _, leaf = new.rpartition(".")
        if "." not in old and parent:  # a one-name import inside a string, e.g. a `python -c` script
            alias = "" if leaf == old else f" as {old}"
            text = re.sub(rf"(?:(?<=\\n)|(?<!\w))from {PACKAGE} import {re.escape(old)}\b(?![ \t]*[,.])",
                          f"from {PACKAGE}.{parent} import {leaf}{alias}", text)
        old_path, new_path = old.replace(".", "/"), new.replace(".", "/")
        text = re.sub(rf"src/{PACKAGE}/{re.escape(old_path)}\.py\b", f"src/{PACKAGE}/{new_path}.py", text)
    return text


def rewrite_structure(text: str, moves: dict[str, str]) -> str:
    """Module ids in the allow-lists of tests/test_structure.py; moved modules leave FLAT_LAYER."""
    tree = ast.parse(text)
    lines = text.splitlines(keepends=True)
    spans: dict[str, tuple[int, int]] = {}
    for node in tree.body:
        target = node.target if isinstance(node, ast.AnnAssign) else (
            node.targets[0] if isinstance(node, ast.Assign) and len(node.targets) == 1 else None)
        if isinstance(target, ast.Name):
            spans[target.id] = (node.lineno, node.end_lineno or node.lineno)

    def ids(match: re.Match[str]) -> str:
        quote, value = match.group(1), match.group(2)
        head, dot, private = value.partition("._")
        new = _new_name(head, moves)
        return f"{quote}{new}{dot}{private}{quote}" if new else match.group(0)

    def paths(match: re.Match[str]) -> str:
        quote, value = match.group(1), match.group(2)
        new = _new_name(value.removesuffix(".py").replace("/", "."), moves)
        return f"{quote}{new.replace('.', '/')}.py{quote}" if new else match.group(0)

    for name in (*STRUCTURE_ID_CONSTANTS, *STRUCTURE_PATH_CONSTANTS, "FLAT_LAYER"):
        if name not in spans:
            continue
        first, last = spans[name]
        block = "".join(lines[first - 1:last])
        if name == "FLAT_LAYER":
            kept = [line for line in block.splitlines(keepends=True)
                    if not ((m := re.match(r"\s*([\"'])([\w.]+)\1\s*:", line))
                            and _new_name(m.group(2), moves) is not None)]
            block = "".join(kept)
        elif name in STRUCTURE_PATH_CONSTANTS:
            block = re.sub(r"([\"'])([\w/]+\.py)\1", paths, block)
        else:
            block = re.sub(r"([\"'])([\w.]+)\1", ids, block)
        new_lines = block.splitlines(keepends=True)
        lines[first - 1:last] = new_lines
        shift = len(new_lines) - (last - first + 1)
        spans = {k: (a + shift, b + shift) if a > last else (a, b) for k, (a, b) in spans.items()}
    return "".join(lines)


def _files(root: Path, dirs: tuple[str, ...], suffixes: set[str]) -> list[Path]:
    found = []
    for name in dirs:
        base = root / name
        if base.is_dir():
            found += [p for p in base.rglob("*") if p.is_file() and p.suffix in suffixes
                      and "__pycache__" not in p.parts and "templates" not in p.relative_to(base).parts[:2]]
    return found


# This tool and its test quote old module names on purpose.
SKIP = {"scripts/dev/move_modules.py", "tests/test_dev_move_modules.py"}


def rewrite_all(root: Path, moves: dict[str, str], dry_run: bool) -> list[str]:
    changed: dict[Path, str] = {}
    for path in _files(root, CODE_DIRS, {".py"}):
        if path.relative_to(root).as_posix() in SKIP:
            continue
        source = changed.get(path) or path.read_text(encoding="utf-8")
        new = rewrite_imports(source, moves)
        if new != source:
            changed[path] = new
    for path in [*_files(root, TEXT_DIRS, TEXT_SUFFIXES), *(root / f for f in TEXT_FILES if (root / f).exists())]:
        if path.is_relative_to(root) and path.relative_to(root).as_posix() in SKIP:
            continue
        source = changed.get(path) or path.read_text(encoding="utf-8")
        new = rewrite_text(source, moves)
        if new != source:
            changed[path] = new
    structure = root / "tests" / "test_structure.py"
    if structure.exists():
        source = changed.get(structure) or structure.read_text(encoding="utf-8")
        new = rewrite_structure(source, moves)
        if new != source:
            changed[structure] = new
    if not dry_run:
        for path, text in changed.items():
            path.write_text(text, encoding="utf-8")
    return sorted(str(p.relative_to(root)) for p in changed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("moves", nargs="+", metavar="OLD=NEW")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--dry-run", action="store_true", help="list what would change, write nothing")
    args = parser.parse_args(argv)
    moves = parse_moves(args.moves)
    root = args.root.resolve()
    for line in move_files(root, moves, args.dry_run):
        print(f"move {line}")
    for name in rewrite_all(root, moves, args.dry_run):
        print(f"edit {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
