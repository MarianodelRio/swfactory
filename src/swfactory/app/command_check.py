"""Which acceptance-criterion commands of a design cannot run as written, told before it is approved.

Static reads only: a command is never run, not even with `make -n` or `--help` (parsing a Makefile
runs its `$(shell ...)`). Every finding is a warning, since the workspace, a task it depends on or the
task itself may provide what is missing, and a case that cannot be judged from the files is silent.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import shutil
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

from swfactory.app import facts
from swfactory.app.init_detect import NODE_RUNNERS
from swfactory.core import system
from swfactory.core.output import mask_secrets
from swfactory.domain import verification
from swfactory.store import config

ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")
SHELLS = ("bash", "sh")
PYTHON = re.compile(r"^python(\d+(\.\d+)*)?$")
SCRIPT_SUFFIXES = (".sh", ".py", ".js", ".mjs", ".ts")
# `node` options after which the first operand is not the script to run.
NODE_OPTIONS = ("-e", "-p", "-r", "--eval", "--print", "--require", "--import", "--loader", "--experimental-loader",
                "--test")
MAKEFILES = ("GNUmakefile", "makefile", "Makefile")
# A Makefile whose rules cannot all be read: included, pattern or computed ones.
MAKE_UNREADABLE = re.compile(
    r"^(?:[ \t]*[-s]?include\b|define\b|\$[({]|(?![\t#])[^=:#\n]*[%$][^=#\n]*:(?!=))", re.MULTILINE)
MAKE_PLAIN_OPTION = re.compile(r"^(?:-[sknBiqrR]+|-[jl]\d*|--(?:silent|quiet|keep-going|no-print-directory|jobs=\d+))$")
JUST_UNREADABLE = re.compile(r"^(?:!?include|import|mod)\b|^set\s+fallback", re.MULTILINE)
JUST_ALIAS = re.compile(r"^alias\s+([\w-]+)\s*:=", re.MULTILINE)
# Options of a package manager that make it read another package.json, or none.
NODE_ELSEWHERE = ("-w", "-C", "-F", "-r", "--workspace", "--workspaces", "--prefix", "--filter", "--dir", "--cwd",
                  "--recursive", "--if-present")
WINDOWS_RUNNER = re.compile(r"(?<![\w-])windows-(?:latest|\d+)")


class Problem(NamedTuple):
    code: str
    message: str
    file: str | None  # from the repository root: the file that would have to change
    expected: bool  # the task, or one it depends on, has that file in its scope

# (code, message, the file that would have to change) -> the finding, expected if a scope has that file.
Missing = Callable[[str, str, Path | None], Problem]


def check(command: str, root: Path, cwd: str, scopes: list[str]) -> Problem | None:
    """Why `command`, run in `root/cwd`, cannot work as written, or None. `scopes` are the globs of
    the files the task and the tasks it depends on change."""
    if reason := system.shell_only(command):
        return Problem("shell_only", reason, None, False)
    try:
        words = shlex.split(command.strip(), posix=not system.WINDOWS)
    except ValueError:
        return None  # `command_problem` refuses it
    if not words:
        return None
    if system.WINDOWS:
        words = [word.strip('"') for word in words]
    program, args = words[0], words[1:]
    if ASSIGNMENT.match(program):
        return Problem("program_missing", f"starts with `{program}`: there is no shell to set a variable; set it "
                       "in a script or a Makefile target", None, False)
    name = re.sub(r"\.(exe|cmd)$", "", re.split(r"[/\\]", program)[-1])
    here = root / cwd

    def missing(code: str, message: str, path: Path | None) -> Problem:
        file = None if path is None else os.path.relpath(path, root).replace(os.sep, "/")
        if file is None or file.split("/")[0] == "..":
            return Problem(code, message, None, False)
        if any(fnmatch.fnmatch(file, glob) for glob in scopes):
            return Problem(code, f"{message} (expected: a task's scope includes `{file}`)", file, True)
        return Problem(code, f"{message}; if this task adds it, list `{file}` in its scope", file, False)

    if name in SHELLS and _inline(args) and (system.WINDOWS or _ci_on_windows(root)):
        return Problem("bash_on_windows", f"uses `{name} -c`, which does not run on Windows: call a test or script "
                       "directly, or make the AC manual", None, False)

    not_found = f"runs '{program}', which is not found here: check it is a command, or make the AC manual"
    if "/" in program or (system.WINDOWS and "\\" in program):
        path = here / program
        suffixes = ("", ".exe", ".cmd", ".bat") if system.WINDOWS else ("",)
        if not any(Path(f"{path}{suffix}").is_file() for suffix in suffixes):
            return missing("program_missing", not_found, path)
        if os.name != "nt" and not Path(program).is_absolute() and not path.stat().st_mode & 0o111:
            return missing("not_executable", f"runs '{program}', which has no exec bit: `chmod +x` it, or run it "
                           "with its interpreter", path)
    elif not shutil.which(program):
        return Problem("program_missing", not_found, None, False)

    if script := _script(name, args):
        if not (here / script).is_file():
            return missing("script_missing", f"runs the script `{script}`, which does not exist", here / script)
    elif name == "make":
        return _make(args, root, here, missing)
    elif name == "just":
        return _just(args, root, here, missing)
    elif name in NODE_RUNNERS:
        return _node(name, args, root, here, missing)
    return None


def _inline(args: list[str]) -> bool:
    """Whether a shell is given the command as text (`-c`, `-lc`)."""
    for arg in args:
        if not arg.startswith("-") or arg.startswith("--"):
            return False
        if "c" in arg:
            return True
    return False


def _ci_on_windows(root: Path) -> bool:
    for path in (root / ".github" / "workflows").glob("*.y*ml"):
        lines = facts.read_text(path).splitlines()
        if any(WINDOWS_RUNNER.search(line.split("#", 1)[0]) for line in lines):
            return True
    return False


def _script(name: str, args: list[str]) -> str | None:
    """The script file `bash`, `sh`, `python` or `node` is given, when it surely is one."""
    python = bool(PYTHON.match(name))
    if not (python or name in SHELLS or name == "node"):
        return None
    for arg in args:
        if not arg.startswith("-"):
            return arg if arg.endswith(SCRIPT_SUFFIXES) else None
        short = "" if arg.startswith("--") else arg[1:]
        if name == "node" and arg.split("=")[0] in NODE_OPTIONS:
            return None
        if python and any(letter in short for letter in "cmWX"):
            return None
        if name in SHELLS and ("c" in short or "o" in short or arg == "--rcfile"):
            return None
    return None


def _make(args: list[str], root: Path, here: Path, missing: Missing) -> Problem | None:
    targets: list[str] = []
    for index, arg in enumerate(args):
        if arg.startswith("-"):
            if arg != "--" and not MAKE_PLAIN_OPTION.match(arg):
                return None  # it may read another file or folder
        elif not ("=" in arg or (arg.isdigit() and index and args[index - 1] in ("-j", "-l"))):
            targets.append(arg)
    present = _files(here)
    makefile = next((here / name for name in MAKEFILES if name in present), None)
    if not targets:
        return None
    if makefile is None:
        return missing("target_missing", f"runs `make {targets[0]}`, but there is no Makefile", here / "Makefile")
    text = facts.read_text(makefile)
    if MAKE_UNREADABLE.search(text):
        return None
    known = {name for line in facts.MAKE_RULE.findall(text) for name in line.split()}
    for target in targets:
        if target not in known and not target.startswith(".") and not (here / target).exists():
            return missing("target_missing", f"runs `make {target}`, but `{makefile.name}` has no target "
                           f"`{target}`", makefile)
    return None


def _files(folder: Path) -> set[str]:
    """The names of the files in `folder` as they are on disk: on macOS and Windows `makefile` also opens
    `Makefile`, so asking `is_file()` of each spelling would report the wrong one."""
    try:
        return {entry.name for entry in folder.iterdir() if entry.is_file()}
    except OSError:
        return set()


def _upwards(root: Path, here: Path, names: tuple[str, ...]) -> Path | None:
    """The nearest file of `names` in `here` or above it, up to the repository root."""
    for folder in (here, *here.parents):
        present = _files(folder)
        for name in names:
            if name in present or ("/" in name and (folder / name).is_file()):
                return folder / name
        if folder == root:
            break
    return None


def _just(args: list[str], root: Path, here: Path, missing: Missing) -> Problem | None:
    recipe = None
    for arg in args:
        if arg in ("-q", "--quiet", "-v", "--verbose") or "=" in arg:
            continue
        if arg.startswith("-") or "::" in arg or "/" in arg:
            return None
        recipe = arg
        break
    if recipe is None:
        return None
    found = _upwards(root, here, facts.JUSTFILES)
    if found is None:
        return missing("target_missing", f"runs `just {recipe}`, but there is no justfile", here / "justfile")
    text = facts.read_text(found)
    if JUST_UNREADABLE.search(text):
        return None
    if recipe in [*facts.JUST_RECIPE.findall(facts.QUOTED.sub('""', text)), *JUST_ALIAS.findall(text)]:
        return None
    return missing("target_missing", f"runs `just {recipe}`, but `{found.name}` has no recipe `{recipe}`", found)


def _node(runner: str, args: list[str], root: Path, here: Path, missing: Missing) -> Problem | None:
    own = args[:args.index("--")] if "--" in args else args
    if any(arg.split("=")[0] in NODE_ELSEWHERE for arg in own):
        return None
    words = [arg for arg in own if not arg.startswith("-")]
    if words[:1] in (["run"], ["run-script"]) and len(words) > 1:
        script = words[1]
    elif runner == "npm" and words[:1] in (["test"], ["t"]):
        script = "test"
    else:
        return None
    # `run` also takes a file (bun) or a program a dependency installed (pnpm, yarn, bun).
    if runner != "npm" and (PurePosixPath(script).suffix in SCRIPT_SUFFIXES or (here / script).is_file()
                            or _upwards(root, here, (f"node_modules/.bin/{script}",))):
        return None
    found = _upwards(root, here, ("package.json",))
    if found is None:
        return missing("npm_script_missing", f"runs the script `{script}`, but there is no package.json",
                       here / "package.json")
    if script in dict(facts.package_scripts(found)):
        return None
    try:
        json.loads(facts.read_text(found))
    except (ValueError, RecursionError):
        return None
    return missing("npm_script_missing", f"runs the script `{script}`, which `package.json` does not have", found)


def report(tasks: list[dict[str, Any]], root: Path,
           checks: dict[str, Any] | None = None) -> tuple[list[str], list[dict[str, Any]]]:
    """(warnings, findings) for the AC commands of `tasks`: a finding per command that cannot run
    (`task, ac, code, command, message, file, expected`), and a warning for each one that nothing is
    expected to create, or that runs the same command twice. `checks` are the project's, when the
    caller already loaded them."""
    if checks is None:
        checks = config.load_config(root / ".factory/config.toml")["checks"]
    by_id = {str(task.get("id")): task for task in tasks}
    warnings: list[str] = []
    findings: list[dict[str, Any]] = []
    for task in tasks:
        scopes = _scopes(task, by_id)
        commands: dict[tuple[str, str], list[str]] = {}  # (command, cwd) -> what runs it
        for name, project in checks.items():
            commands.setdefault((project["command"], project["cwd"]), []).append(f"check:{name}")
        named = task.get("verification") or {}
        for ac, how in (task.get("acceptance") or {}).items():
            if how == "manual":
                continue
            cwd = ""
            if isinstance(how, dict):
                ref = verification.reference(how)
                if ref is None or ref[1] not in (checks if ref[0] == "check" else named):
                    continue
                if ref[0] == "check":
                    command, cwd = checks[ref[1]]["command"], checks[ref[1]]["cwd"]
                else:
                    command = named[ref[1]]
            else:
                command = how
                commands.setdefault((command, ""), []).append(ac)
            if problem := check(command, root, cwd, scopes):
                message = mask_secrets(f"{task['id']}: {ac} {problem.message}")
                findings.append({"task": str(task["id"]), "ac": str(ac), "code": problem.code,
                                 "command": mask_secrets(command), "message": message, "file": problem.file,
                                 "expected": problem.expected})
                if not problem.expected:
                    warnings.append(message)
        for obligations in commands.values():
            if len(obligations) > 1 and any(o.startswith("AC-") for o in obligations):
                warnings.append(f"{task['id']}: duplicate command for {', '.join(obligations)}; "
                                "use explicit shared check/verification references when one execution suffices")
    return warnings, findings


def _scopes(task: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> list[str]:
    """The `scope` globs of `task` and of every task of the change it depends on."""
    globs: list[str] = []
    pending, seen = [task], {str(task.get("id"))}
    while pending:
        current = pending.pop()
        globs += current.get("scope") or []
        for dep in map(str, current.get("depends_on") or []):
            if dep in by_id and dep not in seen:
                seen.add(dep)
                pending.append(by_id[dep])
    return globs


def command_warnings(tasks: list[dict[str, Any]], root: Path, checks: dict[str, Any] | None = None) -> list[str]:
    """The warnings of `report`."""
    return report(tasks, root, checks)[0]
