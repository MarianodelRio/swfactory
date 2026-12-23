import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_ROOT = REPO_ROOT / ".agents" / "skills"
EXPECTED_SKILLS = ("dev-lead", "dev-issue", "dev-design", "dev-build", "dev-review", "dev-release", "dev-github")
FORBIDDEN_SUBSTRINGS = ("/home/", "/Users/", "C:\\Users")  # no personal paths
SPANISH_CHARS = set("áéíóúñ¿¡ÁÉÍÓÚÑ")


def _parse_frontmatter(text: str) -> dict[str, object]:
    match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    assert match, "SKILL.md must start with YAML frontmatter"
    data = yaml.safe_load(match.group(1))
    assert isinstance(data, dict)
    return data


def test_dev_skills_present() -> None:
    found = sorted(p.parent.name for p in SKILLS_ROOT.glob("dev-*/SKILL.md"))
    assert found == sorted(EXPECTED_SKILLS)


@pytest.mark.parametrize("name", EXPECTED_SKILLS)
def test_dev_skill_frontmatter(name: str) -> None:
    skill_md = SKILLS_ROOT / name / "SKILL.md"
    assert skill_md.is_file(), f"Missing {skill_md}"
    meta = _parse_frontmatter(skill_md.read_text(encoding="utf-8"))
    assert meta.get("name") == name
    desc = meta.get("description")
    assert isinstance(desc, str) and desc.strip()


@pytest.mark.parametrize("name", EXPECTED_SKILLS)
def test_dev_skill_sanitized(name: str) -> None:
    skill_dir = SKILLS_ROOT / name
    md_files = sorted(skill_dir.rglob("*.md"))
    assert md_files, f"No markdown files under {skill_dir}"
    for path in md_files:
        text = path.read_text(encoding="utf-8")
        lowered = text.lower()
        for forbidden in FORBIDDEN_SUBSTRINGS:
            assert forbidden not in lowered, f"{path}: contains forbidden text {forbidden!r}"
        bad_chars = sorted(set(text) & SPANISH_CHARS)
        assert not bad_chars, f"{path}: contains Spanish characters {bad_chars}"
