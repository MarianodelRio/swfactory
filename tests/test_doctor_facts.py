import json

import pytest
from conftest import git

from swfactory.cli import main


def doctor(capsys):
    code = main(["doctor", "--json", "--full"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    return out["data"]


@pytest.fixture
def project(repo, fake_orca, fake_gh, monkeypatch):
    monkeypatch.chdir(repo.root)
    return repo


def write(repo, files, track=True):
    for path, content in files.items():
        file = repo.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)
        if track:
            git("add", path, cwd=repo.root)


MONOREPO = {
    "services/api/pyproject.toml": '[project]\nname = "api"\n',
    "services/api/Makefile": ".PHONY: test\nPY := python\nexport X ?= a:b\n%.o: %.c\n\tcc\n"
                             "test: deps\n\tpytest\ncheck-types lint::\n\tmypy .\ndeps:\n",
    "apps/web/panel/package.json": json.dumps({"scripts": {"test": "vitest", "e2e:run": "playwright test"}}),
    "apps/web/panel/justfile": 'set shell := ["bash", "-c"]\nalias b := build\nport := "80"\n'
                               '# doc: no\nbuild:\n    vite build\n@serve host="a:1" *args: build\n    vite\n',
    "a/b/c/d/package.json": "{}",
}


def test_monorepo_projects_commands_and_stack(project, capsys):
    write(project, MONOREPO)
    write(project, {"untracked/go.mod": "module x\n"}, track=False)
    report = doctor(capsys)
    assert report["projects"] == [
        {"path": "apps/web/panel", "stack": ["node"], "files": ["justfile", "package.json"]},
        {"path": "services/api", "stack": ["python"], "files": ["Makefile", "pyproject.toml"]},
    ]
    assert report["stack"] == ["python", "node"]
    commands = [(c["path"], c["tool"], c["name"], c["command"]) for c in report["commands"]]
    assert commands == [
        ("apps/web/panel", "just", "build", "just build"),
        ("apps/web/panel", "just", "serve", "just serve"),
        ("apps/web/panel", "npm", "test", "vitest"),
        ("apps/web/panel", "npm", "e2e:run", "playwright test"),
        ("services/api", "make", "test", "make test"),
        ("services/api", "make", "check-types", "make check-types"),
        ("services/api", "make", "lint", "make lint"),
        ("services/api", "make", "deps", "make deps"),
    ]


def test_root_project_and_unreadable_manifest(project, capsys):
    write(project, {"package.json": "{not json", "requirements-dev.txt": "pytest\n"})
    report = doctor(capsys)
    assert report["projects"] == [
        {"path": ".", "stack": ["python", "node"], "files": ["package.json", "requirements-dev.txt"]}]
    assert report["commands"] == []


def test_script_secrets_are_masked(project, capsys):
    write(project, {"package.json": json.dumps({"scripts": {"x": "TOKEN=abcdef1234567890 run"}})})
    assert "abcdef1234567890" not in json.dumps(doctor(capsys)["commands"])


WORKFLOW = """
name: CI
on:
  push:
    branches: [main]
  pull_request:
jobs:
  test:
    name: Tests
    timeout-minutes: 15
    services:
      postgres:
        image: postgres:18
    steps:
      - uses: actions/checkout@v4
      - run: |

          uv run pytest
          echo second
      - run: TOKEN=abcdef1234567890 ./scan.sh
  lint:
    steps:
""" + "".join(f"      - run: echo {i}\n" for i in range(25))


def test_ci_jobs_compose_and_worktree_hooks(project, capsys):
    write(project, {
        ".github/workflows/ci.yml": WORKFLOW,
        ".github/workflows/short.yaml": "on: [push, workflow_dispatch]\njobs: {}\n",
        ".github/workflows/broken.yml": "on: [push\n",
        "deploy/docker-compose.yml": "services:\n  db:\n    image: postgres:18\n  web:\n    build: .\n",
        "compose.bad.yaml": "services: [\n",
        "orca.yaml": "scripts:\n  archive: ./down.sh\n",
    })
    report = doctor(capsys)
    broken, ci, short = report["ci_jobs"]
    assert broken["file"] == ".github/workflows/broken.yml" and broken["error"]
    assert short == {"file": ".github/workflows/short.yaml", "triggers": ["push", "workflow_dispatch"], "jobs": []}
    assert ci["triggers"] == ["push", "pull_request"]
    test, lint = ci["jobs"]
    assert test["id"] == "test" and test["name"] == "Tests"
    assert test["services"] == ["postgres"] and test["timeout_minutes"] == 15
    assert test["run"][0] == "uv run pytest" and "abcdef1234567890" not in test["run"][1]
    assert lint["name"] is None and lint["services"] == [] and lint["timeout_minutes"] is None
    assert len(lint["run"]) == 20
    bad, compose = report["compose"]
    assert bad["path"] == "compose.bad.yaml" and bad["error"] and bad["services"] == []
    assert compose == {"path": "deploy/docker-compose.yml", "services": [
        {"name": "db", "image": "postgres:18"}, {"name": "web", "image": None}]}
    assert report["worktree_hooks"] == {"setup": False, "archive": True}


def github_repo(fake_gh):
    fake_gh.state.mkdir(parents=True, exist_ok=True)
    (fake_gh.state / "repo.json").write_text(json.dumps({
        "nameWithOwner": "example/repo", "visibility": "PUBLIC", "defaultBranchRef": {"name": "release/v1"},
        "mergeCommitAllowed": False, "squashMergeAllowed": True, "rebaseMergeAllowed": True,
        "deleteBranchOnMerge": True}))


def test_github_settings(project, fake_gh, capsys):
    github_repo(fake_gh)
    (fake_gh.state / "rules.json").write_text(json.dumps([
        {"type": "pull_request", "parameters": {}},
        {"type": "required_status_checks",
         "parameters": {"required_status_checks": [{"context": "test"}, {"context": "lint"}]}}]))
    report = doctor(capsys)
    assert report["github"] == {
        "visibility": "public", "default_branch": "release/v1", "merge_methods": ["squash", "rebase"],
        "delete_branch_on_merge": True, "rules": ["pull_request", "required_status_checks"],
        "required_checks": ["test", "lint"]}
    api = [c["argv"] for c in map(json.loads, (fake_gh.state / "calls.jsonl").read_text().splitlines())
           if c["argv"][0] == "api"]
    assert api[0] == ["api", "repos/example/repo/rules/branches/release%2Fv1?per_page=100"]
    assert all("code-scanning" in " ".join(argv) for argv in api[1:])  # whether the repository scans code


def test_github_rules_refused_keeps_the_repository_settings(project, fake_gh, capsys):
    github_repo(fake_gh)  # no rules.json: the rules call fails
    report = doctor(capsys)
    assert report["github"]["visibility"] == "public" and report["github"]["merge_methods"] == ["squash", "rebase"]
    assert (report["github"]["rules"], report["github"]["required_checks"]) == (None, None)
    assert any(w.startswith("the rules of release/v1 could not be read") for w in report["warnings"])


@pytest.mark.parametrize("case", ["no_remote", "bad_answer", "not_logged_in", "no_gh"])
def test_github_null_when_gh_cannot_answer(project, fake_gh, monkeypatch, capsys, case):
    if case == "bad_answer":
        fake_gh.state.mkdir(parents=True, exist_ok=True)
        (fake_gh.state / "repo.json").write_text("[]")
    elif case == "not_logged_in":
        fake_gh.state.mkdir(parents=True, exist_ok=True)
        (fake_gh.state / "fail").write_text("not logged in")
    elif case == "no_gh":
        monkeypatch.setenv("SWFACTORY_GH", json.dumps(["/nonexistent/gh"]))
    report = doctor(capsys)
    assert report["github"] is None
    assert any(w.startswith("GitHub settings were not read") for w in report["warnings"])
