import argparse
import re
from importlib import resources

import pytest
import yaml

SKILLS = ["factory-init", "factory-design", "factory-build", "factory-quick", "factory-status", "factory-board",
          "factory-help", "factory-improve", "factory-swarm", "factory-deploy"]
# Files that `swfactory init` copies into the skills when installing them.
INSTALLED = {"references/design-template.md", "references/adr-template.md"} | {
    f"references/roles/{r}.md" for r in ("designer", "design_critic", "lead", "planner", "reviewer")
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


REPO_MD_FILES = {"AGENTS.md", "CLAUDE.md", "GEMINI.md", "README.md", "SKILL.md", "design.md"}


def test_installed_skill_references_exist(tmp_path):
    from swfactory.app.init_skills import skill_files

    for rel, content in skill_files().items():
        dest = tmp_path / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")

    missing = []
    for rel, content in skill_files().items():
        skill_root = tmp_path / rel.split("/", 1)[0]
        citing_dir = (tmp_path / rel).parent
        for ref in re.findall(r"`([^`\s]+\.md)`", content):
            if ref in REPO_MD_FILES or ref.startswith("docs/") or "<" in ref or ">" in ref:
                continue
            if ref.startswith("roles/"):
                missing.append(f"{rel}: {ref} (must be references/{ref})")
                continue
            if not (skill_root / ref).is_file() and not (citing_dir / ref).is_file():
                missing.append(f"{rel}: {ref} does not exist")
    assert not missing, "\n".join(missing)


# Flags the skills name that belong to git, gh or another program, not to swfactory.
FOREIGN_FLAGS = {"--porcelain"}


def shipped_texts():
    """Every markdown a skill ships or gets installed: path -> text with line breaks flattened."""
    from swfactory.app.init_skills import skill_files

    return {path: " ".join(text.split()) for path, text in skill_files().items()}


def subcommands(parser):
    return next((a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction)), {})


def parsers(parser):
    yield parser
    for child in subcommands(parser).values():
        yield from parsers(child)


def test_every_command_and_flag_a_skill_names_exists():
    from swfactory.cli.dispatch import build_parser

    root = build_parser()
    every_flag = {flag for parser in parsers(root) for flag in parser._option_string_actions}
    unknown = []
    for path, text in shipped_texts().items():
        for span in re.findall(r"`([^`]+)`", text):
            words = span.split()
            if words[0] == "swfactory":
                parser, rest = root, words[1:]
                while rest and subcommands(parser):
                    if rest[0].startswith("<"):  # a placeholder: `swfactory <group> --help`
                        break
                    if rest[0] not in subcommands(parser):
                        unknown.append(f"{path}: {span} (no command {rest[0]})")
                        break
                    parser, rest = subcommands(parser)[rest[0]], rest[1:]
                allowed = set(parser._option_string_actions)
            elif words[0].startswith("--"):  # a flag named on its own, after its command
                allowed = every_flag | FOREIGN_FLAGS
            else:
                continue
            unknown += [f"{path}: {span} (no flag {flag})"
                        for flag in re.findall(r"(?<![\w-])--[a-z][\w-]*", span) if flag not in allowed]
    assert not unknown, "\n".join(unknown)


def test_memory_rules_keep_adrs_and_agreements_under_the_persons_control():
    text = skill_dir("factory-build").joinpath("references/memory.md").read_text()
    assert "immutable except its `Status` line" in text and "supersedes it" in text
    assert "save them only if the person accepts" in text


def test_lead_saves_out_of_scope_problems_as_ideas():
    text = flat_file("factory-build", "references/lead.md")
    for needle in (
        "out-of-scope problem",
        "do not fix it",
        'swfactory idea add --from <task> --file <path:line> --title "<headline>" "<problem>" --json',
        "≤ 80 chars",
        "keep working",
        "--suggest <continue|set_aside|change_design>",
        "swfactory task redesign <task>",
        "never approve or reject",
        "ideas you saved",
    ):
        assert needle in text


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
             "PR title and commit conventions", "Providers and models", "Where agents open", "Review modes",
             "Deploy environments", "Approval categories", "Sensitive data", "Decision records",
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


def test_init_skill_always_proposes_announces_and_runs_the_checks():
    text = flat_file("factory-init")
    for needle in ("test, lint, typecheck and build", "say why", "never leave `[checks]` empty",
                   "commands that will be tried", "**Try (always)**", "except analysis-only",
                   "Now I test the checks in a throwaway copy", "Your checkout is not touched",
                   "result and seconds", "trial warning", "Never remove or weaken a failing check"):
        assert needle in text, needle
    decisions = flat_file("factory-init", "references/decisions.md")
    assert "never leave `[checks]` empty" in decisions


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


def test_init_skill_covers_opening_where_init_lands_and_model_ids():
    decisions = skill_dir("factory-init").joinpath("references/decisions.md").read_text()
    assert "thirteen" not in decisions.lower()
    assert "fourteen" in decisions.lower()
    assert "decision 13" not in skill_dir("factory-init").joinpath("references/plan.md").read_text()
    for needle in ("`[terminal] open`", "`auto`", "`orca`", "`manual`", "profile",
                   "init --trial", "protected", "could not be checked", "exact"):
        assert needle in decisions
    skill_text = flat_file("factory-init")
    assert "pull request" in skill_text or "PR" in skill_text


def test_swarm_names_the_model_codex_fact_and_throwaway_workspace_rules():
    text = flat_file("factory-swarm")
    for needle in ("lighter model than the lead", "`sonnet`", "`haiku`", "Codex", "in plain words",
                   "`facts`", "`evidence`", "`verified: ran|read|inferred`", "`unknowns`",
                   "only in a throwaway workspace", "never the main checkout", "never a deploy"):
        assert needle in text


def test_quick_merge_waits_for_the_pr_checks_and_uses_the_repos_merge_method():
    assert "references/merge.md" in flat_file("factory-quick")
    text = flat_file("factory-quick", "references/merge.md")
    assert "gh pr checks <number> --watch" in text and "gh pr merge <number> --merge" not in text


def test_agents_template_lists_every_shipped_skill():
    text = resources.files("swfactory").joinpath("templates/docs/AGENTS.md").read_text()
    shipped = [d.name for d in resources.files("swfactory").joinpath("templates/skills").iterdir() if d.is_dir()]
    assert not [name for name in sorted(shipped) if f"`/{name}" not in text]


def test_only_skill_files_carry_a_template_mark():
    """`pr_checks.py` enforces the mark of SKILL.md, which covers its folder: its references carry none."""
    folder = resources.files("swfactory").joinpath("templates/skills")
    marked = [f"{skill.name}/{ref.name}" for skill in folder.iterdir()
              if skill.is_dir() and skill.joinpath("references").is_dir()
              for ref in skill.joinpath("references").iterdir()
              if ref.is_file() and "factory-template:" in ref.read_text()]
    assert not marked


def test_design_skill_and_roles_record_the_critique():
    skill = skill_dir("factory-design").joinpath("SKILL.md").read_text()
    assert "design critique start" in skill and "design critique result" in skill
    approval = skill_dir("factory-design").joinpath("references/approval.md").read_text()
    assert "--confirm-critique" in approval
    assert "approve CHG-12" in approval and "apruebo CHG-12" in approval
    assert "swfactory design show" in approval
    assert "--digest" in approval and "design_changed" in approval
    roles = resources.files("swfactory").joinpath("templates/roles")
    assert "BLOCKERS:" in roles.joinpath("design_critic.md").read_text(encoding="utf-8")
    assert "design critique start" in roles.joinpath("designer.md").read_text(encoding="utf-8")
    assert "summary" in skill and "only after they have answered" in skill  # #546: plain words before approving
    assert "Task titles name the outcome" in roles.joinpath("designer.md").read_text(encoding="utf-8")
    assert "too big for one agent" in roles.joinpath("design_critic.md").read_text(encoding="utf-8")


def test_quick_works_in_its_own_worktree_reviews_working_tree_and_cleans_up():
    quick = flat_file("factory-quick")
    assert "git switch -c quick/<slug> <base>" not in quick
    assert "quick/<slug>" in quick and "never in the main checkout" in quick
    assert "git diff <base>...HEAD" not in quick
    assert "git diff <base>" in quick and "untracked" in quick
    assert "removes the worktree" in quick
    merge = flat_file("factory-quick", "references/merge.md")
    assert "git switch <base>" not in merge
    assert "removes the worktree" in merge
    assert "already" in merge or "still exists" in merge


def test_status_hands_rework_to_build():
    status = flat_file("factory-status")
    assert "swfactory task rework" not in status
    assert "/factory-build" in status


def test_design_validates_before_critique():
    skill = skill_dir("factory-design").joinpath("SKILL.md").read_text()
    assert skill.index("**Validate**") < skill.index("**Self-review**")


def test_improve_grounds_on_repo_files_without_requiring_swfactory_checkout():
    improve = flat_file("factory-improve")
    assert "1. **Ground**: read `templates/skills/*`" not in improve
    assert ".factory/config.toml" in improve


def test_portable_ac_commands_deploy_check_placeholders_and_design_markers():
    critic = resources.files("swfactory").joinpath("templates/roles/design_critic.md").read_text(encoding="utf-8")
    reviews = skill_dir("factory-design").joinpath("references/reviews.md").read_text()
    assert "Windows" in critic and "Windows" in reviews  # `bash -c` stays allowed, with the Windows caveat
    deploy = flat_file("factory-deploy")
    assert "{sha}" in deploy and "{environment}" in deploy
    design = flat_file("factory-design")
    assert "What the CLI parses in a design (`verified by:`" not in design


def test_deploy_command_placeholders_match_docs_and_skills():
    from pathlib import Path

    from swfactory.store.config import DEPLOY_COMMAND_PLACEHOLDERS

    deploy = flat_file("factory-deploy")
    decisions = flat_file("factory-init", "references/decisions.md")
    config_doc = (Path(__file__).parent.parent / "docs/guide/configuration.md").read_text(encoding="utf-8")
    for placeholder in DEPLOY_COMMAND_PLACEHOLDERS:
        assert placeholder in deploy
        assert placeholder in decisions
        assert placeholder in config_doc
    assert "tag a release first" in deploy
    assert "tag a release first" in config_doc


def test_skills_say_who_merges_by_the_mode():
    quick = flat_file("factory-quick")
    for needle in ("swfactory pilot status --json", "`autopilot`", "`copilot`"):
        assert needle in quick
    assert "PR or merge" not in quick
    overview = flat_file("factory-help", "references/overview.md")
    assert "## Modes" in overview and "swfactory task merge" in overview
    lead = skill_dir("factory-build").joinpath("references/lead.md").read_text()
    assert "swfactory task merge" in lead and "Autopilot" in lead
