"""Unit tests for `swfactory.app.task.pr_body`."""

from __future__ import annotations

import re

import pytest

from swfactory.app.task import pr_body

pytestmark = pytest.mark.unit

DESIGN = """\
# Design

## Goal and scope

Add weekly recurrence.

## Acceptance criteria

- AC-01: Given a weekly booking, repeats every 7 days
- AC-02: Calendar renders the recurrence badge
- AC-03: Full suite passes in CI
- AC-04: Handles leap year edge cases
- AC-05: Rejects negative interval
"""


def _table_rows(body: str, heading: str = "Acceptance criteria") -> list[list[str]]:
    section = body.split(f"## {heading}\n", 1)[1].split("\n## ", 1)[0]
    table_lines = [line for line in section.splitlines() if line.startswith("|")]
    rows: list[list[str]] = []
    for line in table_lines:
        cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", line)[1:-1]]
        rows.append(cells)
    return rows


def test_acceptance_criteria_table_with_mixed_statuses() -> None:
    task = {
        "id": "CHG-0012-01",
        "change": "CHG-0012",
        "design": "design.md",
        "acceptance": {
            "AC-01": "pytest tests/test_a.py",
            "AC-02": "manual",
            "AC-03": {"check": "test-full"},
            "AC-04": "pytest tests/test_d.py",
            "AC-05": "pytest tests/test_e.py",
        },
    }
    state = {
        "acceptance": {
            "AC-01": {"status": "verified", "evidence": "runs/1/execution-1.txt", "commit": "1111111abcdef"},
            "AC-02": {"status": "verified", "evidence": "runs/1/AC-02.txt", "commit": None},
            "AC-03": {"status": "deferred", "evidence": "runs/1/execution-2.txt", "execution": "check:test-full"},
            "AC-05": {"status": "failed", "evidence": "runs/1/execution-3.txt", "commit": "2222222abcdef"},
        },
        "verification_runs": [
            {
                "id": "check:test-full",
                "command": "pytest -m slow",
                "checks": ["test-full"],
                "acceptance": ["AC-03"],
                "status": "ci",
                "commit": "1111111abcdef",
                "evidence": "runs/1/execution-2.txt",
            }
        ],
        "checks": {"status": "passed", "commit": "1111111abcdef"},
        "reviews": [],
    }
    body = pr_body.build(task, state, design_text=DESIGN)

    assert "runs/1/" not in body
    rows = _table_rows(body)
    assert rows[0] == ["Criterion", "How it was proved", "Result", "Commit"]
    assert rows[1] == ["---", "---", "---", "---"]
    assert rows[2] == [
        "**AC-01**: Given a weekly booking, repeats every 7 days",
        "`pytest tests/test_a.py`",
        "✓ verified",
        "`1111111`",
    ]
    assert rows[3] == ["**AC-02**: Calendar renders the recurrence badge", "manual", "✓ verified", ""]
    assert rows[4] == ["**AC-03**: Full suite passes in CI", "`pytest -m slow`", "deferred to CI", ""]
    assert rows[5] == ["**AC-04**: Handles leap year edge cases", "`pytest tests/test_d.py`", "pending", ""]
    assert rows[6] == ["**AC-05**: Rejects negative interval", "`pytest tests/test_e.py`", "failed", "`2222222`"]


def test_criterion_verified_on_older_commit() -> None:
    task = {
        "id": "CHG-0012-01",
        "change": "CHG-0012",
        "design": "design.md",
        "acceptance": {"AC-01": "pytest tests/test_a.py", "AC-02": "pytest tests/test_b.py"},
    }
    state = {
        "acceptance": {
            "AC-01": {"status": "verified", "evidence": "e1", "commit": "aaaaaaa1234567"},
            "AC-02": {"status": "verified", "evidence": "e2", "commit": "bbbbbbb7654321"},
        },
        "checks": {"status": "passed", "commit": "bbbbbbb7654321"},
        "reviews": [],
    }
    body = pr_body.build(task, state, design_text=DESIGN)
    rows = _table_rows(body)
    assert rows[2][3] == "`aaaaaaa`"
    assert rows[3][3] == "`bbbbbbb`"


def test_spanish_table_headers_and_results() -> None:
    task = {
        "id": "CHG-0012-01",
        "change": "CHG-0012",
        "design": "design.md",
        "acceptance": {
            "AC-01": "pytest tests/test_a.py",
            "AC-02": "manual",
            "AC-03": "pytest tests/test_c.py",
            "AC-04": "pytest tests/test_d.py",
        },
    }
    state = {
        "acceptance": {
            "AC-01": {"status": "verified", "evidence": "e1", "commit": "1111111abcdef"},
            "AC-02": {"status": "verified", "evidence": "e2"},
            "AC-03": {"status": "deferred", "evidence": "e3"},
        },
        "checks": None,
        "reviews": [],
    }
    body = pr_body.build(task, state, lang="es", design_text=DESIGN)
    rows = _table_rows(body, heading="Criterios de aceptación")
    assert rows[0] == ["Criterio", "Cómo se probó", "Resultado", "Commit"]
    assert rows[2][2] == "✓ verificado"
    assert rows[3][1:3] == ["manual", "✓ verificado"]
    assert rows[4][2] == "diferido a CI"
    assert rows[5][2] == "pendiente"


def test_pipes_and_long_commands_in_table_cells() -> None:
    long_cmd = "pytest tests/test_long.py -k 'alpha or beta' --tb=short " + " ".join(f"arg{i}" for i in range(15))
    pipe_cmd = "pytest -k 'a or b' | grep -v skip"
    design = """\
## Goal and scope

Pipe test.

## Acceptance criteria

- AC-01: Supports A | B mode
- AC-02: Runs long command
"""
    task = {
        "id": "CHG-0012-01",
        "change": "CHG-0012",
        "design": "design.md",
        "acceptance": {"AC-01": pipe_cmd, "AC-02": long_cmd},
    }
    state = {
        "acceptance": {
            "AC-01": {"status": "verified", "evidence": "e1", "commit": "abcdef1"},
            "AC-02": {"status": "verified", "evidence": "e2", "commit": "abcdef1"},
        },
        "checks": None,
        "reviews": [],
    }
    body = pr_body.build(task, state, design_text=design)
    rows = _table_rows(body)
    assert all(len(row) == 4 for row in rows)
    assert rows[2][0] == r"**AC-01**: Supports A \| B mode"
    assert rows[2][1] == r"`pytest -k 'a or b' \| grep -v skip`"
    assert rows[3][1] == f"`{long_cmd}`"


def test_named_verification_reference_resolves_command() -> None:
    task = {
        "id": "CHG-0012-01",
        "change": "CHG-0012",
        "design": "design.md",
        "verification": {"smoke": "python -m smoke"},
        "acceptance": {"AC-01": {"verification": "smoke"}},
    }
    state = {"acceptance": {"AC-01": {"status": "verified", "evidence": "e1", "commit": "1234567"}}, "reviews": []}
    body = pr_body.build(task, state, design_text=DESIGN)
    rows = _table_rows(body)
    assert rows[2][1] == "`python -m smoke`"
