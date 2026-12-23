from importlib import resources

import pytest

ROLES = ["designer", "design_critic", "lead", "planner", "reviewer"]


@pytest.mark.parametrize("name", ROLES)
def test_roles_exist_with_mark(name):
    text = resources.files("swfactory").joinpath(f"templates/roles/{name}.md").read_text()
    assert text.startswith(f"<!-- factory-template: roles/{name}@")


def role(name):
    return " ".join(template(f"roles/{name}.md").split())


def test_the_reviewer_role_judges_conformance_quality_and_rules():
    text = role("reviewer")
    for needle in ("Conformance:", "Quality:", "Do not re-run checks", "Do not edit files"):
        assert needle in text
    for needle in ("`AGENTS.md`", "`docs/conventions.md`", "rule files they point to",
                   "violated repository rule is a finding"):
        assert needle in text


@pytest.mark.parametrize("name", ["reviewer", "designer"])
def test_roles_ask_about_compatibility_with_what_exists(name):
    text = role(name)
    for needle in ("persisted", "stored configuration", "earlier versions", "deployed clients"):
        assert needle in text


def test_reviewer_role_checks_failure_paths_consumers_constraints_and_severity():
    text = role("reviewer")
    for needle in (
        "asynchronous step fails",
        "person told",
        "callers",
        "readers/writers",
        "clause by clause",
        "split constraints",
        "corrupt or lose data",
        "open permissions",
        "operations script",
        "at least `major`",
    ):
        assert needle in text


def test_design_critic_role_checks_repository_rules():
    text = role("design_critic")
    assert "`AGENTS.md`" in text and "`docs/conventions.md`" in text


def test_designer_role_covers_async_failure_writers_topology_collaborator_and_e2e():
    text = role("designer")
    for needle in (
        "asynchronous or deferred action",
        "retries run out",
        "who else writes or replaces",
        "process that runs each new write",
        "credential, network and queue",
        "both real parts; fake only external services",
        "one user flow",
        "`review: true`",
        "end to end",
    ):
        assert needle in text


def test_design_critic_role_checks_failure_writers_topology_collaborator_and_decisions():
    text = role("design_critic")
    for needle in (
        "asynchronous or deferred action",
        "retries run out",
        "who else writes or replaces",
        "process that runs each new write",
        "credential, network and queue",
        "both real parts",
        "external services",
        "decision records about process roles and permissions",
    ):
        assert needle in text


def test_design_template_comments_cover_failure_collaborator_and_writers():
    text = " ".join(template("design/design.md").split())
    for needle in (
        "asynchronous or deferred action",
        "both real parts; fake only external services",
        "who runs each write; who else writes this data",
    ):
        assert needle in text


DOCS = ["AGENTS.md", "CLAUDE.md", "product.md", "architecture.md", "conventions.md", "working-agreements.md",
        "decisions/index.md", "decisions/adr.md", "index.md", "README.md"]


def template(path):
    return resources.files("swfactory").joinpath(f"templates/{path}").read_text()


@pytest.mark.parametrize("name", DOCS)
def test_docs_templates_exist_with_mark(name):
    assert template(f"docs/{name}").startswith(f"<!-- factory-template: docs/{name}@")


def test_agents_md_size_and_factory_section():
    text = template("docs/AGENTS.md")
    assert 60 <= len(text.splitlines()) <= 120
    for needle in ("## Software Factory", "/factory-design", "/factory-build", "/factory-status",
                   "/factory-init", "only way to change Factory state", "orca skills get orca-cli",
                   "evidence"):
        assert needle in text


def test_claude_md_imports_agents_md():
    lines = [line for line in template("docs/CLAUDE.md").splitlines() if not line.startswith("<!--")]
    assert lines == ["@AGENTS.md"]


def test_conventions_has_known_pitfalls():
    assert "## Known pitfalls" in template("docs/conventions.md")


def test_design_template_parses():
    from swfactory.design import parse_design

    text = template("design/design.md").replace("CHG-N", "CHG-42")
    parsed = parse_design(text, "CHG-42", set())
    assert parsed["acceptance_criteria"] == ["AC-01", "AC-02"]
    assert parsed["tasks"][0]["id"] == "CHG-42.1"
