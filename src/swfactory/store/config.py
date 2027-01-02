"""Load `.factory/config.toml`, fill in the defaults and validate known values.

Raises FactoryError "config_invalid" (EXIT_PRECONDITION) for invalid TOML, an unknown
schema_version or a known key with a bad value. Unknown sections and keys are kept unvalidated.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from swfactory.adapters import agents as agent_providers
from swfactory.adapters import hosts
from swfactory.core import system
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.domain.pilot import MAX_PILOT_RUNNING as MAX_PILOT_RUNNING
from swfactory.domain.verification import Check as Check
from swfactory.store import workspace_numbers

SCHEMA_VERSION = 1


def _defaults() -> dict[str, Any]:
    """A fresh copy of the defaults, so a load can fill them in without copying."""
    return {
        "schema_version": SCHEMA_VERSION,
        "orca": {"min_version": "1.4.244"},
        # Where agents open: `auto` (Orca when it is running, else the system terminal, else `manual`), `orca`,
        # a terminal's name (`hosts.opener_names()`) or `manual` (swfactory prints the command to run).
        "terminal": {"open": "auto"},
        "checks": {},
        "review": {"mode": "auto", "max_failed_rounds": 2},  # optional: instructions (repository file paths)
        # `git.base`: the base branch (absent: `origin/HEAD`, else `main` or `master`). `git.cleanup`: whether
        # swfactory stops idle agents and removes the workspace and local branch after merge.
        # `git.code_scanning`: what a pull request's new code scanning alerts do: `off` (not read), `warn` (shown)
        # or `block` (stop the merge). `git.ci_fix`: `once` (default: one automatic rework per failure cycle)
        # or `off`.
        "git": {"cleanup": True, "code_scanning": "warn",
                "ci_fix": "once"},
        # Where task workspaces are made (`root`, absent: `<repo>-worktrees` next to the repo), the untracked
        # files copied into each (`copy`, globs) and the commands run when one is made (`setup`) and removed
        # (`archive`); absent, the repo's `orca.yaml` scripts are used.
        "workspace": {"copy": []},
        "language": {"artifacts": "en", "person": "en"},
        "board": {"port": 8765},
        # The providers /factory-build uses by default: an empty lead means "ask", an empty reviewer
        # means the lead's own provider. `mcp` limits MCP servers for Claude Code ("all", "none", or names).
        "agents": {"lead": "", "reviewer": "", "mcp": "all"},
        # `[models.<provider>]`: the model and effort of each role (`MODEL_ROLES`), named as the person
        # says them ("opus 5.5") or by id. Empty or absent means the agent's own default.
        "models": {},
        # Named environments this repo actually has (0..N; absent means none declared). Each is a
        # `[[environments]]` table: `name` (free), `tier` (one of ENVIRONMENT_TIERS, a suggestion
        # only), `isolated_from_production` (explicitly confirmed, never inferred), optional
        # `agent_may_act_freely` override, and optional `deploy_check`/`start_command`/
        # `stop_command`/`reset_command` (free-form commands this repo provides) and
        # `deploy_command` (how the person deploys; handed to them, never run).
        "environments": [],
        # Repo-declared change categories that always need an explicit extra approval at
        # `task finish`, independent of and in addition to the task's design approval.
        "approvals": {"categories": {}},
        # Where this repo's own ADRs live, if it already has a one-file-per-decision convention
        # swfactory should read instead of assuming `docs/decisions/`.
        "docs": {"adr": {}},
        # `task verify`: `exclusive` runs one task's verify at a time (for a shared service),
        # `max_parallel` (unset by default) that many, and it wins over `exclusive`; the
        # optional `ready` command (written like a check) says whether the environment is up,
        # `timeout_minutes` is how long one check or acceptance command may run before it is killed,
        # `ci_checks` whether checks marked `ci = true` are left to the PR's CI (`defer`) or run locally too, and
        # `after_update` whether passed `ci = true` checks stay valid after an unrelated base update (`ci` vs `local`).
        "verify": {"exclusive": False, "timeout_minutes": 30, "ci_checks": "defer", "after_update": "local"},
        "pilot": {"max_running": 2},
    }


DEFAULTS = _defaults()  # for readers; `load_config` starts from its own copy

# The coding agents swfactory can drive. Adding one starts here.
AGENT_NAMES = agent_providers.names()
AGENT_PROGRAMS = {p.name: p.program for p in agent_providers.PROVIDERS if p.program != p.name}
AGENTS = ("", *AGENT_NAMES)  # "" means "ask"
MODEL_ROLES = ("lead", "reviewer", "advisor", "worker")
# Replaced by `[models.<provider>]` in 3.5; still read, and moved by `init`.
OLD_MODEL_KEYS = ("lead_model", "lead_effort", "reviewer_model", "reviewer_effort")

REVIEW_MODES = ("auto", "always", "never")
# The two review types before 3.5, now one `[review] mode`; still read, and moved by `init`.
OLD_REVIEW_KEYS = ("quality", "conformance")
CODE_SCANNING_MODES = ("off", "warn", "block")
CI_FIX_MODES = ("once", "off")
CI_CHECK_MODES = ("defer", "local")
AFTER_UPDATE_MODES = ("local", "ci")
ENVIRONMENT_TIERS = ("production", "staging", "testing", "development", "other")
DEPLOY_COMMAND_PLACEHOLDERS = ("{sha}", "{ref}", "{tag}")
WORKSPACE_ENV_PLACEHOLDERS = (
    "{number}", "{id}", "{port}", *(f"{{port+{i}}}" for i in range(1, workspace_numbers.BLOCK_SIZE))
)
_PLACEHOLDER = re.compile(r"(?<!\$)\{\s*[A-Za-z_][\w.-]*\s*\}")  # `${VAR}` is the shell's, not ours


def load_config(path: Path) -> dict[str, Any]:
    """Return the config at `path` merged over the defaults; a missing file gives the defaults."""
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raw = {}
    except (UnicodeDecodeError, OSError) as exc:
        raise _invalid(f"{path} cannot be read as UTF-8 text: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise _invalid(f"{path} is not valid TOML: {exc}") from exc

    config = _defaults()
    for key, value in raw.items():
        if isinstance(DEFAULTS.get(key), dict):
            if not isinstance(value, dict):
                raise _invalid(f"{key} must be a table, got {value!r}")
            config[key].update(value)
            if key == "review" and "max_rounds" in value and "max_failed_rounds" not in value:
                del config[key]["max_failed_rounds"]  # the older name, read when the new one is absent
        else:
            config[key] = value

    raw_language = raw.get("language")
    if not isinstance(raw_language, dict) or "person" not in raw_language:
        config["language"]["person"] = config["language"]["artifacts"]
    _validate(config)
    _read_old_models(config)
    if "mode" not in raw.get("review", {}):
        config["review"]["mode"] = review_mode(config["review"])
    return config


def verify_slots(config: dict[str, Any]) -> int | None:
    """How many verifies may run at once; None: no limit."""
    verify = config["verify"]
    return verify.get("max_parallel") or (1 if verify["exclusive"] else None)


def review_mode(old: dict[str, Any]) -> str:
    """The `mode` the old `quality` / `conformance` keys mean."""
    values = [old.get(key) for key in OLD_REVIEW_KEYS]
    if "always" in values:
        return "always"
    return "never" if values == ["never", "never"] else "auto"


def old_model_keys(config: dict[str, Any]) -> list[str]:
    """The `agents.*_model` / `*_effort` keys a loaded config still has."""
    return [f"agents.{key}" for key in OLD_MODEL_KEYS if config["agents"].get(key)]


def _read_old_models(config: dict[str, Any]) -> None:
    """An old key is the model (or effort) of the agent configured next to it; the new one wins."""
    for key in OLD_MODEL_KEYS:
        role, _, kind = key.partition("_")
        agent, value = config["agents"][role], config["agents"].get(key)
        if agent and value:
            config["models"].setdefault(agent, {}).setdefault(role if kind == "model" else f"{role}_effort", value)


def _validate_verify(verify: dict[str, Any]) -> None:
    _bool("verify.exclusive", verify["exclusive"])
    if "max_parallel" in verify:
        _positive("verify.max_parallel", verify["max_parallel"])
    if "ready" in verify:
        ready = _check("verify.ready", verify["ready"])
        if "timeout_minutes" in ready:
            raise _invalid("verify.ready has a fixed limit of 2 minutes: remove its timeout_minutes")
        if ready.get("ci"):
            raise _invalid("verify.ready always runs here: remove its ci")
        if ready.get("quick"):
            raise _invalid("verify.ready has no quick mode: remove its quick")
        if "slot" in ready:
            raise _invalid("verify.ready runs before any check: remove its slot")
        if not ready["command"].strip():
            raise _invalid("verify.ready must be a non-empty command")
        verify["ready"] = ready
    _positive("verify.timeout_minutes", verify["timeout_minutes"])
    _choice("verify.ci_checks", verify["ci_checks"], CI_CHECK_MODES)
    _choice("verify.after_update", verify["after_update"], AFTER_UPDATE_MODES)


def _validate_review(review: dict[str, Any]) -> None:
    for key in ("mode", *OLD_REVIEW_KEYS):
        if key in review:
            _choice(f"review.{key}", review[key], REVIEW_MODES)
    # Validate the explicit limit and its legacy alias through the same rule.
    for key in ("max_rounds", "max_failed_rounds"):
        if key in review:
            _positive(f"review.{key}", review[key])
    instructions = review.get("instructions", [])
    if not isinstance(instructions, list) or not all(_relative_path(p) for p in instructions):
        raise _invalid("review.instructions must be a list of repository-relative file paths, "
                       f"got {instructions!r}")


def _validate(config: dict[str, Any]) -> None:
    version = config["schema_version"]
    if type(version) is not int or version != SCHEMA_VERSION:
        raise _invalid(f"schema_version {version!r} is not supported (expected {SCHEMA_VERSION})")
    _str("orca.min_version", config["orca"]["min_version"])
    _choice("terminal.open", config["terminal"]["open"], ("auto", *hosts.opener_names()))
    config["checks"] = {name: _check(f"checks.{name}", value) for name, value in config["checks"].items()}
    _validate_verify(config["verify"])
    _validate_review(config["review"])
    memory = config.get("memory", {})
    if not isinstance(memory, dict):
        raise _invalid("memory must be a table")
    for name in ("paths", "behavior_paths"):
        value = memory.get(name, [])
        if not isinstance(value, list) or not all(_relative_path(p) for p in value):
            raise _invalid(f"memory.{name} must contain relative repository path globs")
    _bool("git.cleanup", config["git"]["cleanup"])
    _choice("git.code_scanning", config["git"]["code_scanning"], CODE_SCANNING_MODES)
    _choice("git.ci_fix", config["git"]["ci_fix"], CI_FIX_MODES)
    if "base" in config["git"] and (not isinstance(config["git"]["base"], str) or not config["git"]["base"].strip()):
        raise _invalid(f"git.base must be a branch name, got {config['git']['base']!r}")
    _validate_workspace(config["workspace"])
    for role in ("lead", "reviewer"):
        _choice(f"agents.{role}", config["agents"][role], AGENTS)
    if "director" in config["agents"]:
        _choice("agents.director", config["agents"]["director"], AGENTS)
    _validate_agents_mcp(config["agents"]["mcp"])
    for key in OLD_MODEL_KEYS:
        _str(f"agents.{key}", config["agents"].get(key, ""))
    _validate_models(config["models"])
    port = config["board"]["port"]
    if type(port) is not int or not 1 <= port <= 65535:
        raise _invalid(f"board.port must be a TCP port number, got {port!r}")
    max_running = config["pilot"]["max_running"]
    if type(max_running) is not int or not 1 <= max_running <= MAX_PILOT_RUNNING:
        raise _invalid(f"pilot.max_running must be an integer between 1 and {MAX_PILOT_RUNNING}, got {max_running!r}")
    _validate_environments(config["environments"])
    _validate_approval_categories(config["approvals"]["categories"])
    _validate_adr_config(config["docs"]["adr"])
    for key in ("artifacts", "person"):
        language = config["language"].get(key)
        if not isinstance(language, str) or not language.strip() or not language.isprintable():
            raise _invalid(f"language.{key} must be a language code or name, got {language!r}")


def _validate_workspace(workspace: dict[str, Any]) -> None:
    for key in ("root", "setup", "archive"):
        if key in workspace and (not isinstance(workspace[key], str) or not workspace[key].strip()):
            raise _invalid(f"workspace.{key} must be a non-empty string, got {workspace[key]!r}")
    patterns = workspace["copy"]
    if not isinstance(patterns, list) or not all(_relative_path(p) for p in patterns):
        raise _invalid(f"workspace.copy must be a list of repository-relative file globs, got {patterns!r}")
    if "port_base" in workspace:
        port_base = workspace["port_base"]
        if type(port_base) is not int or not 1 <= port_base <= workspace_numbers.MAX_PORT_BASE:
            raise _invalid(f"workspace.port_base must be a TCP port number in 1..{workspace_numbers.MAX_PORT_BASE}, "
                           f"got {port_base!r}")
    if "env" not in workspace:
        return
    env = workspace["env"]
    if not isinstance(env, dict):
        raise _invalid(f"workspace.env must be a table, got {env!r}")
    for name, value in env.items():
        if not isinstance(name, str) or not name.strip():
            raise _invalid(f"workspace.env keys must be non-empty strings, got {name!r}")
        if name.upper().startswith(("SWFACTORY_", "ORCA_")):
            raise _invalid(f"workspace.env.{name} cannot start with SWFACTORY_ or ORCA_")
        if not isinstance(value, str):
            raise _invalid(f"workspace.env.{name} must be a string, got {value!r}")
        for placeholder in workspace_numbers.PLACEHOLDER.findall(value):
            if placeholder not in WORKSPACE_ENV_PLACEHOLDERS:
                raise _invalid(
                    f"workspace.env.{name} has an unknown placeholder {placeholder}; "
                    f"allowed: {{number}}, {{id}}, {{port}}, {{port+1}}..{{port+{workspace_numbers.BLOCK_SIZE - 1}}}"
                )


def _validate_agents_mcp(mcp: Any) -> None:
    if mcp in ("all", "none"):
        return
    if isinstance(mcp, list) and all(isinstance(name, str) and bool(name.strip()) for name in mcp):
        return
    raise _invalid(f"agents.mcp must be 'all', 'none', or a list of server names, got {mcp!r}")


def _check(key: str, value: Any) -> Check:
    """A check written as a command string or as a table with `command` and, optionally, `quick`,
    `cwd`, `timeout_minutes`, `ci` and `slot`."""
    if isinstance(value, str):
        return {"command": value, "cwd": ""}
    if not isinstance(value, dict):
        raise _invalid(f"{key} must be a string command or a table with command and cwd, got {value!r}")
    if unknown := sorted(set(value) - set(Check.__annotations__)):
        raise _invalid(f"{key} has unknown keys {', '.join(map(repr, unknown))}; "
                       "use command, quick, cwd, timeout_minutes, ci and slot")
    command = value.get("command")
    if not isinstance(command, str) or not command.strip():
        raise _invalid(f"{key}.command must be a non-empty string, got {command!r}")
    check: Check = {"command": command, "cwd": ""}
    if "quick" in value:
        quick = value["quick"]
        if not isinstance(quick, str) or not quick.strip():
            raise _invalid(f"{key}.quick must be a non-empty string, got {quick!r}")
        check["quick"] = quick
    if "cwd" in value:
        cwd = value["cwd"]
        if (not isinstance(cwd, str) or not cwd.strip() or PurePosixPath(cwd).is_absolute()
                or PureWindowsPath(cwd).anchor or ".." in PureWindowsPath(cwd).parts):
            raise _invalid(f"{key}.cwd must be a relative path inside the repository, without '..', "
                           f"got {cwd!r}")
        check["cwd"] = cwd
    if "timeout_minutes" in value:
        check["timeout_minutes"] = _positive(f"{key}.timeout_minutes", value["timeout_minutes"])
    if "ci" in value:
        _bool(f"{key}.ci", value["ci"])
        if value["ci"]:
            check["ci"] = True
    if "slot" in value:
        _bool(f"{key}.slot", value["slot"])
        if not value["slot"]:
            check["slot"] = False
    return check


def _relative_path(value: Any) -> bool:
    """A non-empty path inside the repository: not absolute, no `..`."""
    return (isinstance(value, str) and bool(value.strip()) and not value.startswith(("/", "\\"))
            and ":" not in value and ".." not in value.replace("\\", "/").split("/"))


def _validate_environments(environments: Any) -> None:
    if not isinstance(environments, list):
        raise _invalid(f"environments must be an array of tables, got {environments!r}")
    seen: set[str] = set()
    for env in environments:
        if not isinstance(env, dict):
            raise _invalid(f"each [[environments]] entry must be a table, got {env!r}")
        name = env.get("name")
        if not isinstance(name, str) or not name.strip():
            raise _invalid(f"an environments entry needs a non-empty string name, got {name!r}")
        if name in seen:
            raise _invalid(f"environments declares {name!r} more than once")
        seen.add(name)
        _choice(f"environments[{name}].tier", env.get("tier", "other"), ENVIRONMENT_TIERS)
        for flag in ("isolated_from_production", "agent_may_act_freely"):
            if flag in env:
                _bool(f"environments[{name}].{flag}", env[flag])
        for command in ("deploy_check", "start_command", "stop_command", "reset_command"):
            if command in env:
                _str(f"environments[{name}].{command}", env[command], "a string command")


def _validate_models(models: dict[str, Any]) -> None:
    for agent, table in models.items():
        _choice("a [models] table", agent, AGENT_NAMES)
        if not isinstance(table, dict):
            raise _invalid(f"models.{agent} must be a table, got {table!r}")
        for role in MODEL_ROLES:
            for key in (role, f"{role}_effort"):
                _str(f"models.{agent}.{key}", table.get(key, ""))


def _validate_approval_categories(categories: Any) -> None:
    if not isinstance(categories, dict):
        raise _invalid(f"approvals.categories must be a table, got {categories!r}")
    for name, category in categories.items():
        if not isinstance(category, dict):
            raise _invalid(f"approvals.categories.{name} must be a table, got {category!r}")
        paths = category.get("paths")
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p.strip() for p in paths):
            raise _invalid(f"approvals.categories.{name}.paths must be a non-empty list of path globs")
        if "description" in category and not isinstance(category["description"], str):
            raise _invalid(f"approvals.categories.{name}.description must be a string")
        patterns = category.get("content_patterns", [])
        if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
            raise _invalid(f"approvals.categories.{name}.content_patterns must be a list of strings")
        for pattern in patterns:
            _regex(f"approvals.categories.{name}.content_patterns", pattern)


def _validate_adr_config(adr: Any) -> None:
    if not isinstance(adr, dict):
        raise _invalid(f"docs.adr must be a table, got {adr!r}")
    for field in ("dir", "filename_regex", "superseded_marker"):
        if field in adr:
            _str(f"docs.adr.{field}", adr[field])
    if "dir" in adr and not _relative_path(adr["dir"]):
        raise _invalid(f"docs.adr.dir must be a relative repository path, got {adr['dir']!r}")
    for field in ("filename_regex", "superseded_marker"):
        if field in adr:
            _regex(f"docs.adr.{field}", adr[field])


def _regex(key: str, pattern: str) -> None:
    try:
        re.compile(pattern)
    except re.error as exc:
        raise _invalid(f"{key} has an invalid regular expression {pattern!r}: {exc}") from exc


def _str(key: str, value: Any, what: str = "a string") -> None:
    if not isinstance(value, str):
        raise _invalid(f"{key} must be {what}, got {value!r}")


def _bool(key: str, value: Any) -> None:
    if not isinstance(value, bool):
        raise _invalid(f"{key} must be true or false, got {value!r}")


def _positive(key: str, value: Any) -> int:
    if type(value) is not int or value < 1:
        raise _invalid(f"{key} must be a positive integer, got {value!r}")
    return value


def deploy_command_error(name: str, value: Any) -> str | None:
    """Validation error for one `[[environments]]` `deploy_command`, or None when valid."""
    if not isinstance(value, str):
        return f"environments[{name}].deploy_command must be a string command, got {value!r}"
    for placeholder in _PLACEHOLDER.findall(value):
        if placeholder not in DEPLOY_COMMAND_PLACEHOLDERS:
            return (f"environments[{name}].deploy_command has an unknown placeholder {placeholder}; "
                    f"allowed: {', '.join(DEPLOY_COMMAND_PLACEHOLDERS)}")
    return None


def validate_deploy_commands(environments: list[dict[str, Any]]) -> None:
    """Raise `config_invalid` if any declared environment has an invalid `deploy_command`."""
    for env in environments:
        if "deploy_command" in env and (err := deploy_command_error(env["name"], env["deploy_command"])):
            raise _invalid(err)


def fill_deploy_command(command: str, sha: str | None, ref: str | None, tag: str | None = None) -> str:
    """The environment's `deploy_command` with the placeholders whose value is known filled in."""
    for placeholder, value in zip(DEPLOY_COMMAND_PLACEHOLDERS, (sha, ref, tag), strict=True):
        if value:
            command = command.replace(placeholder, value)
    return command


def _choice(key: str, value: Any, allowed: tuple[str, ...]) -> None:
    if value not in allowed:
        raise _invalid(f"{key} is {value!r}; allowed values: {', '.join(allowed)}")


def _invalid(message: str) -> FactoryError:
    return FactoryError("config_invalid", message, EXIT_PRECONDITION,
                        next="fix .factory/config.toml as the message says, then run the command again")


def _update_git_cleanup_toml(body: str, cleanup: bool) -> str:
    """Return `body` with `[git] cleanup` set to `cleanup`, preserving formatting and comments."""
    val = "true" if cleanup else "false"
    data = tomllib.loads(body)
    wanted = {**data, "git": {**data.get("git", {}), "cleanup": cleanup}}
    header = re.search(r"^[ \t]*\[[ \t]*git[ \t]*\][ \t]*(?:#[^\n]*)?$", body, re.MULTILINE)
    if header:
        following = re.search(r"^[ \t]*\[", body[header.end():], re.MULTILINE)
        end = header.end() + following.start() if following else len(body)
        section = body[header.end():end]
        replaced, count = re.subn(
            r"^([ \t]*cleanup[ \t]*=[ \t]*)(?:true|false)([ \t]*(?:#[^\n]*)?)$",
            rf"\g<1>{val}\g<2>",
            section,
            count=1,
            flags=re.MULTILINE,
        )
        candidate = (body[:header.end()] + replaced + body[end:]) if count else (
            f"{body[:header.end()]}\ncleanup = {val}{section}{body[end:]}"
        )
    else:
        replaced, count = re.subn(
            r"^([ \t]*git[ \t]*\.[ \t]*cleanup[ \t]*=[ \t]*)(?:true|false)([ \t]*(?:#[^\n]*)?)$",
            rf"\g<1>{val}\g<2>",
            body,
            count=1,
            flags=re.MULTILINE,
        )
        if count:
            candidate = replaced
        else:
            sep = "\n\n" if body.strip() else ""
            candidate = f"{body.rstrip()}{sep}[git]\ncleanup = {val}\n"
    try:
        parsed = tomllib.loads(candidate)
    except tomllib.TOMLDecodeError:
        parsed = None
    if parsed != wanted:
        raise FactoryError("config_edit_failed", "cannot update git.cleanup automatically in .factory/config.toml",
                           EXIT_PRECONDITION)
    return candidate


def set_git_cleanup(main_checkout: Path, state_dir: Path, cleanup: bool) -> tuple[dict[str, Any], list[str]]:
    """Persist `[git] cleanup` in `.factory/config.toml` atomically under a mutex."""
    state_dir.mkdir(parents=True, exist_ok=True)
    path = main_checkout / ".factory" / "config.toml"
    with system.exclusive_lock(state_dir / ".config.mutex"):
        if path.exists():
            load_config(path)
            raw = path.read_bytes().decode("utf-8-sig")
            ending = "\r\n" if "\r\n" in raw else "\n"
            candidate = _update_git_cleanup_toml(raw.replace("\r\n", "\n"), cleanup)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            val = "true" if cleanup else "false"
            candidate = f"schema_version = {SCHEMA_VERSION}\n\n[git]\ncleanup = {val}\n"
            ending = "\n"
        # The person's own file, changed only in `true`/`false`: written as it is (masking would rewrite
        # their commands), with its permissions and line endings.
        system.write_atomic(path, candidate.replace("\n", ending), newline="", keep_mode=True)
    return {"git": {"cleanup": cleanup}}, []
