from importlib import resources

import pytest

ROLES = ["designer", "design_critic", "lead", "planner", "quality_reviewer", "conformance_reviewer"]


@pytest.mark.parametrize("name", ROLES)
def test_roles_exist_with_mark(name):
    text = resources.files("swfactory").joinpath(f"templates/roles/{name}.md").read_text()
    assert text.startswith(f"<!-- factory-template: roles/{name}@")


@pytest.mark.parametrize("name", ["quality_reviewer", "conformance_reviewer"])
def test_reviewers_carry_the_json_contract(name):
    text = resources.files("swfactory").joinpath(f"templates/roles/{name}.md").read_text()
    kind = name.removesuffix("_reviewer")
    assert f'{{"type": "{kind}", "commit": "<sha>", "verdict": "pass", "findings": [{{"severity": "major"' in text


def role(name):
    return " ".join(template(f"roles/{name}.md").split())


@pytest.mark.parametrize("name, term", [("quality_reviewer", "finding"), ("conformance_reviewer", "deviation")])
def test_reviewer_roles_check_repository_rules(name, term):
    text = role(name)
    for needle in ("`AGENTS.md`", "`docs/conventions.md`", "rule files they point to",
                   f"a violated repository rule is a {term}"):
        assert needle in text


@pytest.mark.parametrize("name", ["quality_reviewer", "conformance_reviewer", "designer"])
def test_roles_ask_about_compatibility_with_what_exists(name):
    text = role(name)
    for needle in ("persisted", "stored configuration", "earlier versions", "deployed clients"):
        assert needle in text


def test_design_critic_role_checks_repository_rules():
    text = role("design_critic")
    assert "`AGENTS.md`" in text and "`docs/conventions.md`" in text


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
