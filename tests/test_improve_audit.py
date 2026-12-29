import json

import pytest

from swfactory.app.improve import improve
from swfactory.cli.dispatch import main


def skill(base, name, skill_md, references=None):
    folder = base / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(skill_md)
    for ref_name, content in (references or {}).items():
        refs = folder / "references"
        refs.mkdir(parents=True, exist_ok=True)
        (refs / ref_name).write_text(content)
    return folder


def frontmatter(description):
    return f"---\nname: x\ndescription: {description}\n---\n"


@pytest.fixture
def base(tmp_path):
    return tmp_path / "skills"


def test_clean_skills_have_no_findings(base):
    skill(base, "factory-a",
          frontmatter("Does A things, used for /factory-a and related work.") + "# /factory-a\n\nDoes a thing.\n")
    skill(base, "factory-b",
          frontmatter("Does B things, used for /factory-b and related work.") + "# /factory-b\n\nDoes another thing.\n")
    assert improve.audit(base)["findings"] == []


def test_oversized_skill_md_is_flagged(base):
    skill(base, "factory-a", frontmatter("Does A things, used for /factory-a and related work.")
                            + "# /factory-a\n" + "line\n" * 121)
    findings = improve.audit(base)["findings"]
    assert [f["check"] for f in findings] == ["skill_too_large"]
    assert findings[0]["file"] == "factory-a/SKILL.md"
    assert "126" in findings[0]["detail"]


def test_oversized_reference_is_flagged(base):
    skill(base, "factory-a", frontmatter("Does A things, used for /factory-a and related work."),
         references={"big.md": "line\n" * 301})
    findings = improve.audit(base)["findings"]
    assert [f["check"] for f in findings] == ["skill_too_large"]
    assert findings[0]["file"] == "factory-a/references/big.md"


def test_duplicated_instruction_across_skills_is_flagged(base):
    shared = "Change Factory state only through the swfactory CLI with --json always.\n"
    skill(base, "factory-a", frontmatter("Does A things, used for /factory-a and related work.") + shared)
    skill(base, "factory-b", frontmatter("Does B things, used for /factory-b and related work.") + shared)
    findings = improve.audit(base)["findings"]
    assert [f["check"] for f in findings] == ["duplicated_instruction"]
    assert findings[0]["file"] == "factory-b/SKILL.md"


def test_unconditional_reference_in_description_is_flagged(base):
    skill(base, "factory-a", frontmatter("Does A things; see references/extra.md for more, used for /factory-a."),
         references={"extra.md": "# extra\n"})
    findings = improve.audit(base)["findings"]
    assert [f["check"] for f in findings] == ["unconditional_reference"]
    assert findings[0]["file"] == "factory-a/SKILL.md"


# --- audit --installed ------------------------------------------------------------------------------


def shipped_text(rel):
    from swfactory.app.init import skills as init_skills
    return init_skills.skill_files()[rel]


def install(root, rel, text, base=".claude/skills"):
    path = root / base / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_installed_reports_drifted_customized_missing_and_unknown(tmp_path):
    from swfactory.app.init import skills as init_skills

    rel = "factory-help/SKILL.md"
    text = shipped_text(rel)
    mark = init_skills.MARK.search(text)
    older = text.replace(mark.group(0), f"<!-- factory-template: {mark.group(1)}@0 -->")
    install(tmp_path, rel, older)  # drifted (and different text: customized too)
    install(tmp_path, "factory-status/SKILL.md", shipped_text("factory-status/SKILL.md") + "\nlocal note\n")
    install(tmp_path, "factory-retired/SKILL.md", "---\nname: x\ndescription: old\n---\n")
    install(tmp_path, "own-skill/SKILL.md", "---\nname: own\ndescription: mine\n---\n")
    result = improve.audit_installed(tmp_path)["installed"]
    assert ".claude/skills/factory-help/SKILL.md" in result["drifted"]
    assert ".claude/skills/factory-status/SKILL.md" in result["customized"]
    assert ".claude/skills/factory-init/SKILL.md" in result["missing"]
    assert ".agents/skills/factory-help/SKILL.md" in result["missing"]
    assert result["unknown"] == [".claude/skills/factory-retired"]


def test_installed_current_files_are_not_reported(tmp_path):
    from swfactory.app.init import skills as init_skills
    for rel, text in init_skills.skill_files().items():
        install(tmp_path, rel, text)
        install(tmp_path, rel, text, ".agents/skills")
    result = improve.audit_installed(tmp_path)
    assert result["installed"] == {"drifted": [], "customized": [], "missing": [], "unknown": []}


def test_installed_rules_have_file_and_line(tmp_path):
    install(tmp_path, "mine/SKILL.md", "# mine\nYou must run the tests.\nplain line\nNever push to main.\n")
    (tmp_path / "AGENTS.md").write_text("intro\nAlways use uv. token=ghp_abcdefghijklmnopqrstuvwxyz0123456789\n")
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "conventions.md").write_text("Do not hand-edit state.\n")
    rules = improve.audit_installed(tmp_path)["rules"]
    found = {(r["file"], r["line"]) for r in rules}
    assert {(".claude/skills/mine/SKILL.md", 2), (".claude/skills/mine/SKILL.md", 4),
            ("AGENTS.md", 2), ("docs/conventions.md", 1)} <= found
    assert not any("ghp_abcdefghijkl" in r["text"] for r in rules)


def test_installed_without_skills_is_all_missing_or_empty(tmp_path):
    result = improve.audit_installed(tmp_path)
    assert result["rules"] == []
    assert result["installed"]["drifted"] == []
    assert result["installed"]["missing"]


def test_installed_cli_flag(capsys, monkeypatch, tmp_path):
    monkeypatch.setattr("swfactory.store.paths.repo_root", lambda cwd=None: tmp_path)
    code = main(["improve", "audit", "--installed", "--json", "--full"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    assert {"findings", "installed", "rules"} <= set(out["data"])
