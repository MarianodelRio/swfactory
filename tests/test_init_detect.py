"""Tests for `init_detect.checks`: runner prefixes, tool evidence, precedence, and shell-free commands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from swfactory.app.init import detect as init_detect
from swfactory.core import system


def _write_files(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


CASES: list[tuple[str, dict[str, str], dict[str, Any] | None, dict[str, str]]] = [
    (
        "python-bare-no-lockfile",
        {
            "pyproject.toml": '[project]\nname = "x"\n[tool.pytest.ini_options]\n[tool.ruff]\n[tool.mypy]\n',
            "src/x.py": "",
        },
        None,
        {"test": "pytest", "lint": "ruff check .", "typecheck": "mypy src", "build": "ask"},
    ),
    (
        "python-uv-lock",
        {
            "uv.lock": "",
            "pyproject.toml": '[project]\nname = "x"\n[tool.pytest.ini_options]\n[tool.ruff]\n[tool.mypy]\n',
        },
        None,
        {"test": "uv run pytest", "lint": "uv run ruff check .", "typecheck": "uv run mypy .", "build": "ask"},
    ),
    (
        "python-poetry-lock",
        {
            "poetry.lock": "",
            "pyproject.toml": '[project]\nname = "x"\n[tool.pytest.ini_options]\n[tool.ruff]\n[tool.mypy]\n',
            "src/x.py": "",
        },
        None,
        {"test": "poetry run pytest", "lint": "poetry run ruff check .",
         "typecheck": "poetry run mypy src", "build": "ask"},
    ),
    (
        "python-pdm-lock",
        {
            "pdm.lock": "",
            "pyproject.toml": '[project]\nname = "x"\n[tool.pytest.ini_options]\n[tool.ruff]\n[tool.mypy]\n',
        },
        None,
        {"test": "pdm run pytest", "lint": "pdm run ruff check .", "typecheck": "pdm run mypy .", "build": "ask"},
    ),
    (
        "python-dependency-groups-only",
        {
            "uv.lock": "",
            "pyproject.toml": (
                '[project]\nname = "x"\n'
                '[dependency-groups]\ndev = ["pytest>=8.0", "ruff", "mypy[dmypy]"]\n'
            ),
        },
        None,
        {"test": "uv run pytest", "lint": "uv run ruff check .", "typecheck": "uv run mypy .", "build": "ask"},
    ),
    (
        "python-optional-dependencies",
        {
            "pyproject.toml": (
                '[project]\nname = "x"\n'
                '[project.optional-dependencies]\ndev = ["pytest", "ruff==0.5.0"]\n'
            ),
        },
        None,
        {"test": "pytest", "lint": "ruff check .", "typecheck": "ask", "build": "ask"},
    ),
    (
        "python-poetry-group",
        {
            "poetry.lock": "",
            "pyproject.toml": (
                '[tool.poetry]\nname = "x"\n'
                '[tool.poetry.group.dev.dependencies]\npytest = "^8.0"\nruff = "^0.5"\nmypy = "^1.10"\n'
            ),
        },
        None,
        {"test": "poetry run pytest", "lint": "poetry run ruff check .",
         "typecheck": "poetry run mypy .", "build": "ask"},
    ),
    (
        "python-requirements-txt",
        {
            "requirements-dev.txt": "# dev tools\n-r requirements.txt\npytest>=8.0\nruff\n",
        },
        None,
        {"test": "pytest", "lint": "ruff check .", "typecheck": "ask", "build": "ask"},
    ),
    (
        "python-ini-files-only",
        {
            "pytest.ini": "[pytest]\n",
            "ruff.toml": "line-length = 120\n",
            "mypy.ini": "[mypy]\n",
        },
        None,
        {"test": "pytest", "lint": "ruff check .", "typecheck": "mypy .", "build": "ask"},
    ),
    (
        "python-dot-ruff-toml",
        {
            ".ruff.toml": "line-length = 120\n",
        },
        None,
        {"test": "ask", "lint": "ruff check .", "typecheck": "ask", "build": "ask"},
    ),
    (
        "make-beats-pyproject-and-package-json",
        {
            "Makefile": ".PHONY: test lint\ntest lint:\n\techo ok\n",
            "pyproject.toml": '[project]\nname = "x"\n[tool.pytest.ini_options]\n[tool.ruff]\n[tool.mypy]\n',
            "package.json": json.dumps({"scripts": {"test": "vitest", "build": "vite build"}}),
        },
        None,
        {"test": "make test", "lint": "make lint", "typecheck": "mypy .", "build": "npm run build"},
    ),
    (
        "justfile-recipes",
        {
            "justfile": "test:\n    pytest\nlint:\n    ruff check .\ntypecheck:\n    mypy .\nbuild:\n    uv build\n",
            "pyproject.toml": '[project]\nname = "x"\n[tool.pytest.ini_options]\n',
        },
        None,
        {"test": "just test", "lint": "just lint", "typecheck": "just typecheck", "build": "just build"},
    ),
    (
        "node-bun-lock",
        {
            "bun.lock": "",
            "package.json": json.dumps({"scripts": {"test": "vitest", "lint": "eslint ."}}),
        },
        None,
        {"test": "bun run test", "lint": "bun run lint", "typecheck": "ask", "build": "ask"},
    ),
    (
        "node-bun-lockb",
        {
            "bun.lockb": "",
            "package.json": json.dumps({"scripts": {"test": "vitest"}}),
        },
        None,
        {"test": "bun run test", "lint": "ask", "typecheck": "ask", "build": "ask"},
    ),
    (
        "node-pnpm-lock",
        {
            "pnpm-lock.yaml": "",
            "package.json": json.dumps({"scripts": {"test": "vitest", "type-check": "tsc --noEmit"}}),
        },
        None,
        {"test": "pnpm run test", "lint": "ask", "typecheck": "pnpm run type-check", "build": "ask"},
    ),
    (
        "node-package-manager-field",
        {
            "package.json": json.dumps({
                "packageManager": "pnpm@9.1.0",
                "scripts": {"test": "vitest", "type:check": "tsc --noEmit"},
            }),
        },
        None,
        {"test": "pnpm run test", "lint": "ask", "typecheck": "pnpm run type:check", "build": "ask"},
    ),
    (
        "node-package-manager-beats-lockfile",
        {
            "yarn.lock": "",
            "package.json": json.dumps({
                "packageManager": "bun@1.1.0+sha256.abc",
                "scripts": {"test": "vitest"},
            }),
        },
        None,
        {"test": "bun run test", "lint": "ask", "typecheck": "ask", "build": "ask"},
    ),
    (
        "node-placeholder-test-skipped",
        {
            "package.json": json.dumps({
                "scripts": {
                    "test": 'echo "Error: no test specified" && exit 1',
                    "lint": "eslint .",
                },
            }),
        },
        None,
        {"test": "ask", "lint": "npm run lint", "typecheck": "ask", "build": "ask"},
    ),
    (
        "go-mod",
        {"go.mod": "module example.com/x\n"},
        None,
        {"test": "go test ./...", "lint": "go vet ./...", "typecheck": "ask", "build": "go build ./..."},
    ),
    (
        "cargo-toml",
        {"Cargo.toml": '[package]\nname = "x"\nversion = "0.1.0"\n'},
        None,
        {"test": "cargo test", "lint": "ask", "typecheck": "ask", "build": "cargo build"},
    ),
    (
        "existing-config-wins",
        {
            "Makefile": "test:\n\techo make\n",
            "go.mod": "module example.com/x\n",
            "pyproject.toml": '[tool.ruff]\n',
        },
        {"checks": {"test": {"command": "pytest -q"}, "lint": {"command": "custom-lint"}}},
        {"test": "pytest -q", "lint": "custom-lint", "typecheck": "ask", "build": "go build ./..."},
    ),
]


@pytest.mark.parametrize(("name", "files", "configured", "expected"), CASES, ids=[c[0] for c in CASES])
def test_checks_detection(
    tmp_path: Path, name: str, files: dict[str, str], configured: dict[str, Any] | None, expected: dict[str, str]
) -> None:
    _write_files(tmp_path, files)
    result = init_detect.checks(tmp_path, configured)
    assert result == expected, f"case {name}"
    for cmd in result.values():
        if cmd != "ask":
            assert system.shell_only(cmd) is None, f"command {cmd!r} must not require a shell"


def test_quiet_command_matches_with_runner_prefix() -> None:
    assert init_detect.quiet_command("uv run pytest") == "uv run pytest -q --no-header -rN --tb=short"
    assert init_detect.quiet_command("poetry run ruff check .") == "poetry run ruff check . --output-format=concise"
    assert init_detect.quiet_command("pdm run mypy src") == "pdm run mypy src --no-pretty --hide-error-context"


def test_quiet_command_preserves_windows_backslash_paths_when_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(system, "WINDOWS", True)
    command = r'pytest "C:\repo\x\"'
    assert init_detect.quiet_command(command) == f"{command} -q --no-header -rN --tb=short"


SETUP_HINT_CASES: list[tuple[str, dict[str, str], dict[str, Any] | None, str | None]] = [
    ("none", {}, None, None),
    ("uv", {"uv.lock": ""}, None, "uv sync"),
    ("poetry", {"poetry.lock": ""}, None, "poetry install"),
    ("pdm", {"pdm.lock": ""}, None, "pdm install"),
    ("bun-lock", {"bun.lock": ""}, None, "bun install --frozen-lockfile"),
    ("bun-lockb", {"bun.lockb": ""}, None, "bun install --frozen-lockfile"),
    ("pnpm", {"pnpm-lock.yaml": ""}, None, "pnpm install --frozen-lockfile"),
    ("yarn", {"yarn.lock": ""}, None, "yarn install --frozen-lockfile"),
    ("npm", {"package-lock.json": ""}, None, "npm ci"),
    ("first-match", {"uv.lock": "", "package-lock.json": ""}, None, "uv sync"),
    ("already-configured", {"uv.lock": ""}, {"workspace": {"setup": "make setup"}}, None),
]


@pytest.mark.parametrize(("name", "files", "configured", "expected"), SETUP_HINT_CASES,
                         ids=[c[0] for c in SETUP_HINT_CASES])
def test_setup_hint(
    tmp_path: Path, name: str, files: dict[str, str], configured: dict[str, Any] | None, expected: str | None
) -> None:
    _write_files(tmp_path, files)
    assert init_detect.setup_hint(tmp_path, configured) == expected, f"case {name}"

