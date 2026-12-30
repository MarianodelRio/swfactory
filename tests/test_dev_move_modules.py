"""Tests for scripts/dev/move_modules.py (the codemod that moves modules into layer folders)."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("move_modules", REPO_ROOT / "scripts" / "dev" / "move_modules.py")
assert _spec and _spec.loader
move_modules = importlib.util.module_from_spec(_spec)
sys.modules["move_modules"] = move_modules
_spec.loader.exec_module(move_modules)

MOVES = {"output": "core.output", "task_states": "domain.lifecycle", "board.attention": "board.lines"}


def test_imports_keep_the_bound_names_so_the_code_using_them_is_untouched() -> None:
    source = (
        "from swfactory import config, output, task_states as ts\n"
        "from swfactory.output import FactoryError, redact_secrets  # kept comment\n"
        "import swfactory.output\n"
        "from swfactory.board import attention, cache\n"
        "\n"
        "def f():\n"
        "    from swfactory import task_states\n"
        "    return task_states.REASON\n"
    )
    assert move_modules.rewrite_imports(source, MOVES) == (
        "from swfactory import config\n"
        "from swfactory.core import output\n"
        "from swfactory.domain import lifecycle as ts\n"
        "from swfactory.core.output import FactoryError, redact_secrets\n"
        "import swfactory.core.output\n"
        "from swfactory.board import lines as attention, cache\n"
        "\n"
        "def f():\n"
        "    from swfactory.domain import lifecycle as task_states\n"
        "    return task_states.REASON\n"
    )


def test_text_rewrites_dotted_names_and_paths_and_is_idempotent() -> None:
    text = ('patch("swfactory.output.run"); see src/swfactory/task_states.py; swfactory.outputs stays\n'
            'script = "import sys\\nfrom swfactory import task_states\\n"\n')
    once = move_modules.rewrite_text(text, MOVES)
    assert once == ('patch("swfactory.core.output.run"); see src/swfactory/domain/lifecycle.py; '
                    "swfactory.outputs stays\n"
                    'script = "import sys\\nfrom swfactory.domain import lifecycle as task_states\\n"\n')
    assert move_modules.rewrite_text(once, MOVES) == once
    assert move_modules.rewrite_imports(once, MOVES) == once


def test_structure_allow_lists_follow_the_moves_and_flat_layer_shrinks() -> None:
    text = (
        'PROCESS_ALLOWLIST: dict[str, str] = {\n    "output": "x",\n    "git": "runs git",\n}\n'
        'CLI_BINARIES = {"output"}\n'
        "ALLOWED_PRIVATE_USES: set[tuple[str, str]] = {\n    ('board.details', 'task_states._x'),\n}\n"
        "ALLOWED_PROVIDER_LITERALS: dict[str, int] = {\n    'output.py': 3,\n}\n"
        'FLAT_LAYER: dict[str, str] = {\n    "output": "core",\n    "git": "adapters",\n}\n'
    )
    assert move_modules.rewrite_structure(text, MOVES) == (
        'PROCESS_ALLOWLIST: dict[str, str] = {\n    "core.output": "x",\n    "git": "runs git",\n}\n'
        'CLI_BINARIES = {"output"}\n'
        "ALLOWED_PRIVATE_USES: set[tuple[str, str]] = {\n    ('board.details', 'domain.lifecycle._x'),\n}\n"
        "ALLOWED_PROVIDER_LITERALS: dict[str, int] = {\n    'core/output.py': 3,\n}\n"
        'FLAT_LAYER: dict[str, str] = {\n    "git": "adapters",\n}\n'
    )


@pytest.mark.integration
def test_a_move_in_a_scratch_repo_moves_the_file_and_makes_an_empty_package(tmp_path: Path) -> None:
    root = tmp_path
    pkg = root / "src" / "swfactory"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "output.py").write_text("X = 1\n", encoding="utf-8")
    (pkg / "user.py").write_text("from swfactory import output\n\nY = output.X\n", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "a.md").write_text("`src/swfactory/output.py`\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)

    assert move_modules.main(["output=core.output", "--root", str(root)]) == 0

    assert not (pkg / "output.py").exists()
    assert (pkg / "core" / "output.py").read_text(encoding="utf-8") == "X = 1\n"
    assert (pkg / "core" / "__init__.py").read_text(encoding="utf-8") == ""
    assert (pkg / "user.py").read_text(encoding="utf-8") == "from swfactory.core import output\n\nY = output.X\n"
    assert (root / "docs" / "a.md").read_text(encoding="utf-8") == "`src/swfactory/core/output.py`\n"
    # Running it again changes nothing.
    assert move_modules.main(["output=core.output", "--root", str(root)]) == 0
    assert (pkg / "user.py").read_text(encoding="utf-8") == "from swfactory.core import output\n\nY = output.X\n"


@pytest.mark.integration
def test_a_package_moves_as_a_folder(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "swfactory"
    (pkg / "actions").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "actions" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "actions" / "run.py").write_text("X = 1\n", encoding="utf-8")
    (pkg / "user.py").write_text("from swfactory.actions import run\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)

    for _ in range(2):  # idempotent
        assert move_modules.main(["actions=board.actions", "--root", str(tmp_path)]) == 0

    assert (pkg / "board" / "actions" / "run.py").exists() and not (pkg / "actions").exists()
    assert (pkg / "board" / "__init__.py").read_text(encoding="utf-8") == ""
    assert (pkg / "user.py").read_text(encoding="utf-8") == "from swfactory.board.actions import run\n"
