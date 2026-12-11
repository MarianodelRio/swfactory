import re
from importlib import resources

import pytest
import yaml

SKILLS = ["factory-init", "factory-design", "factory-build", "factory-quick", "factory-status", "factory-board",
          "factory-help", "factory-improve", "factory-swarm", "factory-deploy"]
# Files that `swfactory init` copies into the skills when installing them.
INSTALLED = {"references/design-template.md", "references/adr-template.md"} | {
    f"references/roles/{r}.md" for r in ("designer", "design_critic", "lead", "planner", "quality_reviewer")
}


def skill_dir(name):
    return resources.files("swfactory").joinpath(f"templates/skills/{name}")


def frontmatter(text):
    match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    assert match, "SKILL.md must start with YAML frontmatter"
    return yaml.safe_load(match.group(1))


@pytest.mark.parametrize("name", SKILLS)
def test_frontmatter(name):
    meta = frontmatter(skill_dir(name).joinpath("SKILL.md").read_text())
    assert meta["name"] == name
    assert 80 <= len(meta["description"]) <= 1024
    assert set(meta) == {"name", "description"}


@pytest.mark.parametrize("name", SKILLS)
def test_skill_is_short_and_marked(name):
    text = skill_dir(name).joinpath("SKILL.md").read_text()
    assert f"<!-- factory-template: skills/{name}@" in text
    assert len(text.splitlines()) <= 120


@pytest.mark.parametrize("name", SKILLS)
def test_references_exist(name):
    root = skill_dir(name)
    texts = [root.joinpath("SKILL.md").read_text()]
    refs = root.joinpath("references")
    if refs.is_dir():
        texts += [f.read_text() for f in refs.iterdir() if f.name.endswith(".md")]
    for text in texts:
        for ref in re.findall(r"`((?:references/)?(?:roles/)?[\w-]+\.md)`", text):
            if ref in ("AGENTS.md", "SKILL.md", "CLAUDE.md", "GEMINI.md", "README.md") or ref.startswith(("docs/",)):
                continue
            path = ref if ref.startswith("references/") else f"references/{ref}"
            if path in INSTALLED:
                continue
            assert root.joinpath(path).is_file(), f"{name}: {ref} does not exist"


def test_every_cli_command_used_exists():
    from swfactory.cli import build_parser

    commands = set()
    for name in SKILLS:
        root = skill_dir(name)
        texts = [root.joinpath("SKILL.md").read_text()]
        if root.joinpath("references").is_dir():
            texts += [f.read_text() for f in root.joinpath("references").iterdir()]
        for text in texts:
            pattern = (r"swfactory (doctor|init|status|sync|check|models|design \w+|task [\w-]+|memory \w+|"
                      r"board \w+|improve \w+)")
            commands |= set(re.findall(pattern, text))
    parser = build_parser()
    for command in commands:
        with pytest.raises(SystemExit) as exc:
            parser.parse_args([*command.split(), "--help"])
        assert exc.value.code == 0, command


def test_memory_rules_keep_adrs_and_agreements_under_the_persons_control():
    text = skill_dir("factory-build").joinpath("references/memory.md").read_text()
    assert "immutable except its `Status` line" in text and "supersedes it" in text
    assert "save them only if the person accepts" in text


def test_design_skill_outlines_before_writing():
    text = skill_dir("factory-design").joinpath("SKILL.md").read_text()
    outline, reserve = text.index("**Outline and wait**"), text.index("**Reserve the id**")
    assert outline < reserve
    assert "never an approval" in text


def test_help_overview_names_every_shipped_skill():
    overview = skill_dir("factory-help").joinpath("references/overview.md").read_text()
    shipped = [d.name for d in resources.files("swfactory").joinpath("templates/skills").iterdir() if d.is_dir()]
    missing = [name for name in sorted(shipped) if not re.search(rf"`/{name}[` ]", overview)]
    assert not missing, f"factory-help's overview does not list: {missing}"
    assert "max_rounds" not in overview


DECISIONS = ("Language", "Checks", "What CI proves", "Environment and worktree isolation", "Integration",
             "PR title and commit conventions", "Providers and models", "Review modes", "Deploy environments",
             "Approval categories", "Sensitive data", "Decision records",
             "Quieter, cheaper agent sessions")
AREAS = ("Stack and commands", "Tests, services and isolation", "CI", "GitHub and integration",
         "Docs, conventions and rules", "Existing setup")


def flat_file(name, path="SKILL.md"):
    return " ".join(skill_dir(name).joinpath(path).read_text().split())


def headings(name, path):
    text = skill_dir(name).joinpath(path).read_text()
    return tuple(re.findall(r"^## \d+\. (.+)$", text, re.MULTILINE))


def test_init_skill_investigates_through_swarm_and_tries_after_applying():
    text = flat_file("factory-init")
    for needle in ("factory-swarm", "`references/areas.md`", "`references/decisions.md`"):
        assert needle in text
    order = ("swfactory doctor --json", "**Investigate**", "**Decide**", "swfactory init --plan --json",
             "swfactory init --apply", "swfactory init --trial --json")
    positions = [text.index(step) for step in order]
    assert positions == sorted(positions)
    assert headings("factory-init", "references/areas.md") == AREAS


def test_init_skill_asks_every_decision_with_evidence_and_a_recommendation():
    assert headings("factory-init", "references/decisions.md") == DECISIONS
    catalog = skill_dir("factory-init").joinpath("references/decisions.md").read_text()
    for block in re.split(r"^## \d+\. .+$", catalog, flags=re.MULTILINE)[1:]:
        for field in ("- Evidence:", "- Recommend:", "- Alternatives:", "- Changes:"):
            assert field in block
    text = flat_file("factory-init")
    assert "every question, always" in text
    for needle in ("evidence", "recommendation", "alternatives"):
        assert needle in text


def test_swarm_names_the_model_codex_fact_and_throwaway_workspace_rules():
    text = flat_file("factory-swarm")
    for needle in ("lighter model than the lead", "`sonnet`", "`haiku`", "Codex", "in plain words",
                   "`facts`", "`evidence`", "`verified: ran|read|inferred`", "`unknowns`",
                   "only in a throwaway workspace", "never the main checkout", "never a deploy"):
        assert needle in text
