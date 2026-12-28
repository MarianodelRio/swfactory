"""Deploys are observed facts: each environment's `deploy_check` reports, swfactory never deploys."""

import json
import socket
import sys

import pytest
from conftest import TASK, cli, git
from test_finish import ready_to_finish as ready_to_finish  # noqa: F401
from test_publish import done as finished  # noqa: F401

from swfactory.cli.dispatch import main

CHECK = """import json, pathlib, sys
sha, env = sys.argv[1], sys.argv[2]
pathlib.Path(sys.argv[3]).open("a").write(env + " " + sha + "\\n")
print({output!r} if {raw!r} else json.dumps({{"status": {status!r}, "sha": sha, "checked_at": "2026-12-05T10:00:00Z"}}))
sys.exit({code})
"""


def environment(repo, tmp_path, name, status="succeeded", code=0, output=None):
    """Declare `name` with a deploy_check that logs each call and prints `output` (or a valid fact)."""
    script = tmp_path / f"check-{name}.py"
    script.write_text(CHECK.format(output=output or "", raw=output is not None, status=status, code=code))
    log = tmp_path / f"calls-{name}.log"
    config_path = repo.root / ".factory/config.toml"
    command = f"{sys.executable} {script} {{sha}} {{environment}} {log}"
    config_path.write_text(config_path.read_text() + f"""
[[environments]]
name = "{name}"
tier = "staging"
deploy_check = {json.dumps(command)}
""")
    return log


def calls(log):
    return log.read_text().splitlines() if log.exists() else []


@pytest.fixture
def merged(finished, capsys):  # noqa: F811
    assert main(["task", "merged", TASK, "--confirm"]) == 0
    capsys.readouterr()
    return finished


def test_a_merged_task_records_each_environments_deploy(merged, tmp_path, capsys):
    repo, store = merged["repo"], merged["store"]
    log = environment(repo, tmp_path, "staging")
    code, out = cli(capsys, "status")
    assert code == 0, out
    head = git("rev-parse", "main", cwd=repo.root)
    fact = store.read_task(TASK)["deploy"]["staging"]
    assert fact == {"status": "succeeded", "sha": head, "checked_at": "2026-12-05T10:00:00Z",
                    "checked_sha": head, "source": "environments.staging.deploy_check"}
    assert calls(log) == [f"staging {head}"]
    cli(capsys, "status")  # a settled fact is not checked again automatically
    assert calls(log) == [f"staging {head}"]


def test_a_pending_deploy_is_checked_again_for_the_same_commit(merged, tmp_path, capsys):
    repo, store = merged["repo"], merged["store"]
    log = environment(repo, tmp_path, "staging", status="pending")
    cli(capsys, "status")
    first = store.read_task(TASK)["deploy"]["staging"]["checked_sha"]
    git("commit", "-q", "--allow-empty", "-m", "later work", cwd=repo.root)
    cli(capsys, "status")
    assert calls(log) == [f"staging {first}", f"staging {first}"]
    events = [e for e in (store.root / f"{TASK}.events.jsonl").read_text().splitlines() if "deploy_observed" in e]
    assert len(events) == 1  # the same fact again writes nothing


@pytest.mark.parametrize("output,code", [("not json", 0), ('{"status": "deployed"}', 0), ("[1]", 0),
                                         (None, 1)])
def test_an_unusable_deploy_check_is_a_gap_not_a_failure(merged, tmp_path, capsys, output, code):
    repo, store = merged["repo"], merged["store"]
    environment(repo, tmp_path, "staging", code=code, output=output)
    status_code, out = cli(capsys, "status")
    assert status_code == 0, out
    assert any("deploy check of staging gave no usable result" in w for w in out["warnings"])
    record = store.read_task(TASK)
    assert record["deploy"] == {}
    assert record["state"] == "done"
    code, out = cli(capsys, "task", "check-deploy", TASK)
    assert code == 0, out
    assert out["data"] == {"task": TASK, "checked": [], "deploy": {}}


def test_a_missing_deploy_check_program_is_a_gap(merged, capsys):
    repo, store = merged["repo"], merged["store"]
    config_path = repo.root / ".factory/config.toml"
    config_path.write_text(config_path.read_text() + '\n[[environments]]\nname = "prod"\ntier = "production"\n'
                           'deploy_check = "no-such-program-xyz {sha}"\n')
    code, out = cli(capsys, "task", "check-deploy", TASK)
    assert code == 0, out
    assert out["data"]["checked"] == []
    assert store.read_task(TASK)["deploy"] == {}


def test_check_deploy_rechecks_one_task_on_demand(merged, tmp_path, capsys):
    repo, store = merged["repo"], merged["store"]
    log = environment(repo, tmp_path, "staging")
    environment(repo, tmp_path, "prod", status="rolled_back")
    code, out = cli(capsys, "task", "check-deploy", TASK)
    assert code == 0, out
    assert out["data"]["checked"] == ["staging", "prod"]
    assert {name: fact["status"] for name, fact in out["data"]["deploy"].items()} == \
        {"staging": "succeeded", "prod": "rolled_back"}
    assert store.read_task(TASK)["deploy"]["prod"]["source"] == "environments.prod.deploy_check"
    cli(capsys, "task", "check-deploy", TASK)
    assert len(calls(log)) == 2  # on demand, settled facts are checked again


def test_check_deploy_needs_a_merged_task(finished, tmp_path, capsys):  # noqa: F811
    environment(finished["repo"], tmp_path, "staging")
    code, out = cli(capsys, "task", "check-deploy", TASK)
    assert (code, out["error"]["code"]) == (3, "not_merged")
    assert finished["store"].read_task(TASK)["deploy"] == {}


def test_without_deploy_checks_nothing_runs(merged, capsys):
    code, out = cli(capsys, "task", "check-deploy", TASK)
    assert code == 0, out
    assert out["data"] == {"task": TASK, "checked": [], "deploy": {}}
    assert "no environment in .factory/config.toml has a deploy_check" in out["warnings"]


def declare(repo, text):
    config_path = repo.root / ".factory/config.toml"
    config_path.write_text(config_path.read_text() + text)


def test_deploy_command_is_reported_with_the_checked_sha_and_ref(merged, tmp_path, capsys):
    repo = merged["repo"]
    log = environment(repo, tmp_path, "production")
    declare(repo, 'deploy_command = "make deploy SHA={sha} REF={ref}"\n')
    head = git("rev-parse", "main", cwd=repo.root)
    code, out = cli(capsys, "task", "check-deploy", TASK)
    assert code == 0, out
    assert out["data"]["deploy_commands"] == {"production": f"make deploy SHA={head} REF=main"}
    git("commit", "-q", "--allow-empty", "-m", "later work", cwd=repo.root)
    code, out = cli(capsys, "task", "check-deploy", TASK)  # the commit already checked for this task
    assert out["data"]["deploy_commands"] == {"production": f"make deploy SHA={head} REF=main"}
    assert len(calls(log)) == 2


def test_deploy_command_is_reported_without_a_deploy_check_and_never_run(merged, tmp_path, capsys):
    repo, store = merged["repo"], merged["store"]
    ran = tmp_path / "ran"
    command = f"touch {ran} {{sha}}"
    declare(repo, f'\n[[environments]]\nname = "production"\ndeploy_command = {json.dumps(command)}\n'
                  '[[environments]]\nname = "local"\n')
    head = git("rev-parse", "main", cwd=repo.root)
    code, out = cli(capsys, "task", "check-deploy", TASK)
    assert code == 0, out
    assert out["data"]["deploy_commands"] == {"production": f"touch {ran} {head}"}
    assert out["data"]["checked"] == []
    assert not ran.exists()
    assert store.read_task(TASK)["deploy"] == {}


def test_a_shell_only_deploy_check_is_a_gap_not_run_with_literal_arguments(merged, tmp_path, capsys):
    repo = merged["repo"]
    log = environment(repo, tmp_path, "staging")
    config_path = repo.root / ".factory/config.toml"
    config_path.write_text(config_path.read_text().replace('.log"\n', '.log && true"\n'))  # `&&` reaches no shell
    code, out = cli(capsys, "task", "check-deploy", TASK)
    assert code == 0, out
    assert out["data"]["checked"] == [] and calls(log) == []


@pytest.mark.parametrize("bad_line, expected", [
    ('deploy_command = "make deploy {unknown}"\n', "{unknown}"),
    ('deploy_command = ["make"]\n', "string command"),
])
def test_bad_deploy_command_only_fails_deploy_and_warns_in_doctor(
    merged, capsys, bad_line, expected
):
    repo, store = merged["repo"], merged["store"]
    declare(repo, f'\n[[environments]]\nname = "production"\n{bad_line}')

    # status, pilot status/pause/mode, board start, merges, and doctor all keep working
    assert cli(capsys, "status")[0] == 0
    assert cli(capsys, "pilot", "status")[0] == 0
    assert cli(capsys, "pilot", "pause")[0] == 0
    assert cli(capsys, "pilot", "mode", "copilot")[0] == 0
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    assert cli(capsys, "board", "start", "--port", str(port))[0] == 0
    try:
        assert cli(capsys, "board", "status")[1]["data"]["running"] is True
    finally:
        assert cli(capsys, "board", "stop")[0] == 0

    code, doc = cli(capsys, "doctor")
    assert code == 0, doc
    assert any("environments[production].deploy_command" in w and expected in w for w in doc["data"]["warnings"])

    # task check-deploy is where deploy uses deploy_command, so it fails and explains why
    code, out = cli(capsys, "task", "check-deploy", TASK)
    assert (code, out["error"]["code"]) == (3, "config_invalid")
    assert "environments[production].deploy_command" in out["error"]["message"]
    assert expected in out["error"]["message"]
    assert store.read_task(TASK)["state"] == "done"


def test_merge_succeeds_with_bad_deploy_command(finished, capsys):  # noqa: F811
    repo, store = finished["repo"], finished["store"]
    declare(repo, '\n[[environments]]\nname = "production"\ndeploy_command = "make deploy {unknown}"\n')
    branch = store.read_task(TASK)["workspace"]["branch"]
    git("merge", "-q", "--no-ff", "-m", "merge", branch, cwd=repo.root)
    code, out = cli(capsys, "status", "--full")
    assert code == 0, out
    assert store.read_task(TASK)["state"] == "done"


def test_deploy_command_tag_asks_to_tag_a_release_until_a_version_tag_contains_the_commit(
    merged, capsys
):
    repo = merged["repo"]
    head = git("rev-parse", "main", cwd=repo.root)
    git("tag", "v1.3.0", f"{head}~1", cwd=repo.root)  # older tag before this commit
    git("tag", "nightly", head, cwd=repo.root)  # non-version tag on this commit
    declare(repo, '\n[[environments]]\nname = "production"\ndeploy_command = "make deploy TAG={tag} SHA={sha}"\n')

    code, out = cli(capsys, "task", "check-deploy", TASK)
    assert code == 0, out
    assert "deploy_commands" not in out["data"]
    assert any("tag a release first" in w and "production" in w for w in out["warnings"])

    declare(repo, '\n[[environments]]\nname = "staging"\ndeploy_command = "make deploy-staging SHA={sha}"\n')
    code, out = cli(capsys, "task", "check-deploy", TASK)
    assert code == 0, out
    assert out["data"]["deploy_commands"] == {"staging": f"make deploy-staging SHA={head}"}
    assert any("tag a release first" in w and "production" in w for w in out["warnings"])

    release = repo.commit("RELEASE", "1.4.0\n", "release 1.4.0")
    git("tag", "-a", "v1.4.0", "-m", "1.4.0", release, cwd=repo.root)
    later = repo.commit("RELEASE", "1.10.0\n", "release 1.10.0")
    git("tag", "v1.10.0", later, cwd=repo.root)

    code, out = cli(capsys, "task", "check-deploy", TASK)
    assert code == 0, out
    assert out["data"]["deploy_commands"] == {
        "production": f"make deploy TAG=v1.4.0 SHA={head}",
        "staging": f"make deploy-staging SHA={head}",
    }
    assert not any("tag a release first" in w for w in out["warnings"])
