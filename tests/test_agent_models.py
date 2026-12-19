"""Models per provider and role (`[models.<provider>]`): launch and reviews take them from the
config only, `task show` hands the advisor and worker to the lead, and `init` moves the old keys."""

import json
import tomllib
from importlib import resources

import pytest
from conftest import TASK
from review_support import commit_work, deliver_review, prove
from test_claim_launch import launched_run
from test_models import claimed as claimed  # noqa: F401
from test_models import home as home  # noqa: F401

from swfactory import board, tasks
from swfactory.cli import UsageError, build_parser, main
from swfactory.config import load_config
from swfactory.state import TaskStore

MODELS = """
[agents]
lead = "claude"
reviewer = "codex"

[models.claude]
lead = "sonnet 5.5"
lead_effort = ""
reviewer = "opus 5"
reviewer_effort = "high"
advisor = "opus 5.5"
advisor_effort = "high"
worker = "sonnet 5.5"

[models.codex]
reviewer = "sol 6.1"
"""


def cli(capsys, *argv):
    code = main([*argv, "--json"])
    return code, json.loads(capsys.readouterr().out)


def configure(root, text):
    (root / ".factory/config.toml").write_text(text)


def flag(call, name):
    return call[call.index(name) + 1] if name in call else None


def test_config_validates_models_per_provider(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(MODELS)
    cfg = load_config(path)
    assert cfg["models"]["claude"]["advisor"] == "opus 5.5"
    assert cfg["models"]["codex"]["reviewer"] == "sol 6.1"
    for bad in ('[models.gemini]\nlead = "x"\n', "[models.claude]\nlead = 5\n",
                "[models.claude]\nworker_effort = true\n", '[models]\nclaude = "sonnet"\n'):
        path.write_text(bad)
        with pytest.raises(tasks.FactoryError) as exc:
            load_config(path)
        assert exc.value.code == "config_invalid"


def test_old_keys_are_read_as_the_models_of_their_agent(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[agents]\nlead = "claude"\nlead_model = "sonnet 5.5"\nlead_effort = "low"\n'
                    'reviewer = "codex"\nreviewer_model = "sol 6.1"\n')
    cfg = load_config(path)
    assert cfg["models"] == {"claude": {"lead": "sonnet 5.5", "lead_effort": "low"}, "codex": {"reviewer": "sol 6.1"}}
    path.write_text('[agents]\nlead = "claude"\nlead_model = "sonnet"\n[models.claude]\nlead = "opus"\n')
    assert load_config(path)["models"]["claude"]["lead"] == "opus"  # the new key wins
    path.write_text('[agents]\nlead_model = "sonnet"\n')
    assert load_config(path)["models"] == {}  # no agent next to it: no provider to give it to


def test_launch_takes_each_providers_models(claimed, fake_orca, capsys):  # noqa: F811
    configure(claimed.root, MODELS)
    code, out = cli(capsys, "task", "launch", TASK)
    assert code == 0, out
    run = launched_run(TaskStore(claimed.root / ".factory/state"), fake_orca)
    assert (run["provider"], run["model"], run["effort"]) == ("claude", "sonnet", None)
    attempt = TaskStore(claimed.root / ".factory/state").read_task(TASK)["attempts"][-1]
    assert (attempt["reviewer"], attempt["reviewer_model"], attempt["reviewer_effort"]) == ("codex", "sol-6.1", None)


def test_another_provider_takes_its_own_models_and_reviews_itself_by_default(claimed, fake_orca, capsys):  # noqa: F811
    configure(claimed.root, '[agents]\nlead = "claude"\n[models.codex]\nlead = "sol 6.1"\nreviewer = "sol 6.1"\n')
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "codex")
    assert code == 0, out
    assert (out["data"]["model"], out["data"]["reviewer"], out["data"]["reviewer_model"]) == \
        ("sol-6.1", "codex", "sol-6.1")


def test_an_effort_without_a_model_does_not_stop_a_launch(claimed, fake_orca, capsys):  # noqa: F811
    configure(claimed.root, '[agents]\nlead = "claude"\n[models.claude]\nlead_effort = "high"\n')
    code, out = cli(capsys, "task", "launch", TASK)
    assert code == 0, out
    assert launched_run(TaskStore(claimed.root / ".factory/state"), fake_orca)["effort"] is None
    assert any("lead_effort" in w for w in out["warnings"])


def test_both_review_types_use_the_reviewer_models(claimed, fake_orca, capsys, tmp_path):  # noqa: F811
    configure(claimed.root, MODELS)
    assert cli(capsys, "task", "launch", TASK)[0] == 0
    commit_work(claimed)
    prove()
    deliver_review(tmp_path)
    capsys.readouterr()
    code, out = cli(capsys, "task", "review", TASK)
    assert code == 0, out
    run = launched_run(TaskStore(claimed.root / ".factory/state"), fake_orca)
    assert (run["provider"], run["role"], run["model"]) == ("codex", "reviewer", "sol-6.1")

@pytest.mark.parametrize("argv", [
    *[["task", "launch", TASK, name, "x"] for name in
      ("--model", "--effort", "--reviewer-model", "--reviewer-effort")],
    ["task", "review", TASK, "--model", "x"],
    ["idea", "design", "1", "--model", "x"],
])
def test_model_flags_are_gone(argv, capsys):
    with pytest.raises(UsageError, match="unrecognized arguments"):
        build_parser().parse_args(argv)


def test_task_show_hands_the_advisor_and_worker_to_the_lead(claimed, fake_orca, capsys):  # noqa: F811
    configure(claimed.root, MODELS)
    _, out = cli(capsys, "task", "show", TASK)  # not launched yet: the configured lead
    assert out["data"]["models"] == {"advisor": {"model": "opus", "effort": "high"},
                                     "worker": {"model": "sonnet", "effort": None}}
    assert cli(capsys, "task", "launch", TASK, "--agent", "codex")[0] == 0
    _, out = cli(capsys, "task", "show", TASK)
    assert out["data"]["models"] == {"advisor": {"model": None, "effort": None},
                                     "worker": {"model": None, "effort": None}}


def test_a_wrong_model_never_breaks_task_show(claimed, capsys):  # noqa: F811
    configure(claimed.root, '[agents]\nlead = "claude"\n[models.claude]\nadvisor = "opus 9"\n')
    code, out = cli(capsys, "task", "show", TASK)
    assert code == 0, out
    assert out["data"]["models"]["advisor"]["model"] == "opus 9"


def test_init_proposes_and_applies_moving_the_old_keys(project, capsys):  # noqa: F811
    configure(project.root, 'schema_version = 1\n\n[agents]\nlead = "claude"\nlead_model = "sonnet 5.5"  # mine\n'
                            'lead_effort = ""\nreviewer = "codex"\nreviewer_model = "sol 6.1"\n\n'
                            '[models.claude]\nadvisor = "opus 5.5"\n')
    code, out = cli(capsys, "doctor")
    assert code == 0
    assert any("agents.lead_model" in w and "models" in w for w in out["data"]["warnings"])
    code, out = cli(capsys, "init", "--plan")
    assert code == 0, out
    moved = [c for c in out["data"]["config"] if c["action"] == "move"]
    assert {"key": "agents.lead_model", "action": "move", "to": "models.claude.lead", "value": "sonnet 5.5"} in moved
    assert {"agents.lead_effort", "agents.reviewer_model"} <= {c["key"] for c in moved}
    code, out = cli(capsys, "init", "--apply", out["data"]["plan_id"])
    assert code == 0, out
    written = tomllib.loads((project.root / ".factory/config.toml").read_text())
    assert written["agents"] == {"lead": "claude", "reviewer": "codex"}
    assert written["models"] == {"claude": {"advisor": "opus 5.5", "lead": "sonnet 5.5"},
                                 "codex": {"reviewer": "sol 6.1"}}
    _, out = cli(capsys, "doctor")
    assert not any("agents.lead_model" in w for w in out["data"]["warnings"])


def test_init_leaves_an_old_model_with_no_agent_and_says_so(project, capsys):  # noqa: F811
    configure(project.root, 'schema_version = 1\n\n[agents]\nlead_model = "sonnet 5.5"\n')
    _, out = cli(capsys, "init", "--plan")
    assert not [c for c in out["data"]["config"] if c["action"] == "move"]
    assert any("agents.lead_model" in w for w in out["data"]["warnings"])


def test_the_board_asks_only_for_the_providers(project, home, fake_orca):  # noqa: F811
    configure(project.root, MODELS)
    ctx = tasks.Context(project.root, TaskStore(project.root / ".factory/state"))
    providers = board.collect(ctx, home)["providers"]
    assert (providers["agent"], providers["reviewer"]) == ("claude", "codex")
    page = resources.files("swfactory").joinpath("templates/board/board.html").read_text(encoding="utf-8")
    for words in ('providerForm(values, true)', '"f-reviewer", "Reviews"', '"Implements"', "avatar(values[name])"):
        assert words in page
    assert "f-model" not in page and "f-effort" not in page and "values.model" not in page
    data, _ = board.act(board.LAUNCH_TASK, {"task": TASK, "agent": "codex", "reviewer": "claude",
                                                   "model": "ignored"}, ctx)
    assert (data["agent"], data["model"], data["reviewer"], data["reviewer_model"]) == \
        ("codex", None, "claude", "claude-opus-5")


def skill(path):
    return resources.files("swfactory").joinpath(f"templates/skills/{path}").read_text(encoding="utf-8")


def test_the_lead_starts_from_the_brief_and_the_designer_writes_one():
    lead = skill("factory-build/references/lead.md")
    assert "`brief`" in lead and "`design_sections`" in lead and "only if they are not enough" in lead
    assert "Read the design at `design_path`" not in lead
    assert "`brief`" in skill("factory-design/SKILL.md")
    assert "brief:" in resources.files("swfactory").joinpath("templates/design/design.md").read_text(encoding="utf-8")
    assert "`brief`" in resources.files("swfactory").joinpath("templates/roles/designer.md").read_text(encoding="utf-8")


def test_skills_describe_the_advisor_worker_and_the_models_decision():
    lead = skill("factory-build/references/lead.md")
    for words in ("advisor", "models.advisor", "failed twice", "only in `complex` tasks", "trivial"):
        assert words in lead
    assert "before requesting the review" not in lead  # an independent review comes right after (#172)
    assert "models.worker" in skill("factory-swarm/SKILL.md")
    decisions = skill("factory-init/references/decisions.md")
    for words in ("## 7. Providers and models", "swfactory models --json", "[models.<provider>]", "strongest",
                  "mid model", "lightest"):
        assert words in decisions
    assert "--model" not in skill("factory-build/SKILL.md")
