# ruff: noqa: F811  (imported fixtures are used by name as test arguments)
"""#492: `[language] person` and the shared plain-functional-words rule in every launched prompt."""

from __future__ import annotations

import pytest
from conftest import CHANGE, TASK, cli
from test_ci_fix import JOB1_URL
from test_ci_fix import finished as finished  # noqa: F401
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_review_runs import ctx as review_ctx  # noqa: F401
from test_review_runs import reserve
from test_review_runs import working as working  # noqa: F401

from swfactory.app import task_context
from swfactory.app.design import planning
from swfactory.app.improve import run as improve_run
from swfactory.app.init import skills as init_skills
from swfactory.cli.spec import task_context as cli_context
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.store import config, runs
from swfactory.store import pilot as store_pilot
from swfactory.store.state import TaskStore


def _set_language(root, artifacts="en", person=None):
    cfg = root / ".factory" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    existing = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
    lines = [f'[language]\nartifacts = "{artifacts}"']
    if person is not None:
        lines.append(f'person = "{person}"')
    cfg.write_text((existing.rstrip() + "\n" if existing.strip() else "") + "\n".join(lines) + "\n", encoding="utf-8")


def _assert_person_instruction(prompt: str, language_name: str) -> str:
    prefix = f"Write to the person in {language_name}"
    assert prefix in prompt
    assert "plain functional words" in prompt
    for line in prompt.splitlines():
        if prefix in line:
            return line
    raise AssertionError(f"missing instruction line in {prompt!r}")


def test_person_language_defaults_from_artifacts_and_is_validated(tmp_path):
    cfg_path = tmp_path / "config.toml"
    assert config.load_config(cfg_path)["language"] == {"artifacts": "en", "person": "en"}

    cfg_path.write_text('[language]\nartifacts = "es"\n', encoding="utf-8")
    assert config.load_config(cfg_path)["language"] == {"artifacts": "es", "person": "es"}

    cfg_path.write_text('[language]\nartifacts = "en"\nperson = "es"\n', encoding="utf-8")
    assert config.load_config(cfg_path)["language"] == {"artifacts": "en", "person": "es"}

    for bad in ('""', "3", '"es\\nEnglish"'):
        cfg_path.write_text(f"[language]\nperson = {bad}\n", encoding="utf-8")
        with pytest.raises(FactoryError) as caught:
            config.load_config(cfg_path)
        assert caught.value.code == "config_invalid"
        assert caught.value.exit_code == EXIT_PRECONDITION
        assert "language.person" in caught.value.message


def test_lead_launch_tells_the_agent_the_person_language(project, store, fake_orca, capsys):
    _set_language(project.root, artifacts="en", person="es")
    assert cli(capsys, "task", "claim", TASK)[0] == 0
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude", "--reviewer", "codex")
    assert code == 0, out
    run = runs.read(store.root, out["data"]["run"])
    assert run is not None
    _assert_person_instruction(run["prompt"], "Spanish")
    assert run["prompt"].startswith(f"/factory-build {TASK} --reviewer codex")


def test_designer_launches_tell_the_agent_the_person_language(project, store, fake_orca, capsys):
    _set_language(project.root, artifacts="en", person="es")
    assert cli(capsys, "idea", "add", "Sync calendar events")[0] == 0
    code, out = cli(capsys, "idea", "design", "1", "--agent", "claude")
    assert code == 0, out
    idea_run = runs.read(store.root, out["data"]["run"])
    assert idea_run is not None
    _assert_person_instruction(idea_run["prompt"], "Spanish")

    # Fresh designer via request_redesign when the earlier designer left no session_id.
    reg_code, reg_out = cli(capsys, "design", "register", "--slug", "calendar-sync", "--idea", "I-1")
    assert reg_code == 0, reg_out
    registered_change = reg_out["data"]["change"]
    ctx = task_context.Context(project.root, store)
    changed = planning.request_redesign(registered_change, TASK, "Split into two tasks", ctx)[0]
    fresh_prompt = runs.take_prompt(store.root, changed["new_run"]) or ""
    assert _assert_person_instruction(fresh_prompt, "Spanish") == _assert_person_instruction(
        idea_run["prompt"], "Spanish"
    )

    # Fresh designer via request_redesign when no designer run exists for the change.
    (project.root / ".factory/config.toml").write_text(
        '[agents]\nlead = "claude"\n[language]\nartifacts = "en"\nperson = "es"\n',
        encoding="utf-8",
    )
    ctx = task_context.Context(project.root, store)  # a Context reads the config once: a new command sees the edit
    redesign = planning.request_redesign(CHANGE, TASK, "Add timezone validation", ctx)[0]
    redesign_prompt = runs.take_prompt(store.root, redesign["new_run"]) or ""
    assert _assert_person_instruction(redesign_prompt, "Spanish") == _assert_person_instruction(
        idea_run["prompt"], "Spanish"
    )


def test_reviewer_launch_tells_the_agent_the_person_language(review_ctx):
    _set_language(review_ctx.main_checkout, artifacts="en", person="es")
    started = reserve(review_ctx)
    _assert_person_instruction(started["prompt"], "Spanish")
    stored = runs.read(review_ctx.store.root, started["agent_run"])
    assert stored is not None
    _assert_person_instruction(stored["prompt"], "Spanish")


def test_analyst_launch_tells_the_agent_the_person_language(project, store, fake_orca):
    _set_language(project.root, artifacts="en", person="es")
    data, _ = improve_run.start(None, True, "claude", cli_context())
    run = runs.read(store.root, data["run"])
    assert run is not None
    _assert_person_instruction(run["prompt"], "Spanish")
    assert run["prompt"].startswith("/factory-improve --all")


def test_ci_fix_launch_tells_the_agent_the_person_language(finished, fake_gh, fake_orca, capsys):
    _set_language(finished["repo"].root, artifacts="en", person="es")
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "fail", "link": JOB1_URL, "workflow": "CI"}])
    fake_gh.set_job_log("11111", "AssertionError\n")

    assert cli(capsys, "task", "rework", TASK, "--ci")[0] == 0
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude")
    assert code == 0, out
    store = TaskStore(finished["repo"].root / ".factory" / "state")
    run = runs.read(store.root, out["data"]["run"])
    assert run is not None
    _assert_person_instruction(run["prompt"], "Spanish")


def test_pilot_ci_fix_launch_tells_the_agent_the_person_language(finished, fake_gh, fake_orca, tmp_path, capsys):
    import threading

    from swfactory.board import cache as board_cache
    from swfactory.board import collect
    from swfactory.board import jobs as board_jobs
    from swfactory.board import pilot as board_pilot

    repo = finished["repo"]
    _set_language(repo.root, artifacts="en", person="es")
    assert cli(capsys, "task", "publish", TASK)[0] == 0
    fake_gh.set_pr(1, checks=[{"name": "test", "bucket": "fail", "link": JOB1_URL, "workflow": "CI"}])
    fake_gh.set_job_log("11111", "AssertionError\n")

    ctx = task_context.Context(repo.root, TaskStore(repo.root / ".factory" / "state"))
    store_pilot.update(ctx.store.root, lambda s: {**s, "mode": "autopilot"})
    home = tmp_path / "home"
    home.mkdir()
    snapshot = board_cache.Snapshot(lambda: collect.collect(
        task_context.Context(repo.root, TaskStore(repo.root / ".factory" / "state")),
        home, fetch_usage=False,
    ))
    engine = board_pilot.PilotEngine(repo.root, ctx.store.root, snapshot, threading.Lock(), threading.Event(),
                                     board_jobs.Jobs(repo.root, ctx.store.root))
    with store_pilot.engine_lock(ctx.store.root):
        engine.tick()
    snapshot.close()

    record = ctx.store.read_task(TASK)
    assert record is not None
    run = runs.read(ctx.store.root, record["attempts"][-1]["run"])
    assert run is not None
    _assert_person_instruction(run["prompt"], "Spanish")


def test_all_roles_share_the_exact_same_sentence(project, store, fake_orca, capsys):
    _set_language(project.root, artifacts="en", person="es")
    assert cli(capsys, "task", "claim", TASK)[0] == 0
    lead_out = cli(capsys, "task", "launch", TASK, "--agent", "claude", "--reviewer", "codex")[1]
    assert cli(capsys, "idea", "add", "Sync calendar events")[0] == 0
    idea_out = cli(capsys, "idea", "design", "1", "--agent", "claude")[1]
    analyst, _ = improve_run.start(None, True, "claude", cli_context())
    lead_line = _assert_person_instruction(runs.read(store.root, lead_out["data"]["run"])["prompt"], "Spanish")
    idea_line = _assert_person_instruction(runs.read(store.root, idea_out["data"]["run"])["prompt"], "Spanish")
    analyst_line = _assert_person_instruction(runs.read(store.root, analyst["run"])["prompt"], "Spanish")
    assert lead_line == idea_line == analyst_line


def test_factory_init_asks_for_person_language():
    files = init_skills.skill_files()
    decisions = files["factory-init/references/decisions.md"]
    assert "[language] person" in decisions
    assert "[language] artifacts" in decisions
