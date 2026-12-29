"""Choosing models: names as the person says them, Orca's catalog, and the config's defaults."""

import base64
import json
import sqlite3
import sys
import types
from contextlib import closing

import pytest
from conftest import TASK, cli, set_home
from test_claim_launch import launched_run

from swfactory.adapters import orca
from swfactory.app.agents import models
from swfactory.cli.dispatch import main
from swfactory.core.output import FactoryError
from swfactory.store.state import TaskStore

CATALOG = {"version": 3, "entries": [
    {"agent": "claude", "discovered": {"models": [
        {"id": "opus", "label": "Opus 5.5", "isDefault": True, "efforts": [{"value": "low"}, {"value": "high"}]},
        {"id": "claude-opus-5", "label": "Opus 5", "efforts": [{"value": "high"}]},
        {"id": "sonnet", "label": "Sonnet 5.5", "efforts": []},
    ]}},
    {"agent": "codex", "discovered": {"models": [{"id": "sol-6.1", "label": "Sol 6.1", "efforts": []}]}},
]}


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "home"
    (path / ".config/orca").mkdir(parents=True)
    (path / ".config/orca/agent-model-catalog.json").write_text(json.dumps(CATALOG))
    set_home(monkeypatch, path)
    return path


@pytest.mark.parametrize(("agent", "said", "model_id"), [
    ("claude", "opus 5.5", "opus"), ("claude", "Opus 5", "claude-opus-5"), ("claude", "opus", "opus"),
    ("claude", "sonnet-5.5", "sonnet"), ("codex", "sol 6.1", "sol-6.1"),
])
def test_names_as_said_become_ids(home, agent, said, model_id):
    assert models.resolve(agent, said, None, home) == (model_id, [])


def test_unknown_model_and_effort_are_refused_with_the_list(home):
    with pytest.raises(models.FactoryError) as exc:
        models.resolve("claude", "opus 9", None, home)
    assert exc.value.code == "model_unknown"
    assert "opus (Opus 5.5)" in exc.value.details
    with pytest.raises(models.FactoryError) as exc:
        models.resolve("claude", "opus 5.5", "max", home)
    assert (exc.value.code, exc.value.details) == ("effort_unknown", ["low", "high"])


def test_the_catalog_is_also_found_under_appdata(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    assert models.catalog(tmp_path / "home") is None
    folder = tmp_path / "Roaming/orca"
    folder.mkdir(parents=True)
    (folder / "agent-model-catalog.json").write_text(json.dumps(CATALOG))
    found = models.catalog(tmp_path / "home")
    assert found is not None
    assert [m["id"] for m in found["codex"]] == ["sol-6.1"]


def test_without_a_catalog_the_model_is_completed_to_openais_id(tmp_path):
    model, warnings = models.resolve("codex", "sol 6.1", None, tmp_path)
    assert model == "gpt-6.1-sol"
    assert "cannot be read" in warnings[0]


@pytest.mark.parametrize(("said", "model_id"), [
    ("opus 5.5", "claude-opus-5-5"), ("opus-5.5", "claude-opus-5-5"), ("claude-opus-5.5", "claude-opus-5-5"),
    ("Claude Opus 5.5", "claude-opus-5-5"), ("claude-opus-5-5", "claude-opus-5-5"), ("Sonnet 5.5", "claude-sonnet-5-5"),
    ("claude-sonnet-4-5-20250929", "claude-sonnet-4-5-20250929"), ("opus-4-6[1m]", "claude-opus-4-6[1m]"),
    ("claude-nova-7", "claude-nova-7"), ("Opus 4.6 [1m]", "claude-opus-4-6[1m]"),
])
def test_without_a_catalog_a_claude_model_follows_claudes_ids(tmp_path, said, model_id):
    model, warnings = models.resolve("claude", said, None, tmp_path)
    assert model == model_id
    assert "cannot be read" in warnings[0]


@pytest.mark.parametrize(("said", "model_id"), [
    ("Opus", "opus"), ("Sonnet [1m]", "sonnet[1m]"), ("OpusPlan", "opusplan"), ("Best", "best"),
])
def test_without_a_catalog_claude_aliases_are_lowercased(tmp_path, said, model_id):
    assert models.resolve("claude", said, None, tmp_path)[0] == model_id


@pytest.mark.parametrize(("said", "model_id"), [
    ("GPT 6.1 Sol", "gpt-6.1-sol"), ("gpt6.1-sol", "gpt-6.1-sol"), ("gpt-6-1-sol", "gpt-6.1-sol"),
    ("GPT-5.3-Codex-Spark", "gpt-5.3-codex-spark"), ("gpt 6 luna", "gpt-6-luna"), ("gpt-5.4-mini", "gpt-5.4-mini"),
    ("gpt-5-5", "gpt-5.5"), ("GPT 5", "gpt-5"), ("Sol 6.1", "gpt-6.1-sol"), ("6.1 sol", "gpt-6.1-sol"),
    ("astra 6", "gpt-6-astra"), ("Terra 6.1", "gpt-6.1-terra"), ("luna 6", "gpt-6-luna"),
])
def test_without_a_catalog_a_codex_gpt_model_follows_openais_ids(tmp_path, said, model_id):
    model, warnings = models.resolve("codex", said, None, tmp_path)
    assert model == model_id
    assert "cannot be read" in warnings[0]


@pytest.mark.parametrize(("said", "given"), [("o3", "o3"), ("gpt-oss:20b", "gpt-oss:20b"), ("My Model", "My-Model")])
def test_without_a_catalog_other_codex_names_are_passed_as_given(tmp_path, said, given):
    model, warnings = models.resolve("codex", said, None, tmp_path)
    assert model == given
    assert "as given" in warnings[0]


@pytest.mark.parametrize(("said", "given"), [
    ("opus", "opus"), ("sonnet[1m]", "sonnet[1m]"), ("opusplan", "opusplan"),
    ("claude-3-5-sonnet-20241022", "claude-3-5-sonnet-20241022"),
    ("us.anthropic.claude-opus-4-1-20250805-v1:0", "us.anthropic.claude-opus-4-1-20250805-v1:0"),
])
def test_without_a_catalog_other_claude_names_are_passed_as_given(tmp_path, said, given):
    model, warnings = models.resolve("claude", said, None, tmp_path)
    assert model == given
    assert "as given" in warnings[0]


def test_a_catalog_without_the_agent_also_completes_claude_ids(tmp_path):
    path = tmp_path / ".config/orca"
    path.mkdir(parents=True)
    (path / "agent-model-catalog.json").write_text(json.dumps({"entries": [CATALOG["entries"][1]]}))
    model, warnings = models.resolve("claude", "opus 5.5", None, tmp_path)
    assert model == "claude-opus-5-5"
    assert "does not list claude" in warnings[0]


def test_models_command(home, capsys):
    code, out = cli(capsys, "models", "--agent", "codex")
    assert code == 0
    assert out["data"]["agents"] == {"codex": [{"id": "sol-6.1", "label": "Sol 6.1", "default": False,
                                                "efforts": []}]}


@pytest.fixture
def claimed(project, home, capsys):  # noqa: F811
    assert main(["task", "claim", TASK]) == 0
    capsys.readouterr()
    return project


def test_lead_and_reviewer_models_are_recorded_and_used(claimed, fake_orca, capsys, tmp_path):
    from review_support import commit_work, deliver_review, prove


    (claimed.root / ".factory/config.toml").write_text(
        '[models.claude]\nlead = "opus 5.5"\nlead_effort = "high"\n[models.codex]\nreviewer = "sol 6.1"\n')
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude", "--reviewer", "codex")
    assert code == 0, out
    launch = launched_run(TaskStore(claimed.root / ".factory/state"), fake_orca)
    assert (launch["model"], launch["effort"]) == ("opus", "high")
    attempt = TaskStore(claimed.root / ".factory/state").read_task(TASK)["attempts"][-1]
    assert (attempt["model"], attempt["reviewer"], attempt["reviewer_model"]) == ("opus", "codex", "sol-6.1")
    commit_work(claimed)
    prove()
    deliver_review(tmp_path)
    capsys.readouterr()
    code, out = cli(capsys, "task", "review", TASK)
    assert code == 0, out
    review = launched_run(TaskStore(claimed.root / ".factory/state"), fake_orca)
    assert (review["provider"], review["model"]) == ("codex", "sol-6.1")


def test_config_defaults_apply_only_to_their_agent(claimed, fake_orca, capsys):
    config = claimed.root / ".factory/config.toml"
    config.write_text('[agents]\nlead = "claude"\nlead_model = "sonnet 5.5"\nreviewer = "claude"\n')
    code, out = cli(capsys, "task", "launch", TASK)
    assert code == 0, out
    assert (out["data"]["agent"], out["data"]["model"], out["data"]["reviewer"]) == ("claude", "sonnet", "claude")


def test_another_agent_does_not_take_the_configured_model(claimed, fake_orca, capsys):
    (claimed.root / ".factory/config.toml").write_text('[agents]\nlead = "claude"\nlead_model = "sonnet 5.5"\n')
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "codex")
    assert code == 0, out
    assert out["data"]["model"] is None


def test_no_agent_anywhere(claimed, capsys):
    code, out = cli(capsys, "task", "launch", TASK)
    assert (code, out["error"]["code"]) == (2, "agent_missing")


# --- Without Orca there is no catalog to miss ---


def test_without_orca_a_missing_catalog_is_silent(tmp_path):
    assert models.resolve("codex", "sol 6.1", None, tmp_path, orca_used=False) == ("gpt-6.1-sol", [])
    assert models.resolve("claude", "Opus 5.5", None, tmp_path, orca_used=False) == ("claude-opus-5-5", [])
    assert models.resolve("claude", "my model", None, tmp_path, orca_used=False) == ("my-model", [])


def test_without_orca_a_catalog_left_behind_is_not_read(monkeypatch, tmp_path):
    monkeypatch.setattr(models, "read_catalog",
                        lambda home: ({"claude": [{"id": "old", "label": "Old", "efforts": []}]}, []))
    assert models.resolve("claude", "Opus 5.5", None, tmp_path, orca_used=False) == ("claude-opus-5-5", [])
    with pytest.raises(FactoryError):
        models.resolve("claude", "Opus 5.5", None, tmp_path)


def test_a_launch_without_orca_does_not_warn_about_the_catalog(claimed, monkeypatch, tmp_path, capsys):
    (claimed.root / ".factory/config.toml").write_text('[models.claude]\nlead = "opus 9.9"\n')
    (tmp_path / "home" / ".config/orca/agent-model-catalog.json").unlink()
    monkeypatch.setenv("SWFACTORY_ORCA", str(tmp_path / "no-orca"))
    orca.reset_ready()  # the claim above found Orca running
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude", "--reviewer", "codex")
    assert code == 0, out
    assert out["warnings"] == [] and not any("catalog" in w for w in out["data"].get("warnings", []))


def test_a_launch_in_orca_still_warns_about_the_catalog(claimed, tmp_path, capsys):
    (claimed.root / ".factory/config.toml").write_text('[models.claude]\nlead = "opus 9.9"\n')
    (tmp_path / "home" / ".config/orca/agent-model-catalog.json").unlink()
    code, out = cli(capsys, "task", "launch", TASK, "--agent", "claude", "--reviewer", "codex")
    assert code == 0, out
    assert any("catalog cannot be read" in w for w in out["warnings"])


def catalog_db(home, *values):
    path = home / ".config/orca/agent-model-catalog.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE rows(key TEXT PRIMARY KEY, seq INTEGER NOT NULL, value TEXT NOT NULL)")
        db.executemany("INSERT INTO rows VALUES (?, ?, ?)", [(str(i), i, v) for i, v in values])


def claude_entry(model_id):
    return json.dumps({"agent": "claude", "discovered": {"models": [
        {"id": model_id, "label": "Opus 5.5", "resolvedModel": "claude-opus-5-5", "efforts": [{"value": "low"}]}]}})


def test_the_catalog_of_a_recent_orca_is_a_database(home):
    # The newest entry of an agent wins, whatever the order of the rows; a row that is not an entry is skipped.
    catalog_db(home, (9, claude_entry("claude-opus-5-5")), (2, claude_entry("opus")), (10, "not json"))
    found = models.catalog(home)
    assert found is not None and [m["id"] for m in found["claude"]] == ["claude-opus-5-5"]
    assert "codex" not in found  # the older JSON file is not read when there is a database
    with pytest.raises(FactoryError) as exc:
        models.resolve("claude", "opus 5.5", "max", home)
    assert exc.value.code == "effort_unknown"


def test_a_database_that_cannot_be_read_falls_back_to_the_file(home):
    (home / ".config/orca/agent-model-catalog.db").write_text("not a database, and long enough to be read as one" * 9)
    found = models.catalog(home)
    assert found is not None and [m["id"] for m in found["codex"]] == ["sol-6.1"]


@pytest.mark.parametrize(("listed", "said", "model_id"), [
    ("claude-opus-5-5", "opus", "opus"), ("claude-opus-5-5", "Sonnet", "sonnet"),
    ("claude-opus-5-5", "opus 5.5", "claude-opus-5-5"), ("opus", "claude-opus-5-5", "opus"),
])
def test_claude_aliases_and_full_ids_work_with_either_listing(home, listed, said, model_id):
    catalog_db(home, (1, claude_entry(listed)))
    assert models.resolve("claude", said, None, home) == (model_id, [])


def test_antigravity_catalog_filters_gemini_and_accepts_long_ids(home):
    entry = json.dumps({"agent": "antigravity", "discovered": {"models": [
        {"id": "gemini-4-neon", "label": "Gemini 4 Neon", "efforts": [{"value": "low"}, {"value": "medium"}]},
        {"id": "gemini-4-carbon", "label": "Gemini 4 Carbon", "efforts": [{"value": "high"}]},
        {"id": "claude-opus-4-6", "label": "Claude Opus 4.6", "efforts": []},
    ]}})
    catalog_db(home, (1, entry))
    listed = models.catalog(home)["antigravity"]
    assert [m["id"] for m in listed] == ["gemini-4-neon", "gemini-4-carbon"]
    assert models.resolve("antigravity", "gemini-4-neon-medium", None, home) == ("gemini-4-neon-medium", [])
    with pytest.raises(FactoryError) as exc:
        models.resolve("antigravity", "gemini-4-neon-medium", "low", home)
    assert exc.value.code == "effort_conflict"
    assert models.resolve("antigravity", "gemini-4-neon-medium", "medium", home) == ("gemini-4-neon-medium", [])
    with pytest.raises(FactoryError) as exc:
        models.resolve("antigravity", "claude-opus-4-6", None, home)
    assert exc.value.code == "model_unknown"


@pytest.mark.parametrize(("said", "model_id"), [
    ("Gemini 4 Neon", "gemini-4-neon"),
    ("neon 4", "gemini-4-neon"),
    ("Gemini 4.1 Neon", "gemini-4.1-neon"),
    ("4 neon", "gemini-4-neon"),
    ("Gemini 4 Carbon", "gemini-4-carbon"),
    ("4 hydrogen", "gemini-4-hydrogen"),
])
def test_without_a_catalog_antigravity_completes_gemini_ids(tmp_path, said, model_id):
    model, warnings = models.resolve("antigravity", said, None, tmp_path)
    assert model == model_id
    assert "cannot be read" in warnings[0]


# --- Recent Orca compresses its rows (`z1:` + base64 of zstd) ---


def keyed_db(home, *rows):
    """rows: (agent, seq, value); the key is the agent, a NUL and a fingerprint, as Orca writes it."""
    path = home / ".config/orca/agent-model-catalog.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE rows(key TEXT PRIMARY KEY, seq INTEGER NOT NULL, value TEXT NOT NULL)")
        db.executemany("INSERT INTO rows VALUES (?, ?, ?)", [(f"{a}\0fp{s}", s, v) for a, s, v in rows])


def compressed(text):
    return "z1:" + base64.b64encode(text.encode()).decode()


@pytest.fixture
def fake_zstd(monkeypatch):
    """A `compression.zstd` whose "compression" is the identity, so the tests need no Python 3.14."""
    package, module = types.ModuleType("compression"), types.ModuleType("compression.zstd")
    module.decompress = lambda data: data
    package.zstd = module
    monkeypatch.setitem(sys.modules, "compression", package)
    monkeypatch.setitem(sys.modules, "compression.zstd", module)


@pytest.fixture
def no_zstd(monkeypatch):
    monkeypatch.setitem(sys.modules, "compression.zstd", None)


def test_compressed_rows_are_read_when_zstd_is_available(home, fake_zstd):
    keyed_db(home, ("claude", 1, claude_entry("opus")), ("claude", 2, compressed(claude_entry("claude-opus-5-5"))))
    found = models.catalog(home)
    assert found is not None and [m["id"] for m in found["claude"]] == ["claude-opus-5-5"]


def test_an_unreadable_newest_row_is_not_replaced_by_an_older_one(home, no_zstd, fake_orca):
    keyed_db(home, ("claude", 1, claude_entry("opus")), ("claude", 2, compressed(claude_entry("claude-opus-5-5"))))
    found, unreadable = models.read_catalog(home)
    assert found is None and unreadable == ["claude"]  # Orca's CLI has no answer (the fake knows no such command)
    _, warnings = models.resolve("claude", "opus 5.5", None, home)
    assert "cannot be read" in warnings[0]


def test_an_agent_that_cannot_be_read_is_asked_of_orca(home, no_zstd, fake_orca):
    keyed_db(home, ("claude", 1, compressed(claude_entry("x"))), ("codex", 2, json.dumps(CATALOG["entries"][1])))
    fake_orca.respond("agent models", {"ok": True, "result": {"agent": "claude", "origin": "probe", "models": [
        {"id": "opus", "resolvedModel": "claude-opus-5-5", "label": "Opus 5.5", "isDefault": True,
         "efforts": [{"value": "low", "label": "Low"}]}]}})
    found, unreadable = models.read_catalog(home)
    assert unreadable == [] and found is not None
    assert found["claude"] == [{"id": "opus", "label": "Opus 5.5", "default": True, "efforts": ["low"],
                                "full_id": "claude-opus-5-5"}]
    assert [m["id"] for m in found["codex"]] == ["sol-6.1"]
    models.read_catalog(home)  # once per process
    asked = [c for c in fake_orca.calls() if c[:2] == ["agent", "models"]]
    assert len(asked) == 1 and asked[0][:4] == ["agent", "models", "--agent", "claude"]


def test_models_command_names_the_agents_it_cannot_read(home, no_zstd, fake_orca, capsys):
    keyed_db(home, ("claude", 1, compressed(claude_entry("x"))), ("codex", 2, json.dumps(CATALOG["entries"][1])))
    code, out = cli(capsys, "models")
    assert code == 0 and out["data"]["available"] is True and list(out["data"]["agents"]) == ["codex"]
    assert "claude" in out["warnings"][0]


def test_models_command_says_why_when_no_agent_can_be_read(home, no_zstd, fake_orca, capsys):
    keyed_db(home, ("claude", 1, compressed(claude_entry("x"))))
    code, out = cli(capsys, "models")
    assert code == 0 and out["data"] == {"available": False, "agents": {}}
    assert "claude" in out["warnings"][0] and "zstd" in out["warnings"][0]


def test_without_orca_installed_nothing_is_asked(home, no_zstd, monkeypatch):
    monkeypatch.setenv("SWFACTORY_ORCA", "/nonexistent/orca")
    keyed_db(home, ("claude", 1, compressed(claude_entry("x"))))
    assert models.read_catalog(home) == (None, ["claude"])


def test_unlisted_models_reads_catalog_once_across_roles(home, monkeypatch):
    catalog_db(home, (1, claude_entry("opus")))
    calls = 0
    real_catalog = models.catalog

    def counted(path):
        nonlocal calls
        calls += 1
        return real_catalog(path)

    monkeypatch.setattr(models, "catalog", counted)
    cfg = {"models": {"claude": {"lead": "unknown-1", "reviewer": "unknown-2", "advisor": "unknown-3"}}}
    warnings = models.unlisted_models(cfg, home)
    assert len(warnings) == 3
    assert calls == 1
