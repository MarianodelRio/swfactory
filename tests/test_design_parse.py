import sys

import pytest
import yaml

from swfactory.app.design.design import next_change_id
from swfactory.app.init.command_check import command_warnings
from swfactory.core.output import EXIT_PRECONDITION, FactoryError
from swfactory.domain.design_model import digest
from swfactory.domain.design_parse import (
    brief_warnings,
    command_problem,
    parse_design,
    scope_overlaps,
    task_sections,
)

VALID = """# CHG-0012 — Recurring bookings

## Context
Bookings are single events today (`src/bookings/model.py`).

## Goal and scope
Weekly recurrence.

## Acceptance criteria
- AC-01: Given a weekly booking, when it is saved, then 4 occurrences exist — verified by: test
- AC-02: Given the calendar, when synced, then occurrences appear — verified by: manual step
- AC-03: Given a sync, when it fails, then it retries — verified by: test

## Approach
Store a rule.

## Implementation notes
`src/bookings/`.

## Tasks
```yaml
- id: CHG-0012-01
  title: Add recurrence model and validation
  depends_on: []
  complexity: normal
  review: [quality]
  scope: ["src/bookings/**", "tests/bookings/**"]
  acceptance:
    AC-01: "pytest tests/bookings/test_recurrence.py::test_weekly"
    AC-02: manual
- id: CHG-0012-02
  title: Sync recurring bookings with calendar
  depends_on: [CHG-0012-01, CHG-0007-03]
  complexity: complex
  review: [quality, conformance]
  acceptance:
    AC-03: "pytest tests/integration/test_calendar.py"
```

## Risks and open questions
None.
"""

KNOWN = {"CHG-0007-03"}


def errors_of(text, change="CHG-0012", known=KNOWN):
    with pytest.raises(FactoryError) as exc:
        parse_design(text, change, known)
    assert exc.value.code == "design_invalid"
    assert exc.value.exit_code == EXIT_PRECONDITION
    return exc.value.details


def test_valid_design_gives_its_tasks_and_criteria():
    parsed = parse_design(VALID, "CHG-0012", KNOWN)
    assert parsed["acceptance_criteria"] == ["AC-01", "AC-02", "AC-03"]
    assert [t["id"] for t in parsed["tasks"]] == ["CHG-0012-01", "CHG-0012-02"]
    assert parsed["tasks"][0]["acceptance"]["AC-02"] == "manual"
    assert "scope" not in parsed["tasks"][1]


def test_digest_ignores_line_endings():
    assert digest(VALID) == digest(VALID.replace("\n", "\r\n"))
    assert digest(VALID).startswith("sha256:")
    assert digest(VALID) != digest(VALID + "x")


def test_next_change_id(tmp_path):
    assert next_change_id(tmp_path / "missing") == "CHG-1"
    for name in ("CHG-0003", "CHG-0012", "notes", "CHG-12x"):
        (tmp_path / name).mkdir()
    (tmp_path / "CHG-0020").write_text("a file, not a change")
    assert next_change_id(tmp_path) == "CHG-13"  # numbering goes on after the old four-digit ids
    (tmp_path / "CHG-13-weekly-recurrence").mkdir()
    assert next_change_id(tmp_path) == "CHG-14"
    (tmp_path / ".CHG-14.reserved").mkdir()  # reserved by another session, folder not created yet
    assert next_change_id(tmp_path) == "CHG-15"


def test_new_task_ids_and_what_the_person_types():
    from swfactory.app.design.design import full_id, slugify
    design = VALID.replace("CHG-0012-01", "CHG-12.1").replace("CHG-0012-02", "CHG-12.2").replace("CHG-0012", "CHG-12")
    assert [t["id"] for t in parse_design(design, "CHG-12", KNOWN)["tasks"]] == ["CHG-12.1", "CHG-12.2"]
    assert any("id must be CHG-12.N" in e for e in errors_of(design.replace("CHG-12.1", "CHG-12.01"), "CHG-12"))
    assert [full_id(t) for t in ("12", "12.1", "chg-12.1", "CHG-0012-01", "x")] == \
        ["CHG-12", "CHG-12.1", "CHG-12.1", "CHG-0012-01", "x"]
    assert slugify("Añadir café") == "anadir-cafe"
    assert slugify("Add the recurrence model and validation") == "add-recurrence-model-validation"


def replace(old, new, text=VALID):
    assert old in text
    return text.replace(old, new)


def test_missing_tasks_section():
    assert any("## Tasks" in e for e in errors_of(VALID.split("## Tasks")[0]))


def test_tasks_section_without_yaml_block():
    text = VALID.split("```yaml")[0] + "\n## Risks and open questions\n"
    assert any("yaml" in e for e in errors_of(text))


def test_malformed_yaml():
    assert any("YAML" in e for e in errors_of(replace("  title: Add recurrence", "  title: [unclosed")))


def test_block_is_not_a_list():
    text = VALID.split("```yaml")[0] + "```yaml\nid: CHG-0012-01\n```\n"
    assert any("list" in e for e in errors_of(text))


@pytest.mark.parametrize("field", ["title", "depends_on", "complexity", "review", "acceptance"])
def test_missing_required_field(field):
    lines = [line for line in VALID.splitlines(keepends=True)]
    start = next(i for i, line in enumerate(lines) if line.startswith("- id: CHG-0012-02"))
    for i in range(start, len(lines)):
        if lines[i].strip().startswith(f"{field}:"):
            del lines[i]
            if field == "acceptance":
                del lines[i]
            break
    details = errors_of("".join(lines))
    assert any(field in e and "CHG-0012-02" in e for e in details)


def test_unknown_field():
    text = replace("  complexity: complex", "  complexity: complex\n  owner: x")
    assert any("owner" in e for e in errors_of(text))


def test_invalid_values():
    text = replace("complexity: normal", "complexity: huge")
    text = replace("review: [quality, conformance]", "review: [quality, style]", text)
    text = replace('scope: ["src/bookings/**", "tests/bookings/**"]', "scope: src/bookings", text)
    details = errors_of(text)
    assert any("complexity" in e and "huge" in e for e in details)
    assert any("review" in e and "style" in e for e in details)
    assert any("scope" in e for e in details)


@pytest.mark.parametrize("value", ["true", "false", "[]", "[conformance]"])
def test_review_is_true_false_or_an_old_list(value):
    tasks_ = parse_design(replace("review: [quality]", f"review: {value}"), "CHG-0012", KNOWN)["tasks"]
    assert tasks_[0]["review"] == yaml.safe_load(value)


def test_bad_task_ids():
    text = replace("- id: CHG-0012-02", "- id: CHG-0099-02")
    assert any("CHG-0099-02" in e for e in errors_of(text))
    text = replace("- id: CHG-0012-02", "- id: CHG-0012-01")
    assert any("duplicated" in e for e in errors_of(text))
    text = replace("- id: CHG-0012-02", "- id: CHG-0012-2")
    assert any("CHG-0012-2" in e for e in errors_of(text))


def test_unknown_dependency():
    details = errors_of(VALID, known=set())
    assert any("CHG-0007-03" in e for e in details)


def test_dependency_cycle():
    text = replace("depends_on: []", "depends_on: [CHG-0012-02]")
    assert any("cycle" in e for e in errors_of(text))


def test_self_dependency_is_a_cycle():
    text = replace("depends_on: []", "depends_on: [CHG-0012-01]")
    assert any("cycle" in e for e in errors_of(text))


def test_criterion_without_task():
    text = replace("    AC-03: \"pytest tests/integration/test_calendar.py\"\n", "    AC-02: manual\n")
    assert any("AC-03" in e and "no task" in e for e in errors_of(text))


def test_task_criterion_not_in_the_list():
    text = replace("    AC-02: manual\n", "    AC-02: manual\n    AC-09: manual\n")
    assert any("AC-09" in e for e in errors_of(text))


def test_bad_acceptance_values():
    text = replace("    AC-02: manual\n", "    AC-02: \"\"\n")
    text = replace("    AC-01: \"pytest", "    AC1: \"pytest", text)
    details = errors_of(text)
    assert any("AC-02" in e for e in details)
    assert any("AC1" in e for e in details)


@pytest.mark.parametrize("command", [
    "pytest tests/x.py | tee out.txt", "make build && make test", "test -f a; test -f b", "pytest > out.txt",
    "ls tests/*.py", "echo $HOME", "test -n `date`", "grep 'unclosed",
])
def test_acceptance_commands_that_need_a_shell_are_refused(command):
    text = replace('"pytest tests/bookings/test_recurrence.py::test_weekly"', repr(command))
    details = errors_of(text)
    assert any(e.startswith("CHG-0012-01: AC-01 ") for e in details), details


@pytest.mark.parametrize("command", [
    "pytest tests/x.py::test_a -k 'a or b'", 'python -c "import sys; sys.exit(0 if 2 > 1 else 1)"',
    "bash -c 'pytest -q | grep passed && test -f out.txt'", "grep -q 'end$' notes.txt", 'npm test -- --grep "a b"',
])
def test_acceptance_commands_without_shell_syntax_are_accepted(command):
    assert command_problem(command) is None


@pytest.mark.skipif(sys.platform == "win32", reason="a backslash is not an escape on Windows")
def test_an_escaped_operator_is_text():
    assert command_problem("grep -E foo\\|bar notes.txt") is None


def test_acceptance_programs_not_found_are_warned(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/check.sh").write_text("#!/bin/sh\n")
    (tmp_path / "scripts/check.sh").chmod(0o755)
    tasks = [{"id": "CHG-1.1", "acceptance": {
        "AC-01": "python -c 'print(1)'", "AC-02": "manual", "AC-03": "scripts/check.sh --fast",
        "AC-04": "The calendar shows four occurrences", "AC-05": "no-such-tool-xyz run"}}]
    warnings = command_warnings(tasks, tmp_path)
    assert len(warnings) == 2
    assert warnings[0].startswith("CHG-1.1: AC-04 runs 'The', which is not found here")
    assert "AC-05 runs 'no-such-tool-xyz'" in warnings[1]


def test_no_acceptance_criteria_section():
    text = VALID.replace("## Acceptance criteria", "## Criteria")
    assert any("Acceptance criteria" in e for e in errors_of(text))


def test_crlf_design_parses():
    assert len(parse_design(VALID.replace("\n", "\r\n"), "CHG-0012", KNOWN)["tasks"]) == 2


def test_a_task_cannot_choose_how_it_merges():
    text = VALID.replace("  complexity: normal\n", "  complexity: normal\n  integrate: merge\n", 1)
    assert any("integrate" in e for e in errors_of(text))


def tasks_with(scopes, depends=None):
    depends = depends or {}
    return [{"id": f"CHG-0012-0{n}", "scope": scope, "depends_on": depends.get(n, [])}
            for n, scope in enumerate(scopes, start=1)]


def test_overlapping_scopes_without_a_dependency_are_flagged():
    warnings = scope_overlaps(tasks_with([["src/bookings/**"], ["src/bookings/sync.py", "docs/**"]]))
    assert len(warnings) == 1
    assert "CHG-0012-01 and CHG-0012-02 may touch the same files" in warnings[0]


@pytest.mark.parametrize(("scopes", "depends"), [
    ([["src/bookings/**"], ["src/bookings/**"]], {2: ["CHG-0012-01"]}),  # ordered: fine
    ([["src/a/**"], ["src/b/**"]], {}),  # disjoint
    ([["src/**"], ["src/x.py"], ["src/y.py"]], {2: ["CHG-0012-01"], 3: ["CHG-0012-02"]}),  # transitive
])
def test_no_warning_when_ordered_or_disjoint(scopes, depends):
    assert scope_overlaps(tasks_with(scopes, {k: [f"CHG-0012-0{d[-1]}" for d in v] for k, v in depends.items()})) \
        == []


def test_an_acceptance_criterion_without_text_is_refused():
    details = errors_of(VALID.replace("- AC-03: Given a sync, when it fails, then it retries — verified by: test",
                                      "- AC-03:"))
    assert "AC-03 has no text" in details


def test_a_criterion_a_review_would_not_find_is_not_approved():
    # `AC-03 :` is not an AC line for the review, so the design must not count it either
    details = errors_of(VALID.replace("- AC-03:", "- AC-03 :"))
    assert any("AC-03 is not in '## Acceptance criteria'" in e for e in details), details


@pytest.mark.skipif(sys.platform == "win32", reason="a backslash is not an escape on Windows")
def test_an_escaped_quote_stays_inside_double_quotes():
    assert command_problem('bash -c "echo \\"a|b\\""') is None
    assert command_problem('bash -c "echo \\" | cat"') is None  # the quote is escaped: the pipe is still quoted
    assert command_problem('bash -c "echo a" | cat') is not None


def test_a_repeated_acceptance_key_is_refused():
    text = VALID.replace("    AC-02: manual\n", "    AC-02: manual\n    AC-02: \"pytest -q\"\n")
    details = errors_of(text)
    assert any("duplicate key 'AC-02'" in e for e in details), details


def test_a_task_may_have_a_brief_and_a_design_without_one_stays_valid():
    assert "brief" not in parse_design(VALID, "CHG-0012", KNOWN)["tasks"][0]
    brief = "  brief: |\n    Read x.py first.\n    Copy y.\n"
    briefed = VALID.replace("  complexity: normal\n", "  complexity: normal\n" + brief, 1)
    assert parse_design(briefed, "CHG-0012", KNOWN)["tasks"][0]["brief"] == "Read x.py first.\nCopy y.\n"
    errors = errors_of(VALID.replace("  complexity: normal\n", "  complexity: normal\n  brief: \"\"\n", 1))
    assert any("brief must be a non-empty text" in e for e in errors)


def test_brief_warnings_name_the_tasks_without_one():
    tasks = parse_design(VALID, "CHG-0012", KNOWN)["tasks"]
    assert [w.split(":")[0] for w in brief_warnings(tasks)] == ["CHG-0012-01", "CHG-0012-02"]
    assert brief_warnings([{**t, "brief": "x"} for t in tasks]) == []


def test_task_sections_are_the_goal_the_task_criteria_and_the_paragraphs_that_name_it():
    text = VALID.replace("Store a rule.", "Store a rule.\n\nCHG-0012-02 retries the sync.\n\nUnrelated.").replace(
        "`src/bookings/`.", "`src/bookings/` holds the model.\n\nThe calendar lives in `src/other/`.")
    first, second = parse_design(text, "CHG-0012", KNOWN)["tasks"]
    found = task_sections(text, first)
    assert found["Goal and scope"] == "Weekly recurrence."
    assert found["Acceptance criteria"].splitlines() == [
        "- AC-01: Given a weekly booking, when it is saved, then 4 occurrences exist — verified by: test",
        "- AC-02: Given the calendar, when synced, then occurrences appear — verified by: manual step"]
    assert found["Implementation notes"] == "`src/bookings/` holds the model."  # its scope; not src/other
    assert "Approach" not in found  # no paragraph names it
    assert task_sections(text, second)["Approach"] == "CHG-0012-02 retries the sync."


def test_a_task_may_set_ci_checks_local():
    local = VALID.replace("  complexity: normal\n", "  complexity: normal\n  ci_checks: local\n", 1)
    assert parse_design(local, "CHG-0012", KNOWN)["tasks"][0]["ci_checks"] == "local"
    errors = errors_of(local.replace("ci_checks: local", "ci_checks: skip"))
    assert any("ci_checks 'skip' must be 'local'" in e for e in errors)


def test_a_windows_path_ending_in_a_backslash_is_a_valid_command(monkeypatch):
    """#575: register read it as POSIX shell text (an open quote), while verify runs it."""
    from swfactory.core import system

    monkeypatch.setattr(system, "WINDOWS", True)
    assert command_problem('python "C:\\my dir\\"') is None
