"""The shipped templates leave the language of what agents write to `[language] artifacts`."""

import re
from importlib import resources

from swfactory.app.init.skills import read_template, skill_files
from swfactory.domain import artifact_text

RULE = ("Commits, PR titles and bodies, designs (content only; headings stay in English), docs, memory, "
        "decisions and card comments are written in the configured language (")
RULE_END = "). Code identifiers and code comments follow the repo's conventions; replies are in the person's language."
WRITING_SKILLS = ("factory-design", "factory-build", "factory-quick", "factory-improve", "factory-swarm",
                  "factory-init", "factory-status")


def flat(text):
    return " ".join(text.split())


def shipped():
    files = dict(skill_files())
    base = resources.files("swfactory").joinpath("templates")
    for folder in ("docs", "docs/decisions", "design", "roles"):
        for entry in base.joinpath(folder).iterdir():
            if entry.name.endswith(".md"):
                files[f"{folder}/{entry.name}"] = entry.read_text(encoding="utf-8")
    return files


def test_no_shipped_template_fixes_the_language_to_english():
    # "headings stay in English" (the CLI parses them) is the one thing that must stay in English.
    fixed = re.compile(r"(?:in|is|are) (?:in )?English(?! or Spanish)|English only", re.IGNORECASE)
    found = {path: hit.group(0) for path, text in shipped().items()
             if (hit := fixed.search(flat(text).replace("stay in English", "")))}
    assert found == {}


def test_every_writing_skill_and_the_agents_section_carry_the_same_language_rule():
    texts = {skill: skill_files()[f"{skill}/SKILL.md"] for skill in WRITING_SKILLS}
    texts["AGENTS.md"] = read_template("docs/AGENTS.md")
    for name, text in texts.items():
        text = flat(text.replace("\n- ", "\n"))
        assert RULE in text and RULE_END in text, name


def test_memory_has_no_literal_decisions_folder():
    files = skill_files()
    memory = files["factory-build/references/memory.md"]
    assert "docs/decisions" not in memory and "adr.dir" in memory
    assert "docs/decisions/" not in files["factory-build/references/adr-template.md"].split("-->", 1)[1]


def test_open_findings_heading_is_translated():
    heading = "Open findings (not confirmed as fixed)"
    assert artifact_text.text("es", heading) == "Hallazgos abiertos (sin confirmar como corregidos)"
    assert artifact_text.text("fr", heading) == heading
    assert artifact_text.is_spanish("es_MX") is True
    assert artifact_text.is_spanish("castellano") is True
    assert artifact_text.is_spanish("en") is False


def test_the_lead_offers_each_open_finding_to_the_person():
    lead = flat(skill_files()["factory-build/references/lead.md"])
    for words in ("open_findings", "question tool", "fix now", "swfactory idea add", "CHG-N.M <finding id>:",
                  "1000", "leave it", "task rework"):
        assert words in lead, words
