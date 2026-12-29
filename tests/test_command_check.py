"""AC commands that cannot run are told before the design is approved (static reads only)."""

import sys
from pathlib import Path

import pytest

from swfactory.app.init import command_check
from swfactory.core import system

POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="there is no exec bit on Windows")


@pytest.fixture(autouse=True)
def posix_rules(monkeypatch):
    """The rules as on POSIX, so the Windows ones are only those a test asks for."""
    monkeypatch.setattr(system, "WINDOWS", False)


@pytest.fixture
def tools(monkeypatch):
    """Which programs are on PATH: every one, unless a test removes it."""
    missing: set[str] = set()
    monkeypatch.setattr(command_check.shutil, "which",
                        lambda name, *a, **k: None if name in missing else f"/usr/bin/{name}")
    return missing


def write(root: Path, name: str, text: str = "", mode: int = 0o755) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return path


def check(root, command, cwd="", scopes=()):
    return command_check.check(command, root, cwd, list(scopes))


def code(root, command, cwd="", scopes=()):
    found = check(root, command, cwd, scopes)
    return found.code if found else None


@pytest.mark.parametrize("command", ["cd web", "pytest && ruff"])
def test_a_command_that_needs_a_shell(tmp_path, tools, command):
    assert code(tmp_path, command) == "shell_only"


def test_a_program_that_is_not_found(tmp_path, tools):
    tools.add("nothing-here")
    found = check(tmp_path, "nothing-here run")
    assert (found.code, found.file, found.expected) == ("program_missing", None, False)
    assert "runs 'nothing-here', which is not found here" in found.message
    assert code(tmp_path, "pytest -q") is None


def test_a_bare_name_is_not_found_by_a_file_in_cwd(tmp_path, tools):
    write(tmp_path, "check.sh")
    tools.add("check.sh")
    assert code(tmp_path, "check.sh") == "program_missing"


def test_a_relative_path_is_read_in_the_repo_not_where_the_cli_runs(tmp_path, tools, monkeypatch):
    write(tmp_path / "elsewhere", "scripts/x.sh")
    monkeypatch.chdir(tmp_path / "elsewhere")
    repo = tmp_path / "repo"
    repo.mkdir()
    found = check(repo, "scripts/x.sh")
    assert (found.code, found.file) == ("program_missing", "scripts/x.sh")
    write(repo, "web/scripts/x.sh")
    assert code(repo, "scripts/x.sh", cwd="web") is None


def test_a_variable_before_the_program(tmp_path, tools):
    found = check(tmp_path, "CI=1 pytest")
    assert found.code == "program_missing"
    assert "no shell" in found.message


@POSIX_ONLY
def test_a_repo_script_without_the_exec_bit(tmp_path, tools):
    write(tmp_path, "scripts/x.sh", mode=0o644)
    assert code(tmp_path, "scripts/x.sh") == "not_executable"
    assert code(tmp_path, "bash scripts/x.sh") is None  # the interpreter does not need it
    (tmp_path / "scripts/x.sh").chmod(0o755)
    assert code(tmp_path, "./scripts/x.sh") is None


@pytest.mark.parametrize("command", [
    "bash scripts/no.sh", "sh -e scripts/no.sh", "python scripts/no.py --fast", "python3 -u scripts/no.py",
    "node scripts/no.js", "node scripts/no.mjs", "node scripts/no.ts",
])
def test_a_missing_script(tmp_path, tools, command):
    found = check(tmp_path, command)
    assert found.code == "script_missing"
    assert found.file and found.file.startswith("scripts/no.")
    assert f"list `{found.file}` in its scope" in found.message
    write(tmp_path, found.file)
    assert code(tmp_path, command) is None


@pytest.mark.parametrize("command", [
    "bash -c 'bash scripts/no.sh'", "bash -lc scripts/no.sh", "python -m pytest tests/new.py", "python -c 'x.py'",
    "node -e 'no.js'", "node --test tests/new.test.js", "node -r dotenv/config.js app", "python -W error",
    "pytest tests/new.py", "uv run scripts/no.py", "npx tsx scripts/no.ts", "python no-extension",
])
def test_arguments_that_are_not_a_script_to_look_for(tmp_path, tools, command):
    assert code(tmp_path, command) is None


MAKEFILE = 'PY := python\n.PHONY: test lint\ntest lint:\n\t$(PY) -m pytest\nbuild/out: test\n\ttouch $@\n'


def test_a_make_target(tmp_path, tools):
    write(tmp_path, "Makefile", MAKEFILE)
    for command in ("make", "make test", "make -j 4 test lint", "make test CI=1", "make build/out"):
        assert code(tmp_path, command) is None, command
    found = check(tmp_path, "make test e2e")
    assert (found.code, found.file) == ("target_missing", "Makefile")
    assert "no target `e2e`" in found.message and "list `Makefile` in its scope" in found.message


def test_make_without_a_makefile_and_in_a_subproject(tmp_path, tools):
    write(tmp_path, "Makefile", MAKEFILE)
    found = check(tmp_path, "make test", cwd="web")
    assert (found.code, found.file) == ("target_missing", "web/Makefile")


@pytest.mark.parametrize("makefile", [
    "include common.mk\n", "-include .env\n", "%.o: %.c\n\tcc $<\n", "$(TARGETS): dep\n\ttrue\n",
    "define RULE\nx:\nendef\n$(eval $(RULE))\n",
])
def test_a_makefile_that_cannot_be_read_statically(tmp_path, tools, makefile):
    write(tmp_path, "Makefile", makefile)
    assert code(tmp_path, "make anything") is None


@pytest.mark.parametrize("command", ["make -C sub x", "make -f other.mk x", "make --directory=sub x", "make -o a x"])
def test_make_options_that_change_what_is_read(tmp_path, tools, command):
    write(tmp_path, "Makefile", MAKEFILE)
    assert code(tmp_path, command) is None


def test_a_file_that_is_already_there_is_a_make_target(tmp_path, tools):
    write(tmp_path, "Makefile", MAKEFILE)
    write(tmp_path, "data.txt")
    assert code(tmp_path, "make data.txt") is None


def test_the_makefile_is_never_run(tmp_path, tools):
    marker = tmp_path / "marker"
    write(tmp_path, "Makefile", f"X := $(shell touch {marker.as_posix()})\ntest:\n\ttouch {marker.as_posix()}\n")
    check(tmp_path, "make test")
    check(tmp_path, "make other")
    assert not marker.exists()


JUSTFILE = 'alias t := test\nset shell := ["bash", "-c"]\ntest *args:\n  pytest {{args}}\n'


def test_a_just_recipe(tmp_path, tools):
    write(tmp_path, "justfile", JUSTFILE)
    (tmp_path / "web").mkdir()
    for command in ("just", "just test", "just t", "just test e2e", "just V=1 test", "just --list", "just mod::x"):
        assert code(tmp_path, command) is None, command
    assert code(tmp_path, "just test", cwd="web") is None  # just looks upwards
    found = check(tmp_path, "just e2e")
    assert (found.code, found.file) == ("target_missing", "justfile")


@pytest.mark.parametrize("line", ["import 'other.just'\n", "mod sub\n"])
def test_a_justfile_with_imports_is_not_judged(tmp_path, tools, line):
    write(tmp_path, "justfile", line + JUSTFILE)
    assert code(tmp_path, "just e2e") is None


@pytest.mark.parametrize("command", [
    "npm run e2e", "pnpm run e2e", "yarn run e2e", "bun run e2e", "npm test", "npm run --silent e2e",
])
def test_a_missing_package_script(tmp_path, tools, command):
    write(tmp_path, "package.json", '{"scripts": {"build": "tsc"}}')
    found = check(tmp_path, command)
    assert (found.code, found.file) == ("npm_script_missing", "package.json")
    assert "list `package.json` in its scope" in found.message


@pytest.mark.parametrize("command", [
    "npm run build", "npm test", "yarn e2e", "bun test", "pnpm test", "npm ci", "npm -w web run e2e",
    "npm run e2e --workspace=web", "pnpm --filter web run e2e", "npm --prefix web run e2e", "yarn run tsc",
    "bun run index.ts", "npm run e2e --if-present",
])
def test_package_commands_that_are_fine_or_not_judged(tmp_path, tools, command):
    write(tmp_path, "package.json", '{"scripts": {"build": "tsc", "test": "vitest"}}')
    write(tmp_path, "node_modules/.bin/tsc")
    assert code(tmp_path, command) is None


def test_the_nearest_package_json_counts(tmp_path, tools):
    write(tmp_path, "package.json", '{"scripts": {"e2e": "x"}}')
    write(tmp_path, "web/package.json", "{}")
    (tmp_path / "other").mkdir()
    assert check(tmp_path, "npm run e2e", cwd="web").file == "web/package.json"
    assert code(tmp_path, "npm run e2e", cwd="other") is None
    write(tmp_path, "web/package.json", "not json")
    assert code(tmp_path, "npm run e2e", cwd="web") is None


def test_bash_c_on_windows(tmp_path, tools, monkeypatch):
    assert code(tmp_path, "bash -c 'true'") is None
    monkeypatch.setattr(system, "WINDOWS", True)
    assert code(tmp_path, 'bash -c "true"') == "bash_on_windows"
    assert code(tmp_path, 'sh -c "true"') == "bash_on_windows"
    assert code(tmp_path, "pytest -c x.ini") is None


@pytest.mark.parametrize(("runner", "found"), [
    ("runs-on: windows-latest", "bash_on_windows"),
    ("os: [ubuntu-latest, windows-2022]", "bash_on_windows"),
    ("target: x86_64-pc-windows-msvc", None),
    ("# windows-latest is not used", None),
])
def test_bash_c_when_ci_runs_on_windows(tmp_path, tools, runner, found):
    write(tmp_path, ".github/workflows/ci.yml", f"jobs:\n  t:\n    {runner}\n")
    assert code(tmp_path, "bash -c 'true'") == found


@pytest.mark.parametrize(("command", "glob"), [
    ("make e2e", "Makefile"), ("npm run e2e", "package.json"), ("bash scripts/no.sh", "scripts/**"),
    ("scripts/no.sh", "scripts/no.sh"), ("just e2e", "justfile"),
])
def test_a_file_the_task_creates_is_expected(tmp_path, tools, command, glob):
    found = check(tmp_path, command, scopes=["src/**", glob])
    assert found.expected
    assert "in its scope" not in found.message
    assert not check(tmp_path, command, scopes=["src/**"]).expected


def task(ident, how, **extra):
    return {"id": ident, "acceptance": {"AC-01": how}, "depends_on": [], **extra}


def test_report_marks_what_the_task_or_a_dependency_creates(tmp_path, tools):
    tasks = [task("CHG-1.1", "make a", scope=["Makefile"]),
             task("CHG-1.2", "make b", depends_on=["CHG-1.1"]),
             task("CHG-1.3", "make c", depends_on=["CHG-1.2"]),
             task("CHG-1.4", "make d")]
    warnings, found = command_check.report(tasks, tmp_path, {})
    assert [(f["task"], f["expected"]) for f in found] == [
        ("CHG-1.1", True), ("CHG-1.2", True), ("CHG-1.3", True), ("CHG-1.4", False)]
    assert [w.split(":")[0] for w in warnings] == ["CHG-1.4"]
    assert found[3] == {"task": "CHG-1.4", "ac": "AC-01", "code": "target_missing", "command": "make d",
                        "message": warnings[0], "file": "Makefile", "expected": False}


def test_report_reads_checks_in_their_cwd_and_masks_the_command(tmp_path, tools):
    write(tmp_path, "web/Makefile", "test:\n\ttrue\n")
    checks = {"web": {"command": "make test", "cwd": "web"}}
    assert command_check.report([task("CHG-1.1", {"check": "web"})], tmp_path, checks) == ([], [])
    secret = "ghp_" + "a" * 36
    _, found = command_check.report([task("CHG-1.1", f"nothing {secret}")], tmp_path, {})
    assert not found
    tools.add("nothing")
    _, found = command_check.report([task("CHG-1.1", f"nothing {secret}")], tmp_path, {})
    assert secret not in found[0]["command"]


def test_the_makefile_is_named_as_on_disk_whatever_the_filesystem(tmp_path, monkeypatch):
    """On macOS and Windows `makefile` also finds `Makefile`: the finding must name the real file."""
    from swfactory.app.init import command_check

    (tmp_path / "Makefile").write_text("build:\n\ttrue\n")
    real_is_file = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda self: real_is_file(self.with_name("Makefile"))
                        if self.name.lower() == "makefile" else real_is_file(self))
    problem = command_check.check("make test", tmp_path, "", [])
    assert problem is not None and (problem.code, problem.file) == ("target_missing", "Makefile")
