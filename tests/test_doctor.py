import hashlib
import json
import re
from pathlib import Path

import pytest

from swfactory.app.init import skills as init_skills
from swfactory.app.init import trust
from swfactory.cli.dispatch import main


def snapshot(root: Path) -> dict[str, str]:
    """Every file of the repository (including .git/index) with its hash."""
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and (".git" not in path.relative_to(root).parts or path.name == "index"):
            files[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def doctor(capsys):
    code = main(["doctor", "--json", "--full"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    return out["data"]


@pytest.fixture
def project(repo, fake_orca, fake_gh, monkeypatch):
    monkeypatch.chdir(repo.root)
    return repo


def test_python_repo(project, capsys):
    (project.root / "pyproject.toml").write_text(
        '[project]\nname = "x"\n[tool.pytest.ini_options]\n[tool.ruff]\n[tool.mypy]\n')
    (project.root / "src/x").mkdir(parents=True)
    report = doctor(capsys)
    assert report["stack"] == ["python"]
    assert report["checks"] == {"test": "pytest", "lint": "ruff check .", "typecheck": "mypy src",
                                "build": "ask"}


def test_node_repo(project, capsys):
    (project.root / "package.json").write_text(json.dumps(
        {"scripts": {"test": "vitest", "lint": "eslint .", "build": "vite build"}}))
    (project.root / "pnpm-lock.yaml").write_text("")
    report = doctor(capsys)
    assert report["stack"] == ["node"]
    assert report["checks"] == {"test": "pnpm run test", "lint": "pnpm run lint", "typecheck": "ask",
                                "build": "pnpm run build"}


def test_makefile_targets(project, capsys):
    (project.root / "Makefile").write_text("test:\n\tgo test ./...\nlint:\n\tgolangci-lint run\n")
    assert doctor(capsys)["checks"] == {"test": "make test", "lint": "make lint", "typecheck": "ask",
                                        "build": "ask"}


def test_empty_repo(project, capsys):
    report = doctor(capsys)
    assert report["stack"] == []
    assert set(report["checks"].values()) == {"ask"}
    assert report["git"]["branch"] == "main"
    assert report["git"]["pending_changes"] == 0
    assert report["factory"]["installed"] is False
    assert report["instructions"] == {"agents_md": False, "claude_md": False, "readme": True, "docs": [],
                                      "skills": [], "other": [], "migrate": []}


def test_orca_gh_and_agents(project, capsys, monkeypatch):
    monkeypatch.setattr(trust, "which", lambda name: "/bin/claude" if name == "claude" else None)
    report = doctor(capsys)
    assert report["orca"]["ok"] is True
    assert report["orca"]["version"] == "1.4.244"
    assert report["orca"]["repo_registered"] is True
    assert report["git"]["base_branch"] == "main"
    assert report["orca"]["external_worktrees_shown"] is False
    assert report["orca"]["orca_skills_installed"] is True
    assert report["agents"] == {"claude": True, "codex": False, "antigravity": False, "grok": False}
    assert report["gh"] == {"installed": True, "authenticated": True}


def test_orca_problems_are_reported_not_raised(project, fake_orca, capsys):
    (project.root / ".factory").mkdir()
    (project.root / ".factory/config.toml").write_text('schema_version = 1\n[terminal]\nopen = "orca"\n')
    fake_orca.fail("status", code="runtime_unavailable", message="Orca is not running")
    report = doctor(capsys)
    assert report["orca"]["ok"] is False
    assert "Orca is not running" in report["orca"]["problem"]
    assert any("Orca" in p for p in report["problems"])


def test_already_initialized(project, capsys):
    (project.root / ".factory").mkdir()
    (project.root / ".factory/config.toml").write_text('schema_version = 1\n[checks]\ntest = "pytest"\n')
    (project.root / "AGENTS.md").write_text("<!-- factory-template: docs/AGENTS.md@1 -->\n# AGENTS\n")
    (project.root / "CLAUDE.md").write_text("@AGENTS.md\n")
    (project.root / ".claude/skills/factory-design").mkdir(parents=True)
    (project.root / ".claude/skills/factory-design/SKILL.md").write_text("x")
    (project.root / ".cursorrules").write_text("old rules")
    (project.root / "docs").mkdir()
    (project.root / "docs/architecture.md").write_text("# Architecture\n")
    report = doctor(capsys)
    assert report["factory"]["installed"] is True
    assert report["checks"]["test"] == "pytest"  # the configured value wins
    assert report["instructions"]["agents_md"] is True
    assert report["instructions"]["skills"] == [".claude/skills/factory-design"]
    assert report["instructions"]["other"] == [".cursorrules"]
    assert report["instructions"]["docs"] == ["docs/architecture.md"]


def test_permission_bypass_warning(project, capsys):
    (project.root / ".claude").mkdir()
    settings = {"permissions": {"defaultMode": "bypassPermissions"}}
    (project.root / ".claude/settings.json").write_text(json.dumps(settings))
    assert any("permission" in w for w in doctor(capsys)["warnings"])


def test_doctor_changes_nothing(project, capsys):
    (project.root / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    (project.root / "untracked.txt").write_text("x")
    before = snapshot(project.root)
    doctor(capsys)
    assert snapshot(project.root) == before


def test_no_ask_warning_once_configured(project, capsys):
    (project.root / ".factory").mkdir()
    (project.root / ".factory/config.toml").write_text('schema_version = 1\n[checks]\ntest = "pytest"\n')
    assert not any("check commands" in w for w in doctor(capsys)["warnings"])


def test_stale_skill_and_command_names_are_warned(project, capsys):
    (project.root / "AGENTS.md").write_text("Use /factory-implement CHG-3.1.\n")
    (project.root / "docs/how").mkdir(parents=True)
    (project.root / "docs/how/flow.md").write_text("Run `factory task verify`.\n")
    (project.root / "docs/decisions").mkdir()
    (project.root / "docs/decisions/0001-x.md").write_text("We chose /factory-implement.\n")
    (project.root / "docs/index.md").write_text("Use /factory-build and `swfactory task verify`.\n")
    warnings = doctor(capsys)["warnings"]
    assert "AGENTS.md still mentions /factory-implement: it is now /factory-build" in warnings
    assert any(w.startswith("docs/how/flow.md still mentions the `factory` command") for w in warnings)
    assert not any("decisions" in w or "index.md" in w for w in warnings)


def test_shared_datastore_without_isolation_hint_is_warned(project, capsys):
    (project.root / "compose.yaml").write_text("services:\n  postgres:\n    image: postgres:18\n  web:\n"
                                                "    build: .\n")
    (project.root / "pyproject.toml").write_text('[project]\nname = "x"\n')
    warnings = doctor(capsys)["warnings"]
    assert any("long-lived datastore" in w for w in warnings)


def test_shared_datastore_with_testcontainers_is_not_warned(project, capsys):
    (project.root / "compose.yaml").write_text("services:\n  db:\n    image: postgres:18\n")
    (project.root / "pyproject.toml").write_text('[project]\nname = "x"\ndependencies = ["testcontainers"]\n')
    assert not any("long-lived datastore" in w for w in doctor(capsys)["warnings"])


def test_compose_without_a_datastore_is_not_warned(project, capsys):
    (project.root / "compose.yaml").write_text("services:\n  web:\n    build: .\n")
    assert not any("long-lived datastore" in w for w in doctor(capsys)["warnings"])


def test_no_compose_file_is_not_warned(project, capsys):
    assert not any("long-lived datastore" in w for w in doctor(capsys)["warnings"])


def _datastore_repo(root):
    (root / "compose.yaml").write_text("services:\n  postgres:\n    image: postgres:18\n")


@pytest.mark.parametrize("name", ["orca.yaml", "orca.yml"])
def test_shared_test_environment_not_warned_with_a_setup_hook(project, capsys, name):
    _datastore_repo(project.root)
    (project.root / name).write_text("scripts:\n  setup: |\n    make test-db\n")
    assert not any("long-lived datastore" in w for w in doctor(capsys)["warnings"])


@pytest.mark.parametrize("content", [
    None,  # no orca.yaml at all
    "",
    "scripts:\n  archive: make drop-db\n",
    'scripts:\n  setup: ""\n',
    "scripts:\n  setup:\n",
    "scripts: setup\n",
    "- setup\n",
    "scripts:\n  setup: [unclosed\n",
    "scripts:\n  setup: make\nwhen: 2026-13-45\n",  # a ValueError, not a YAMLError
])
def test_shared_test_environment_warned_without_a_setup_hook(project, capsys, content):
    _datastore_repo(project.root)
    if content is not None:
        (project.root / "orca.yaml").write_text(content)
    assert any("long-lived datastore" in w for w in doctor(capsys)["warnings"])


def test_shell_only_checks_are_warned_under_check_commands(project, capsys):
    (project.root / ".factory").mkdir()
    (project.root / ".factory/config.toml").write_text(
        'schema_version = 1\n[checks]\nbuild = "make a && pnpm b"\ntest = "make test"\n'
        'lint = { command = "cd x", cwd = "y" }\n')
    warnings = [w for w in doctor(capsys)["warnings"] if w.startswith("checks.")]
    assert len(warnings) == 2
    assert warnings[0].startswith("checks.build uses `&&`") and warnings[1].startswith("checks.lint uses `cd`")


def _verify_config(root, body=""):
    (root / ".factory").mkdir(exist_ok=True)
    (root / ".factory/config.toml").write_text(f"schema_version = 1\n{body}")


def ready_warnings(capsys):
    return [w for w in doctor(capsys)["warnings"] if "[verify] ready" in w]


def test_verify_ready_that_needs_a_shell_is_warned(project, capsys):
    _verify_config(project.root, '[verify]\nready = "cd infra && make db-ready"\n')
    warnings = [w for w in doctor(capsys)["warnings"] if w.startswith("verify.ready")]
    assert len(warnings) == 1 and warnings[0].startswith("verify.ready uses `cd`")


def test_verify_ready_is_suggested_for_a_shared_datastore(project, capsys):
    (project.root / "compose.yaml").write_text("services:\n  db:\n    image: postgres:18\n")
    assert len(ready_warnings(capsys)) == 1
    _verify_config(project.root, '[verify]\nready = "make db-ready"\n')
    assert not ready_warnings(capsys)


@pytest.mark.parametrize("name, content", [
    ("orca.yaml", "scripts:\n  setup: make test-db\n"),
    ("pyproject.toml", '[project]\nname = "x"\ndependencies = ["testcontainers"]\n'),
])
def test_verify_ready_is_not_suggested_when_each_worktree_is_prepared(project, capsys, name, content):
    (project.root / "compose.yaml").write_text("services:\n  db:\n    image: postgres:18\n")
    (project.root / name).write_text(content)
    assert not ready_warnings(capsys)


def test_verify_ready_is_not_suggested_without_a_datastore(project, capsys):
    assert not ready_warnings(capsys)


def installed(project, capsys):
    """A repository with the Factory skills installed by `init`, as this CLI ships them."""
    assert main(["init", "--plan", "--json"]) == 0
    plan_id = json.loads(capsys.readouterr().out)["data"]["plan_id"]
    assert main(["init", "--apply", plan_id, "--json"]) == 0
    capsys.readouterr()
    return project.root


def skill_warnings(capsys):
    report = doctor(capsys)
    assert report["problems"] == []
    return [w for w in report["warnings"] if "Factory skill" in w]


def set_mark(root, path, mark, recorded=True):
    """Rewrite an installed file with another template mark, as another swfactory version would
    have installed it (`recorded`: its hash goes to [templates], so it is not customized)."""
    file = root / path
    old = file.read_text(encoding="utf-8")
    new = re.sub(r"(<!-- factory-template: [\w./-]+@)\d+", rf"\g<1>{mark}", old, count=1)
    assert new != old
    file.write_text(new, encoding="utf-8")
    if recorded:
        config = root / ".factory/config.toml"
        old_sha, new_sha = (hashlib.sha256(t.encode("utf-8")).hexdigest() for t in (old, new))
        text = config.read_text(encoding="utf-8")
        line = f'"{path}" = "sha256:{old_sha}"'
        assert line in text
        config.write_text(text.replace(line, f'"{path}" = "sha256:{new_sha}"'), encoding="utf-8")


BUILD = ".claude/skills/factory-build/SKILL.md"


def build_mark():
    return int(init_skills.MARK.search(init_skills.skill_files()["factory-build/SKILL.md"]).group(2))


def test_skill_drift_older_files_are_warned(project, capsys):
    root = installed(project, capsys)
    before = doctor(capsys)["warnings"]
    set_mark(root, BUILD, 0)
    report = doctor(capsys)
    assert report["problems"] == []
    added = [w for w in report["warnings"] if w not in before]
    assert len(added) == 1
    assert f"{BUILD} @0, shipped @{build_mark()}" in added[0]
    assert "/factory-init" in added[0] and "base branch" in added[0] and "no task in progress" in added[0]


def test_skill_drift_a_missing_file_counts_as_older(project, capsys):
    root = installed(project, capsys)
    (root / BUILD).unlink()
    [warning] = skill_warnings(capsys)
    assert f"{BUILD} missing, shipped @{build_mark()}" in warning and "/factory-init" in warning


def test_skill_drift_newer_files_ask_to_upgrade(project, capsys):
    root = installed(project, capsys)
    set_mark(root, BUILD, 999)
    [warning] = skill_warnings(capsys)
    assert f"{BUILD} @999, shipped @{build_mark()}" in warning
    assert "older than" in warning and "uv tool upgrade swfactory" in warning


@pytest.mark.parametrize("mark", [0, 999, None])
def test_skill_drift_a_customized_file_is_only_customized(project, capsys, mark):
    root = installed(project, capsys)
    if mark is None:  # same mark, edited text
        (root / BUILD).write_text((root / BUILD).read_text(encoding="utf-8") + "my own rule\n", encoding="utf-8")
    else:
        set_mark(root, BUILD, mark, recorded=False)
    [warning] = skill_warnings(capsys)
    assert "customized" in warning and BUILD in warning and "by hand" in warning


def test_skill_drift_none_after_init(project, capsys):
    installed(project, capsys)
    assert skill_warnings(capsys) == []


def test_skill_drift_none_without_a_skills_folder(project, capsys):
    assert skill_warnings(capsys) == []


def test_skill_drift_none_when_only_other_skills_exist(project, capsys):
    other = project.root / ".claude/skills/dev-thing/SKILL.md"
    other.parent.mkdir(parents=True)
    other.write_text("mine\n")
    assert skill_warnings(capsys) == []


def test_skill_drift_each_warning_counts_all_and_lists_five(project, capsys):
    root = installed(project, capsys)
    shipped = [rel for rel, text in init_skills.skill_files().items() if init_skills.MARK.search(text)]
    marked = [f"{base}/{rel}" for base in init_skills.SKILL_BASES for rel in shipped]
    older, newer, edited = marked[:7], marked[7:14], marked[14:21]
    for path in older:
        set_mark(root, path, 0)
    for path in newer:
        set_mark(root, path, 999)
    for path in edited:
        (root / path).write_text((root / path).read_text(encoding="utf-8") + "my own rule\n", encoding="utf-8")
    warnings = skill_warnings(capsys)
    assert len(warnings) == 3
    for warning in warnings:
        assert warning.startswith("7 Factory skill")
        assert warning.count(", shipped @") == 5


def _write_catalog(home, entries):
    folder = home / ".config/orca"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "agent-model-catalog.json").write_text(json.dumps({"version": 3, "entries": entries}), encoding="utf-8")


def test_doctor_warns_about_unlisted_models_with_closest_match(project, tmp_path, monkeypatch, capsys):
    from conftest import set_home

    home = tmp_path / "home"
    set_home(monkeypatch, home)
    _write_catalog(home, [
        {"agent": "claude", "discovered": {"models": [
            {"id": "claude-opus-4-6", "label": "Opus 4.6", "efforts": [{"value": "high"}]},
            {"id": "claude-sonnet-4-6", "label": "Sonnet 4.6", "efforts": [{"value": "medium"}]},
        ]}},
        {"agent": "antigravity", "discovered": {"models": [
            {"id": "gemini-4-neon", "label": "Gemini 4 Neon", "efforts": []},
            {"id": "gemini-4-hydrogen", "label": "Gemini 4 Hydrogen", "efforts": []},
        ]}},
    ])
    (project.root / ".factory").mkdir(exist_ok=True)
    (project.root / ".factory/config.toml").write_text(
        'schema_version = 1\n'
        '[agents]\nlead = "claude"\nlead_model = "claude-opus-4-5"\n'
        '[models.claude]\nreviewer = "opus"\nworker = "totally-unknown-xyz"\n'
        '[models.antigravity]\nlead = "gemini-4-noen"\n'
        '[models.codex]\nlead = "gpt-5.4"\n',
        encoding="utf-8",
    )
    report = doctor(capsys)
    assert report["problems"] == []
    model_warnings = [w for w in report["warnings"] if "catalog" in w]
    assert len(model_warnings) == 3
    assert any("models.claude.lead" in w and "claude-opus-4-5" in w and "claude-opus-4-6" in w for w in model_warnings)
    assert any("models.claude.worker" in w and "totally-unknown-xyz" in w and "closest" not in w
               for w in model_warnings)
    assert any("models.antigravity.lead" in w and "gemini-4-noen" in w and "gemini-4-neon" in w
               for w in model_warnings)
    # `opus` is a Claude alias accepted by resolve -> no warning; `codex` has no catalog -> no warning
    assert not any("reviewer" in w or "codex" in w for w in model_warnings)
    # `init --plan` inherits those warnings too
    assert main(["init", "--plan", "--json"]) == 0
    plan_warnings = json.loads(capsys.readouterr().out)["data"]["warnings"]
    assert all(w in plan_warnings for w in model_warnings)
    monkeypatch.setenv("SWFACTORY_ORCA", str(tmp_path / "no-orca"))  # the catalog an uninstalled Orca left behind
    assert not any("catalog" in w for w in doctor(capsys)["warnings"])


def test_doctor_skips_model_warnings_without_catalog(project, tmp_path, monkeypatch, capsys):
    from conftest import set_home

    set_home(monkeypatch, tmp_path / "empty-home")
    (project.root / ".factory").mkdir(exist_ok=True)
    (project.root / ".factory/config.toml").write_text(
        'schema_version = 1\n[models.claude]\nlead = "claude-opus-4-5"\n', encoding="utf-8"
    )
    report = doctor(capsys)
    assert report["problems"] == []
    assert not any("catalog" in w for w in report["warnings"])


def test_doctor_warns_once_for_agents_mcp_with_non_claude(project, tmp_path, monkeypatch, capsys):
    from conftest import set_home

    set_home(monkeypatch, tmp_path / "empty-home")
    (project.root / ".factory").mkdir(exist_ok=True)
    (project.root / ".factory/config.toml").write_text(
        'schema_version = 1\n[agents]\nlead = "codex"\nmcp = "none"\n', encoding="utf-8"
    )
    warnings = [w for w in doctor(capsys)["warnings"] if "agents.mcp" in w]
    assert len(warnings) == 1 and "Claude" in warnings[0]

    # Claude-only configuration does not warn
    (project.root / ".factory/config.toml").write_text(
        'schema_version = 1\n[agents]\nlead = "claude"\nreviewer = "claude"\nmcp = "none"\n', encoding="utf-8"
    )
    assert not any("agents.mcp" in w for w in doctor(capsys)["warnings"])

    # Default mcp = "all" does not warn even with codex
    (project.root / ".factory/config.toml").write_text(
        'schema_version = 1\n[agents]\nlead = "codex"\nmcp = "all"\n', encoding="utf-8"
    )
    assert not any("agents.mcp" in w for w in doctor(capsys)["warnings"])


def test_doctor_does_not_warn_about_antigravity_effort(project, tmp_path, monkeypatch, capsys):
    # agy honours --effort (since 1.1.10), so an Antigravity effort is passed, not ignored
    from conftest import set_home

    set_home(monkeypatch, tmp_path / "empty-home")
    (project.root / ".factory").mkdir(exist_ok=True)
    (project.root / ".factory/config.toml").write_text(
        'schema_version = 1\n[models.antigravity]\nlead = "gemini-4-hydrogen"\nlead_effort = "high"\n',
        encoding="utf-8",
    )
    assert not any("ignores effort" in w for w in doctor(capsys)["warnings"])


def test_doctor_reports_whether_the_repository_uses_code_scanning(project, fake_gh, capsys):
    assert doctor(capsys)["git"]["code_scanning"] is False  # no analysis found
    fake_gh.set_scanning(default_setup={"state": "configured"})
    assert doctor(capsys)["git"]["code_scanning"] is True
    fake_gh.set_scanning(error="gh: HTTP 403: You are not authorized to read code scanning")
    assert doctor(capsys)["git"]["code_scanning"] is None
    fake_gh.fail()
    assert doctor(capsys)["git"]["code_scanning"] is None  # gh unusable: not asked


def test_the_init_skill_asks_for_code_scanning_only_when_it_is_used():
    decisions = Path(__file__).parents[1] / "src/swfactory/templates/skills/factory-init/references/decisions.md"
    text = decisions.read_text()
    assert "`git.code_scanning` is `true`" in text and "write nothing" in text and "`[git] code_scanning`" in text


def test_doctor_reports_machine_cores_and_memory(project, capsys, monkeypatch):
    from swfactory.app.init import facts

    with monkeypatch.context() as mp:
        mp.setattr(facts.os, "cpu_count", lambda: 4)
        mp.setattr(facts, "read_meminfo", lambda: (8192 * 1024, 4096 * 1024))
        assert doctor(capsys)["machine"] == {"cores": 4, "total_memory_mb": 8192, "available_memory_mb": 4096}

    monkeypatch.setattr(facts.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(facts.sys, "platform", "darwin")
    assert doctor(capsys)["machine"] == {"cores": 8, "total_memory_mb": None, "available_memory_mb": None}


def test_doctor_reports_ci_parallel_tests(project, capsys):
    (project.root / "pyproject.toml").write_text('[project]\nname = "x"\n[tool.pytest.ini_options]\n')
    assert doctor(capsys)["ci_parallel_tests"] is None  # no CI workflows

    workflows = project.root / ".github/workflows"
    workflows.mkdir(parents=True)
    ci = workflows / "ci.yml"
    ci.write_text("on: [pull_request]\njobs:\n  test:\n    steps:\n      - name: run pytest\n        run: pytest\n")
    assert doctor(capsys)["ci_parallel_tests"] is False  # `- name:` is not `-n`

    ci.write_text("on: [pull_request]\njobs:\n  test:\n    steps:\n      - run: pytest -n 4\n")
    assert doctor(capsys)["ci_parallel_tests"] is True

    ci.write_text("on: [pull_request]\njobs:\n  test:\n    steps:\n      - run: pytest --shard=1/4\n")
    assert doctor(capsys)["ci_parallel_tests"] is True

    (project.root / ".factory").mkdir()
    (project.root / ".factory/config.toml").write_text('schema_version = 1\n[checks]\ntest = "pytest -n auto"\n')
    assert doctor(capsys)["ci_parallel_tests"] is False

    (project.root / ".factory/config.toml").write_text('schema_version = 1\n[checks]\n')
    (project.root / "pyproject.toml").unlink()
    assert doctor(capsys)["ci_parallel_tests"] is None  # local test command is "ask"


def test_the_init_skill_proposes_max_parallel_and_parallel_tests():
    decisions = Path(__file__).parents[1] / "src/swfactory/templates/skills/factory-init/references/decisions.md"
    text = decisions.read_text()
    assert "max_parallel" in text
    assert "busy_cores" in text and "peak_memory_mb" in text
    assert "other load" in text.lower()
    assert "ci_parallel_tests" in text or "parallel test runner" in text.lower()


def test_doctor_setup_hint(project, capsys):
    assert "setup_hint" not in doctor(capsys)

    (project.root / "uv.lock").write_text("")
    assert doctor(capsys)["setup_hint"] == "uv sync"

    assert main(["doctor", "--json"]) == 0
    compact = json.loads(capsys.readouterr().out)["data"]
    assert compact["setup_hint"] == "uv sync"

    assert main(["doctor"]) == 0
    human = capsys.readouterr().out.splitlines()
    assert "setup: suggest `uv sync`" in human

    (project.root / ".factory").mkdir()
    (project.root / ".factory/config.toml").write_text('schema_version = 1\n[workspace]\nsetup = "make setup"\n')
    assert "setup_hint" not in doctor(capsys)
    assert main(["doctor", "--json"]) == 0
    assert "setup_hint" not in json.loads(capsys.readouterr().out)["data"]
    assert main(["doctor"]) == 0
    assert not any(line.startswith("setup: suggest ") for line in capsys.readouterr().out.splitlines())


def test_doctor_warns_trust_and_permissions_only_for_configured_agents(project, monkeypatch, capsys):
    from swfactory.app.init import trust

    home = Path.home()

    monkeypatch.setattr(trust, "which", lambda name: f"/usr/bin/{name}")
    (home / ".claude.json").write_text("{}")
    (home / ".codex").mkdir()
    (home / ".codex/config.toml").write_text("")
    (home / ".gemini/antigravity-cli").mkdir(parents=True)
    (home / ".gemini/antigravity-cli/settings.json").write_text("{}")
    (project.root / ".claude").mkdir()
    (project.root / ".claude/settings.json").write_text('{"permissions": {"defaultMode": "bypassPermissions"}}')

    unconfigured = doctor(capsys)
    assert set(unconfigured["trust"]) == {"claude", "codex", "grok"}
    assert "antigravity" in unconfigured["permissions"]
    assert any("claude does not trust" in w for w in unconfigured["warnings"])
    assert any("skips permission prompts" in w for w in unconfigured["warnings"])

    (project.root / ".factory").mkdir()
    (project.root / ".factory/config.toml").write_text(
        'schema_version = 1\n[agents]\nlead = "antigravity"\nreviewer = ""\n'
    )
    antigravity_only = doctor(capsys)
    assert antigravity_only["trust"] == {}
    assert "antigravity" in antigravity_only["permissions"]
    assert not any("claude" in w or "codex" in w for w in antigravity_only["warnings"])
    assert not any("skips permission prompts" in w for w in antigravity_only["warnings"])

    (project.root / ".factory/config.toml").write_text(
        'schema_version = 1\n[agents]\nlead = "antigravity"\nreviewer = "claude"\n'
    )
    with_claude_reviewer = doctor(capsys)
    assert set(with_claude_reviewer["trust"]) == {"claude"}
    assert any("claude does not trust" in w for w in with_claude_reviewer["warnings"])
    assert any("skips permission prompts" in w for w in with_claude_reviewer["warnings"])


def test_doctor_reads_config_and_datastore_warning_once(project, monkeypatch):
    from swfactory.app.init import init
    from swfactory.app.init import warnings as init_warnings
    from swfactory.store import config

    _verify_config(project.root, '[agents]\nlead = "claude"\n[checks]\ntest = "pytest"\n')
    (project.root / "compose.yaml").write_text("services:\n  db:\n    image: postgres:18\n")
    config_calls = 0
    real_load = config.load_config

    def counted_load(path):
        nonlocal config_calls
        config_calls += 1
        return real_load(path)

    datastore_calls = 0
    real_ds = init_warnings.shared_test_environment_warning

    def counted_ds(root):
        nonlocal datastore_calls
        datastore_calls += 1
        return real_ds(root)

    monkeypatch.setattr(config, "load_config", counted_load)
    monkeypatch.setattr(init_warnings, "shared_test_environment_warning", counted_ds)
    init.doctor(project.root, project.root)
    assert config_calls == 1
    assert datastore_calls == 1

