"""`doctor`'s warnings, and the workarounds a repository no longer needs. It only reads."""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from swfactory.adapters import agents as agent_providers
from swfactory.app.init import facts, trust
from swfactory.app.init import skills as init_skills
from swfactory.core import languages, system
from swfactory.core.output import redact_secrets
from swfactory.store import config


def permission_warnings(root: Path, agents: tuple[str, ...] | None = None) -> list[str]:
    """Agent settings that skip permission prompts (then approval rests on the skills' rules)."""
    if agents is None:
        agents = trust.repo_agents(root)
    home = Path.home()
    return [w for p in agent_providers.PROVIDERS
            if agents is None or p.name in agents
            for w in p.permission_warnings(root, home)]


# Names that older versions wrote into a repository's instructions, and what replaced them.
STALE_NAMES = (
    (re.compile(r"/factory-implement\b"), "/factory-implement", "/factory-build"),
    (re.compile(r"`factory (?:task|design|board|doctor|init|status)\b"), "the `factory` command", "`swfactory`"),
)


def old_model_key_warnings(configured: dict[str, Any] | None) -> list[str]:
    keys = config.old_model_keys(configured) if configured else []
    if not keys:
        return []
    return [f"{', '.join(keys)}: models are now set per provider in [models.<agent>]; /factory-init moves them "
            "(one with no agent in agents.lead or agents.reviewer is ignored: move it by hand)"]


def old_review_key_warnings(configured: dict[str, Any] | None) -> list[str]:
    keys = [f"review.{key}" for key in config.OLD_REVIEW_KEYS if key in (configured or {}).get("review", {})]
    if not keys:
        return []
    return [f"{', '.join(keys)}: the review is now one `review.mode`; /factory-init replaces them with it"]


def board_language_warning(configured: dict[str, Any] | None) -> list[str]:
    if configured is None:
        return []
    artifacts = str(configured.get("language", {}).get("artifacts") or "").strip()
    if not artifacts or languages.resolve(artifacts) is not None:
        return []
    return [f"the board has no {artifacts} translation; it shows in English"]


def agents_mcp_warning(configured: dict[str, Any] | None) -> list[str]:
    if configured is None or configured["agents"]["mcp"] == "all":
        return []
    lead = configured["agents"].get("lead", "")
    reviewer = configured["agents"].get("reviewer", "")
    other_models = any(p.name in configured.get("models", {})
                       for p in agent_providers.PROVIDERS if not p.supports_mcp)
    lead_p = agent_providers.find(lead)
    reviewer_p = agent_providers.find(reviewer) if reviewer else None
    if (lead_p is not None and lead_p.supports_mcp
            and (not reviewer or (reviewer_p is not None and reviewer_p.supports_mcp))
            and not other_models):
        return []
    labels = [provider.label for provider in agent_providers.PROVIDERS if not provider.supports_mcp]
    if not labels:
        return []
    listed = labels[0] if len(labels) == 1 else f"{', '.join(labels[:-1])} and {labels[-1]}"
    return [f"agents.mcp only applies to Claude Code; {listed} ignore it"]


def effort_warnings(configured: dict[str, Any] | None) -> list[str]:
    if configured is None:
        return []
    warnings = []
    for provider in agent_providers.PROVIDERS:
        if provider.supports_effort:
            continue
        table = configured.get("models", {}).get(provider.name, {})
        if not isinstance(table, dict):
            continue
        warnings += [f"{role}: {provider.label} ignores effort; the model's default is used"
                     for role in config.MODEL_ROLES if str(table.get(f"{role}_effort") or "").strip()]
    return warnings


def deploy_command_warnings(configured: dict[str, Any] | None) -> list[str]:
    """Warnings for `[[environments]]` `deploy_command` values that fail `task check-deploy`."""
    if configured is None:
        return []
    return [
        err for env in configured.get("environments", [])
        if "deploy_command" in env and (err := config.deploy_command_error(env["name"], env["deploy_command"]))
    ]


def stale_references(root: Path) -> list[str]:
    """Instructions and docs that still name a renamed skill or command. Decisions are history
    and are not checked."""
    files = [root / name for name in ("AGENTS.md", "CLAUDE.md", "README.md")]
    files += sorted(p for p in (root / "docs").rglob("*.md") if "decisions" not in p.relative_to(root).parts)
    warnings = []
    for file in files:
        try:
            text = file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for pattern, old, new in STALE_NAMES:
            if pattern.search(text):
                warnings.append(f"{file.relative_to(root).as_posix()} still mentions {old}: it is now {new}")
    return warnings


def check_command_warnings(root: Path, configured: dict[str, Any] | None = None) -> list[str]:
    """`[checks]` and `[verify] ready` commands that can never run, since they run without a shell."""
    loaded = configured if configured is not None else config.load_config(root / ".factory" / "config.toml")
    commands = {f"checks.{name}": check for name, check in loaded["checks"].items()}
    if "ready" in loaded["verify"]:
        commands["verify.ready"] = loaded["verify"]["ready"]
    warnings = [f"{key} {reason}" for key, check in commands.items()
                if (reason := system.shell_only(check["command"]))]
    warnings += [f"{key}.quick {reason}" for key, check in commands.items()
                 if check.get("quick") and (reason := system.shell_only(check["quick"]))]
    return warnings


COMPOSE_DIRS = (".", "deploy", "deploy/compose", "docker", "infra", "ops")
DATASTORE_WORD = r"(?:postgres|mysql|mariadb|mongo|redis)"
DATASTORE_SERVICE = re.compile(
    rf"^\s*{DATASTORE_WORD}[\w-]*:\s*$|^\s*image:\s*\S*{DATASTORE_WORD}", re.IGNORECASE | re.MULTILINE
)
ISOLATION_HINT = re.compile(r"(?i)testcontainers|pgtestdb|pg[-_]?template")


def shared_test_environment_warning(root: Path) -> list[str]:
    """A loose, best-effort signal only: a Compose file with what looks like a long-lived
    datastore service, and no sign (in the usual dependency manifests) that tests provision
    their own isolated instance, nor an Orca setup hook that prepares each worktree. This never
    claims the tests actually depend on that shared service, only that it is worth a person
    looking — `/factory-design` is where the actual evidence, risk and a decoupling approach (if
    warranted) would be worked out; this only flags the raw fact, the same way other `doctor()`
    warnings do."""
    compose = [p for d in COMPOSE_DIRS for p in sorted((root / d).glob("*compose*.y*ml")) if p.is_file()]
    if not any(_looks_like_datastore(p) for p in compose) or facts.worktree_hooks(root)["setup"]:
        return []
    manifests = [root / name for name in ("pyproject.toml", "package.json", "requirements.txt", "go.mod")]
    if any(ISOLATION_HINT.search(p.read_text(encoding="utf-8", errors="replace")) for p in manifests if p.is_file()):
        return []
    return ["a Compose service here looks like a long-lived datastore, with no sign (in the usual "
            "dependency files) that tests provision their own isolated instance: if your checks "
            "depend on that shared service, consider a /factory-design to look at decoupling them "
            "(e.g. an ephemeral per-task database cloned from a migrated template) before running "
            "several tasks on it concurrently"]


def verify_ready_warning(root: Path, configured: dict[str, Any] | None = None,
                         shared_datastore: bool | None = None) -> list[str]:
    """A shared datastore, no setup hook and no `[verify] ready`: a stopped service would read as
    a failing check."""
    has_shared = shared_datastore if shared_datastore is not None else bool(shared_test_environment_warning(root))
    loaded = configured if configured is not None else config.load_config(root / ".factory" / "config.toml")
    if not has_shared or "ready" in loaded["verify"]:
        return []
    return ["[verify] ready is not set: if your checks need that Compose datastore, set it to a command that "
            "fails when the datastore is down (e.g. `make db-ready`), so `task verify` says the environment "
            "is not ready instead of reporting a failed check"]


def _looks_like_datastore(path: Path) -> bool:
    try:
        return bool(DATASTORE_SERVICE.search(path.read_text(encoding="utf-8", errors="replace")))
    except OSError:
        return False


MAX_EXAMPLES = 5


def skill_drift_warnings(root: Path, configured: dict[str, Any] | None = None) -> list[str]:
    """Installed Factory skills that don't match this CLI: at most one warning for the older (or
    missing) files, one for the newer ones and one for those edited by hand."""
    if not any((root / base).is_dir() for base in init_skills.SKILL_BASES):
        return []
    if configured is not None:
        recorded = configured.get("templates", {})
    elif (root / ".factory").is_dir():
        recorded = config.load_config(root / ".factory" / "config.toml").get("templates", {})
    else:
        recorded = {}
    files = init_skills.skill_files_status(root, recorded)
    if all(f.missing for f in files):  # only other skills here: the Factory is not installed
        return []
    readable = [f for f in files if not f.unreadable]
    kept = [f for f in readable if not f.customized]
    cases = (
        ([f for f in kept if f.installed is None or f.installed < f.shipped],
         "older than this swfactory ships, or missing: run /factory-init with no task in progress "
         "(from the base branch, or a branch from it if the base branch requires PRs; running tasks "
         "keep their own copy)"),
        ([f for f in kept if f.installed is not None and f.installed > f.shipped],
         "newer than this swfactory ships: this swfactory is older than the repository's skills, "
         "upgrade it (uv tool upgrade swfactory)"),
        ([f for f in readable if f.customized],
         "customized: /factory-init won't overwrite them, review them by hand"),
    )
    return [f"{len(drifted)} Factory skill file(s) {what}. For example: "
            + "; ".join(_describe(f) for f in drifted[:MAX_EXAMPLES])
            for drifted, what in cases if drifted]


def _describe(file: init_skills.SkillFile) -> str:
    installed = "missing" if file.missing else "no mark" if file.installed is None else f"@{file.installed}"
    return f"{file.path} {installed}, shipped @{file.shipped}"


# Doctor's file-reading warnings by fixed category. Public, so `swfactory report` can count them
# per category without reaching into private helpers (their messages hold paths: free text).
DOCTOR_FILE_CHECKS: dict[str, Callable[[Path], list[str]]] = {
    "permission_prompts_skipped": permission_warnings,
    "stale_reference": stale_references,
    "check_commands": check_command_warnings,
    "shared_test_environment": shared_test_environment_warning,
    "verify_ready_unset": verify_ready_warning,
    "skills_outdated": skill_drift_warnings,
}


@dataclass(frozen=True)
class Workaround:
    """Something a repository did to get around a swfactory limit that `since` removed."""

    id: str
    since: str
    detect: Callable[[dict[str, Any]], str | None]  # (loaded config) -> evidence
    advice: str


def _shell_wrapped_checks(loaded: dict[str, Any]) -> str | None:
    """Checks (and `[verify] ready`) written as `bash -c '…'` or `sh -c '…'`."""
    commands = {f"checks.{name}": check["command"] for name, check in loaded["checks"].items()}
    if "ready" in loaded["verify"]:
        commands["verify.ready"] = loaded["verify"]["ready"]["command"]
    found = []
    for key, command in commands.items():
        try:
            words = shlex.split(command, posix=not system.WINDOWS)
        except ValueError:
            continue
        if not words or PurePosixPath(words[0]).name not in ("bash", "sh"):
            continue
        # Only the shell's own options, before its first operand, make it a wrapper.
        for word in words[1:]:
            if not word.startswith("-"):
                break
            if re.fullmatch(r"-[A-Za-z]*c", word):
                found.append(f"{key} = {json.dumps(command)}")
                break
    return "; ".join(found) or None


# Suggestions only: `init` never rewrites what these point at.
WORKAROUNDS = (
    Workaround(
        id="shell-wrapped-check", since="3.5.0", detect=_shell_wrapped_checks,
        advice='a check can name its folder, `{ command = "…", cwd = "…" }`: use that, or a Makefile '
               "target for several steps, instead of wrapping the command in a shell",
    ),
)


def obsolete(loaded: dict[str, Any]) -> list[dict[str, str]]:
    return [{"id": w.id, "since": w.since, "evidence": redact_secrets(evidence), "advice": w.advice}
            for w in WORKAROUNDS if (evidence := w.detect(loaded))]
