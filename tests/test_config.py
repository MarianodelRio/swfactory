import pytest

from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.store.config import load_config

DEFAULTS = {
    "schema_version": 1,
    "orca": {"min_version": "1.4.244"},
    "terminal": {"open": "auto"},
    "checks": {},
    "review": {"mode": "auto", "max_failed_rounds": 2},
    "git": {"cleanup": True, "code_scanning": "warn", "ci_fix": "once"},
    "workspace": {"copy": []},
    "language": {"artifacts": "en", "person": "en"},
    "board": {"port": 8765},
    "agents": {"lead": "", "reviewer": "", "mcp": "all"},
    "models": {},
    "environments": [],
    "approvals": {"categories": {}},
    "docs": {"adr": {}},
    "verify": {"exclusive": False, "timeout_minutes": 30, "ci_checks": "defer", "after_update": "local"},
    "pilot": {"max_running": 2},
}


def write(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def invalid(path):
    with pytest.raises(FactoryError) as info:
        load_config(path)
    assert info.value.code == "config_invalid"
    assert info.value.exit_code == EXIT_PRECONDITION
    return info.value.message


def test_missing_file_returns_defaults(tmp_path):
    assert load_config(tmp_path / "config.toml") == DEFAULTS


def test_empty_file_returns_defaults(tmp_path):
    assert load_config(write(tmp_path, "")) == DEFAULTS


def test_partial_section_is_merged_with_defaults(tmp_path):
    cfg = load_config(write(tmp_path, '[review]\nquality = "always"\n'))
    assert cfg["review"] == {"mode": "always", "quality": "always", "max_failed_rounds": 2}
    assert cfg["git"] == {"cleanup": True, "code_scanning": "warn", "ci_fix": "once"}


def test_full_valid_config(tmp_path):
    text = """
schema_version = 1

[orca]
min_version = "1.5.0"

[checks]
test = "pytest"
lint = "ruff check ."
typecheck = "mypy src"

[review]
mode = "never"
max_rounds = 3

[git]
cleanup = false

[language]
artifacts = "es"
"""
    cfg = load_config(write(tmp_path, text))
    assert cfg == {
        "schema_version": 1,
        "orca": {"min_version": "1.5.0"},
        "terminal": {"open": "auto"},
        "checks": {name: {"command": cmd, "cwd": ""} for name, cmd in
                   (("test", "pytest"), ("lint", "ruff check ."), ("typecheck", "mypy src"))},
        "review": {"mode": "never", "max_rounds": 3},
        "git": {"cleanup": False, "code_scanning": "warn", "ci_fix": "once"},
        "workspace": {"copy": []},
        "language": {"artifacts": "es", "person": "es"},
        "board": {"port": 8765},
        "agents": {"lead": "", "reviewer": "", "mcp": "all"},
        "models": {},
        "environments": [],
        "approvals": {"categories": {}},
        "docs": {"adr": {}},
        "verify": {"exclusive": False, "timeout_minutes": 30, "ci_checks": "defer", "after_update": "local"},
        "pilot": {"max_running": 2},
    }


@pytest.mark.parametrize("value", ["auto", "always", "never"])
def test_review_values_accepted(tmp_path, value):
    assert load_config(write(tmp_path, f'[review]\nmode = "{value}"\n'))["review"]["mode"] == value


@pytest.mark.parametrize(("text", "mode"), [
    ('quality = "always"\nconformance = "never"', "always"),
    ('quality = "never"\nconformance = "always"', "always"),
    ('quality = "never"\nconformance = "never"', "never"),
    ('quality = "never"', "auto"),
    ('quality = "never"\nconformance = "auto"', "auto"),
    ('mode = "never"\nquality = "always"', "never"),  # the new key wins
])
def test_old_review_keys_are_read_as_one_mode(tmp_path, text, mode):
    assert load_config(write(tmp_path, f"[review]\n{text}\n"))["review"]["mode"] == mode


def test_unknown_sections_and_keys_are_kept(tmp_path):
    text = '[templates]\n"a.md" = "abc123"\n\n[review]\nextra = 5\n'
    cfg = load_config(write(tmp_path, text))
    assert cfg["templates"] == {"a.md": "abc123"}
    assert cfg["review"]["extra"] == 5


@pytest.mark.parametrize("key", ["mode", "quality", "conformance"])
def test_invalid_review_value(tmp_path, key):
    message = invalid(write(tmp_path, f'[review]\n{key} = "sometimes"\n'))
    assert f"review.{key}" in message
    assert "sometimes" in message
    assert "auto, always, never" in message


@pytest.mark.parametrize("value", ["0", "-1", '"2"', "1.5", "true"])
@pytest.mark.parametrize("key", ["max_rounds", "max_failed_rounds"])
def test_invalid_review_round_limit(tmp_path, value, key):
    message = invalid(write(tmp_path, f"[review]\n{key} = {value}\n"))
    assert f"review.{key}" in message


def test_invalid_check_command(tmp_path):
    message = invalid(write(tmp_path, "[checks]\ntest = 1\n"))
    assert "checks.test" in message


def test_ci_checks_settings_are_read(tmp_path):
    config = load_config(write(tmp_path, '[checks]\ntest = { command = "make test", ci = true }\n'
                                         'lint = { command = "make lint", ci = false }\n'
                                         '[verify]\nci_checks = "local"\n'))
    assert config["checks"]["test"]["ci"] is True and "ci" not in config["checks"]["lint"]
    assert config["verify"]["ci_checks"] == "local"


@pytest.mark.parametrize("text, key", [('[checks]\ntest = { command = "t", ci = "yes" }\n', "checks.test.ci"),
                                       ('[verify]\nci_checks = "skip"\n', "verify.ci_checks"),
                                       ('[verify]\nafter_update = "skip"\n', "verify.after_update")])
def test_ci_checks_settings_are_validated(tmp_path, text, key):
    assert key in invalid(write(tmp_path, text))


def test_after_update_setting_is_read(tmp_path):
    cfg = load_config(write(tmp_path, '[verify]\nafter_update = "ci"\n'))
    assert cfg["verify"]["after_update"] == "ci"


def test_invalid_min_version(tmp_path):
    message = invalid(write(tmp_path, "[orca]\nmin_version = 1.4\n"))
    assert "orca.min_version" in message


@pytest.mark.parametrize("value", ["2", "0", '"1"'])
def test_unknown_schema_version(tmp_path, value):
    message = invalid(write(tmp_path, f"schema_version = {value}\n"))
    assert "schema_version" in message


def test_known_section_not_a_table(tmp_path):
    message = invalid(write(tmp_path, 'review = "always"\n'))
    assert "review" in message


def test_invalid_toml(tmp_path):
    path = write(tmp_path, "[review\n")
    message = invalid(path)
    assert str(path) in message


@pytest.mark.parametrize("text", ["[board]\nport = 0\n", "[board]\nport = \"8765\"\n"])
def test_board_values_are_validated(tmp_path, text):
    assert "board." in invalid(write(tmp_path, text))


def test_invalid_cleanup(tmp_path):
    for bad in ('"sometimes"', '"ask"', '"always"', '"never"', "1"):
        assert "git.cleanup" in invalid(write(tmp_path, f"[git]\ncleanup = {bad}\n"))


def test_code_scanning_defaults_to_warn_and_takes_off_warn_block(tmp_path):
    assert load_config(write(tmp_path, ""))["git"]["code_scanning"] == "warn"
    for mode in ("off", "warn", "block"):
        assert load_config(write(tmp_path, f'[git]\ncode_scanning = "{mode}"\n'))["git"]["code_scanning"] == mode
    assert "git.code_scanning" in invalid(write(tmp_path, '[git]\ncode_scanning = "strict"\n'))
    assert "git.code_scanning" in invalid(write(tmp_path, '[git]\ncode_scanning = true\n'))


def test_default_agents(tmp_path):
    cfg = load_config(write(tmp_path, '[agents]\nlead = "codex"\nlead_model = "sol 6.1"\n'))
    assert (cfg["agents"]["lead"], cfg["agents"]["lead_model"], cfg["agents"]["reviewer"],
            cfg["agents"]["mcp"]) == ("codex", "sol 6.1", "", "all")
    assert "agents.reviewer" in invalid(write(tmp_path, '[agents]\nreviewer = "gemini"\n'))
    assert "agents.lead_model" in invalid(write(tmp_path, '[agents]\nlead_model = 5\n'))


@pytest.mark.parametrize("toml,expected", [
    ('[agents]\nmcp = "all"\n', "all"),
    ('[agents]\nmcp = "none"\n', "none"),
    ('[agents]\nmcp = ["context7", "github"]\n', ["context7", "github"]),
    ('[agents]\nmcp = []\n', []),
])
def test_agents_mcp_valid(tmp_path, toml, expected):
    assert load_config(write(tmp_path, toml))["agents"]["mcp"] == expected


@pytest.mark.parametrize("toml", [
    '[agents]\nmcp = "some"\n',
    '[agents]\nmcp = ""\n',
    '[agents]\nmcp = 5\n',
    '[agents]\nmcp = true\n',
    '[agents]\nmcp = ["context7", ""]\n',
    '[agents]\nmcp = ["  "]\n',
    '[agents]\nmcp = [123]\n',
])
def test_agents_mcp_invalid(tmp_path, toml):
    assert "agents.mcp" in invalid(write(tmp_path, toml))


# --- environments ------------------------------------------------------------------------------


def test_environments_default_to_none(tmp_path):
    assert load_config(tmp_path / "config.toml")["environments"] == []


def test_check_type_is_defined_in_verification_and_reexported():
    from swfactory.domain import verification
    from swfactory.store import config

    assert verification.Check is config.Check


def test_environments_parsed_with_their_commands(tmp_path):
    cfg = load_config(write(tmp_path, """
[[environments]]
name = "local"
tier = "development"
isolated_from_production = true
deploy_check = "docker compose ps --format json"
start_command = "make local"

[[environments]]
name = "production"
tier = "production"
isolated_from_production = true
deploy_check = "ssh vps 'systemctl is-active myapp'"
"""))
    local, production = cfg["environments"]
    assert local["name"] == "local" and local["start_command"] == "make local"
    assert production["tier"] == "production"


def test_environment_name_is_required(tmp_path):
    message = invalid(write(tmp_path, '[[environments]]\ntier = "production"\n'))
    assert "environments entry needs a non-empty string name" in message


def test_environment_name_must_be_unique(tmp_path):
    text = '[[environments]]\nname = "prod"\n[[environments]]\nname = "prod"\n'
    assert "prod" in invalid(write(tmp_path, text))


def test_environment_tier_is_validated(tmp_path):
    message = invalid(write(tmp_path, '[[environments]]\nname = "x"\ntier = "canary"\n'))
    assert "environments[x].tier" in message


@pytest.mark.parametrize("flag", ["isolated_from_production", "agent_may_act_freely"])
def test_environment_flags_must_be_boolean(tmp_path, flag):
    message = invalid(write(tmp_path, f'[[environments]]\nname = "x"\n{flag} = "yes"\n'))
    assert f"environments[x].{flag}" in message


def test_environment_commands_must_be_strings(tmp_path):
    message = invalid(write(tmp_path, '[[environments]]\nname = "x"\ndeploy_check = 5\n'))
    assert "environments[x].deploy_check" in message


@pytest.mark.parametrize("command", [
    "make deploy SHA={sha}",
    "make deploy TAG={tag}",
    "./deploy.sh --ref {ref} --sha {sha} --tag {tag}",
    "make deploy ENV=${ENV} SHA={sha}",  # shell variables are not placeholders
    "find . -name x -exec rm {} ;",
])
def test_environment_deploy_command_accepts_sha_and_ref(tmp_path, command):
    from swfactory.store.config import validate_deploy_commands

    cfg = load_config(write(tmp_path, f'[[environments]]\nname = "x"\ndeploy_command = "{command}"\n'))
    validate_deploy_commands(cfg["environments"])
    assert cfg["environments"][0]["deploy_command"] == command


def test_environment_deploy_command_must_be_a_string(tmp_path):
    from swfactory.store.config import validate_deploy_commands

    cfg = load_config(write(tmp_path, '[[environments]]\nname = "x"\ndeploy_command = ["make"]\n'))
    with pytest.raises(FactoryError) as exc:
        validate_deploy_commands(cfg["environments"])
    assert "environments[x].deploy_command" in exc.value.message


@pytest.mark.parametrize("placeholder", ["{shaa}", "{environment}", "{SHA}", "{ sha }", "{short-sha}"])
def test_environment_deploy_command_rejects_unknown_placeholders(tmp_path, placeholder):
    from swfactory.store.config import DEPLOY_COMMAND_PLACEHOLDERS, validate_deploy_commands

    text = f'[[environments]]\nname = "x"\ndeploy_command = "make deploy {placeholder}"\n'
    cfg = load_config(write(tmp_path, text))
    with pytest.raises(FactoryError) as exc:
        validate_deploy_commands(cfg["environments"])
    message = exc.value.message
    assert "environments[x].deploy_command" in message
    assert placeholder in message and all(p in message for p in DEPLOY_COMMAND_PLACEHOLDERS)


def test_fill_deploy_command_replaces_known_placeholders():
    from swfactory.store.config import fill_deploy_command

    assert fill_deploy_command("make deploy TAG={tag} SHA={sha} REF={ref}", "abc", "main", "v1.4.0") == (
        "make deploy TAG=v1.4.0 SHA=abc REF=main"
    )


# --- approval categories -----------------------------------------------------------------------


def test_approval_categories_default_to_none(tmp_path):
    assert load_config(tmp_path / "config.toml")["approvals"]["categories"] == {}


def test_approval_category_parsed(tmp_path):
    cfg = load_config(write(tmp_path, """
[approvals.categories.schema_migrations]
description = "Destructive or access-control migrations"
paths = ["migrations/**", "db/migrate/**"]
content_patterns = ["(?i)\\\\bDROP\\\\s+(TABLE|COLUMN)\\\\b"]
"""))
    category = cfg["approvals"]["categories"]["schema_migrations"]
    assert category["paths"] == ["migrations/**", "db/migrate/**"]
    assert category["content_patterns"]


def test_approval_category_needs_paths(tmp_path):
    message = invalid(write(tmp_path, '[approvals.categories.x]\ndescription = "no paths"\n'))
    assert "approvals.categories.x.paths" in message


def test_approval_category_content_pattern_must_be_valid_regex(tmp_path):
    message = invalid(write(tmp_path, '[approvals.categories.x]\npaths = ["a/**"]\ncontent_patterns = ["(unclosed"]\n'))
    assert "approvals.categories.x.content_patterns" in message


# --- ADR config ----------------------------------------------------------------------------------


def test_adr_config_defaults_to_none(tmp_path):
    assert load_config(tmp_path / "config.toml")["docs"]["adr"] == {}


def test_adr_config_parsed(tmp_path):
    cfg = load_config(write(tmp_path, """
[docs.adr]
dir = "docs/arquitectura/adr"
filename_regex = "^ADR-(\\\\d{3})-.+\\\\.md$"
superseded_marker = "\\\\*\\\\*Estado:\\\\*\\\\*\\\\s*(superseded|histórico)"
"""))
    assert cfg["docs"]["adr"]["dir"] == "docs/arquitectura/adr"


def test_adr_dir_must_be_relative(tmp_path):
    message = invalid(write(tmp_path, '[docs.adr]\ndir = "/etc/adr"\n'))
    assert "docs.adr.dir" in message


@pytest.mark.parametrize("bad", [r"..\x", r"\x", r"C:\x", "/etc/x", ""])
def test_memory_and_adr_paths_reject_traversal_and_absolute_paths(tmp_path, bad):
    assert "memory.paths" in invalid(write(tmp_path, f'[memory]\npaths = [{bad!r}]\n'))
    assert "memory.behavior_paths" in invalid(write(tmp_path, f'[memory]\nbehavior_paths = [{bad!r}]\n'))
    assert "docs.adr.dir" in invalid(write(tmp_path, f'[docs.adr]\ndir = {bad!r}\n'))


def test_adr_filename_regex_must_be_valid(tmp_path):
    message = invalid(write(tmp_path, '[docs.adr]\nfilename_regex = "(unclosed"\n'))
    assert "docs.adr.filename_regex" in message


def test_check_cwd_table_and_string_forms_are_normalized(tmp_path):
    config = load_config(write(tmp_path, '[checks]\ntest = "pytest"\n'
                                         'lint = { command = "ruff check .", cwd = "apps/backend" }\n'
                                         'build = { command = "make" }\n'))
    assert config["checks"] == {"test": {"command": "pytest", "cwd": ""},
                                "lint": {"command": "ruff check .", "cwd": "apps/backend"},
                                "build": {"command": "make", "cwd": ""}}


@pytest.mark.parametrize(("check", "expected"), [
    ('{ command = "x", cwd = "../x" }', "checks.lint.cwd"),
    ('{ command = "x", cwd = "a/../../x" }', "checks.lint.cwd"),
    ('{ command = "x", cwd = "/tmp" }', "checks.lint.cwd"),
    ('{ command = "x", cwd = "C:\\\\x" }', "checks.lint.cwd"),
    ('{ command = "x", cwd = "" }', "checks.lint.cwd"),
    ('{ command = "x", cwd = 1 }', "checks.lint.cwd"),
    ('{ command = "x", shell = true }', "'shell'"),
    ('{ command = "" }', "checks.lint.command"),
    ('{ cwd = "a" }', "checks.lint.command"),
])
def test_check_cwd_invalid_forms(tmp_path, check, expected):
    assert expected in invalid(write(tmp_path, f"[checks]\nlint = {check}\n"))


# --- [verify] --------------------------------------------------------------------------------------


def test_verify_options_default_to_off(tmp_path):
    assert load_config(tmp_path / "config.toml")["verify"] == {"exclusive": False, "timeout_minutes": 30,
                                                               "ci_checks": "defer", "after_update": "local"}


@pytest.mark.parametrize("ready, expected", [
    ('"make db-ready"', {"command": "make db-ready", "cwd": ""}),
    ('{ command = "make db-ready", cwd = "infra" }', {"command": "make db-ready", "cwd": "infra"}),
])
def test_verify_ready_is_written_like_a_check(tmp_path, ready, expected):
    cfg = load_config(write(tmp_path, f"[verify]\nexclusive = true\nready = {ready}\n"))
    assert cfg["verify"] == {"exclusive": True, "timeout_minutes": 30, "ci_checks": "defer",
                             "after_update": "local", "ready": expected}


@pytest.mark.parametrize("line, key", [
    ('exclusive = "yes"', "verify.exclusive"),
    ("exclusive = 1", "verify.exclusive"),
    ("ready = 3", "verify.ready"),
    ('ready = ""', "verify.ready"),
    ('ready = "  "', "verify.ready"),
    ('ready = { cwd = "x" }', "verify.ready.command"),
    ('ready = { command = "make", cwd = "../x" }', "verify.ready.cwd"),
    ('ready = { command = "make", timeout = 3 }', "verify.ready"),
])
def test_invalid_verify_options(tmp_path, line, key):
    assert key in invalid(write(tmp_path, f"[verify]\n{line}\n"))


def test_timeout_minutes_is_read_from_verify_and_from_a_check(tmp_path):
    cfg = load_config(write(tmp_path, '[verify]\ntimeout_minutes = 5\n[checks]\nlint = "ruff"\n'
                                      'test = { command = "pytest", timeout_minutes = 60 }\n'))
    assert cfg["verify"]["timeout_minutes"] == 5
    assert cfg["checks"] == {"lint": {"command": "ruff", "cwd": ""},
                             "test": {"command": "pytest", "cwd": "", "timeout_minutes": 60}}


@pytest.mark.parametrize("value", ["0", "-1", "1.5", '"30"', "true"])
@pytest.mark.parametrize(("text", "key"), [
    ("[verify]\ntimeout_minutes = {}\n", "verify.timeout_minutes"),
    ('[checks]\nlint = {{ command = "x", timeout_minutes = {} }}\n', "checks.lint.timeout_minutes"),
])
def test_invalid_timeout_minutes(tmp_path, text, key, value):
    assert key in invalid(write(tmp_path, text.format(value)))


def test_review_instructions_are_repository_paths(tmp_path):
    text = '[review]\ninstructions = ["docs/review.md", "AGENTS.md"]\n'
    assert load_config(write(tmp_path, text))["review"]["instructions"] == ["docs/review.md", "AGENTS.md"]
    assert "instructions" not in load_config(write(tmp_path, ""))["review"]


@pytest.mark.parametrize("value", ['"docs/review.md"', '["/etc/review.md"]', '["../review.md"]', '[""]',
                                   '["C:/review.md"]', "[1]"])
def test_review_instructions_outside_the_repository_are_refused(tmp_path, value):
    with pytest.raises(FactoryError, match="review.instructions"):
        load_config(write(tmp_path, f"[review]\ninstructions = {value}\n"))


def test_the_older_max_rounds_name_is_still_the_limit(tmp_path):
    from swfactory.domain import review_policy

    assert load_config(write(tmp_path, ""))["review"]["max_failed_rounds"] == 2
    old = load_config(write(tmp_path, "[review]\nmax_rounds = 5\n"))
    assert "max_failed_rounds" not in old["review"] and review_policy.limit(old) == 5
    both = load_config(write(tmp_path, "[review]\nmax_rounds = 5\nmax_failed_rounds = 3\n"))
    assert review_policy.limit(both) == 3


def test_check_quick_is_read_and_validated(tmp_path):
    text = '[checks]\ntest = { command = "make test", quick = "make test-affected", cwd = "app", ci = true }\n'
    cfg = load_config(write(tmp_path, text))
    assert cfg["checks"]["test"] == {
        "command": "make test",
        "quick": "make test-affected",
        "cwd": "app",
        "ci": True,
    }
    for bad in ('""', '"   "', "1", "true"):
        assert "checks.test.quick" in invalid(write(tmp_path, f'[checks]\ntest = {{ command = "t", quick = {bad} }}\n'))
    assert "verify.ready" in invalid(write(tmp_path, '[verify]\nready = { command = "r", quick = "q" }\n'))


def test_check_slot_is_read_and_validated(tmp_path):
    text = '[checks]\nlint = { command = "ruff", slot = false }\ntest = { command = "pytest", slot = true }\n'
    cfg = load_config(write(tmp_path, text))
    assert cfg["checks"]["lint"] == {"command": "ruff", "cwd": "", "slot": False}
    assert cfg["checks"]["test"] == {"command": "pytest", "cwd": ""}
    for bad in ('"no"', "0", "1"):
        assert "checks.lint.slot" in invalid(write(tmp_path, f'[checks]\nlint = {{ command = "r", slot = {bad} }}\n'))
    assert "verify.ready" in invalid(write(tmp_path, '[verify]\nready = { command = "r", slot = false }\n'))


def test_pilot_max_running_is_read_and_validated(tmp_path):
    assert load_config(write(tmp_path, "[pilot]\nmax_running = 4\n"))["pilot"]["max_running"] == 4
    for bad in ("0", "-1", "11", '"2"', "true", "2.5"):
        assert "pilot.max_running" in invalid(write(tmp_path, f"[pilot]\nmax_running = {bad}\n"))


def test_task_config_reads_file_once_per_context(tmp_path, monkeypatch):
    from swfactory.app import task_context
    from swfactory.store import config
    from swfactory.store.state import TaskStore

    cfg_path = tmp_path / ".factory" / "config.toml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text("[pilot]\nmax_running = 2\n", encoding="utf-8")
    calls = 0
    real_load = config.load_config

    def counted_load(path):
        nonlocal calls
        calls += 1
        return real_load(path)

    monkeypatch.setattr(config, "load_config", counted_load)

    ctx = task_context.Context(tmp_path, TaskStore(tmp_path / ".factory" / "state"))
    first = task_context.task_config(ctx)
    second = task_context.task_config(ctx)
    assert first is second
    assert first["pilot"]["max_running"] == 2
    assert calls == 1

    cfg_path.write_text("[pilot]\nmax_running = 5\n", encoding="utf-8")
    assert task_context.task_config(ctx)["pilot"]["max_running"] == 2
    assert calls == 1

    fresh = task_context.Context(tmp_path, TaskStore(tmp_path / ".factory" / "state"))
    assert task_context.task_config(fresh)["pilot"]["max_running"] == 5
    assert calls == 2
