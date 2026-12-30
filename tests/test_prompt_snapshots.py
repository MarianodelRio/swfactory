"""Golden snapshot tests for rendered reviewer prompts and short agent messages."""

from __future__ import annotations

import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from swfactory.adapters import git
from swfactory.adapters.agents.antigravity import Antigravity
from swfactory.app import task_context
from swfactory.app.agents import run_control, spawn
from swfactory.app.review import prompt as review_prompt
from swfactory.app.review import status as review_status
from swfactory.app.task import resume
from swfactory.app.task_context import Context
from swfactory.store.state import TaskStore

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "prompts"


def _normalize(text: str, tmp_path: Path) -> str:
    resolved = str(tmp_path.resolve())
    raw = str(tmp_path)
    out = text.replace(resolved, "<TMP>").replace(raw, "<TMP>")
    # Ensure forward slashes inside <TMP> paths on Windows so snapshots match across OSes.
    if "\\" in out:
        out = out.replace("<TMP>\\", "<TMP>/")
        lines = []
        for line in out.splitlines(keepends=True):
            if "<TMP>/" in line:
                prefix, rest = line.split("<TMP>/", 1)
                head, sep, tail = rest.partition(" ")
                line = f"{prefix}<TMP>/{head.replace(chr(92), '/')}{sep}{tail}"
            lines.append(line)
        out = "".join(lines)
    return out


def _base_task() -> dict:
    return {
        "id": "CHG-0012.1",
        "change": "CHG-0012",
        "title": "Add widget endpoint",
        "design": ".factory/changes/CHG-0012/design.md",
    }


def _base_run() -> dict:
    return {
        "id": "R-0001",
        "commit": "abc1234",
        "base_commit": "base000",
        "design_snapshot": "evidence/CHG-0012.1/design-1234567890ab.md",
        "requirements": {
            "AC-01": "GET /widget returns 200 with JSON payload",
            "AC-02": "Invalid input returns 400",
        },
        "acceptance_status": {"AC-01": "verified", "AC-02": "pending"},
        "acceptance_evidence": {"AC-01": "evidence/CHG-0012.1/test.txt"},
        "evidence": ["evidence/CHG-0012.1/test.txt", "evidence/CHG-0012.1/lint.txt"],
        "previous_findings": {},
    }


def _setup_ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, instructions: list[str] | None = None) -> Context:
    state_root = tmp_path / ".factory" / "state"
    snapshot_path = state_root / "evidence" / "CHG-0012.1" / "design-1234567890ab.md"
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_text(
        "# CHG-0012\n\n"
        "## Acceptance criteria\n"
        "- AC-01: GET /widget returns 200 with JSON payload\n"
        "- AC-02: Invalid input returns 400\n"
        "- AC-03: Widget is persisted across restarts\n",
        encoding="utf-8",
    )
    store = TaskStore(state_root)
    ctx = Context(tmp_path, store)

    cfg = {
        "language": {"person": "en"},
        "review": {"instructions": instructions or []},
    }
    monkeypatch.setattr(task_context, "task_config", lambda _ctx: cfg)
    monkeypatch.setattr(
        git,
        "diff_stat",
        lambda start, commit, cwd: " src/widget.py | 12 ++++++++++++\n 1 file changed, 12 insertions(+)",
    )
    monkeypatch.setattr(git, "run", lambda args, cwd: f"abc1234 Implement widget ({args[0]})")
    monkeypatch.setattr(git, "commits_files", lambda commits, cwd: ["src/models.py", "src/db.py"])
    monkeypatch.setattr(
        review_status,
        "other_tasks",
        lambda task, _ctx: [{"id": "CHG-0012.0", "title": "Add widget model"}],
    )
    monkeypatch.setattr(
        store,
        "read_task",
        lambda task_id: {"task": task_id, "commits": ["def5678"]},
    )
    return ctx


def _render_reviewer(variant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    ctx = _setup_ctx(
        tmp_path,
        monkeypatch,
        instructions=[".factory/review.md"] if variant == "deferred_and_findings" else None,
    )
    task = _base_task()
    run = _base_run()
    previous = None

    if variant == "full":
        pass
    elif variant == "delta":
        run["delta"] = {"from_run": "R-0001", "from_commit": "prev111"}
        run["id"] = "R-0002"
        previous = {"verdict": "fail"}
    elif variant == "delta_incoming":
        run["delta"] = {
            "from_run": "R-0001",
            "from_commit": "prev111",
            "incoming": ["src/widget.py", "src/routes.py"],
        }
        run["id"] = "R-0002"
        previous = {"verdict": "pass"}
    elif variant == "empty_diff":
        run["empty_diff"] = True
    elif variant == "integration":
        run["integration"] = True
    elif variant == "deferred_and_findings":
        run["acceptance_status"]["AC-02"] = "deferred"
        run["previous_findings"] = {
            "R-0001.F1": {
                "id": "R-0001.F1",
                "severity": "major",
                "status": "open",
                "file": "src/widget.py",
                "line": 42,
                "problem": "Missing validation on empty name",
            },
            "R-0001.F2": {
                "id": "R-0001.F2",
                "severity": "minor",
                "status": "resolved",
                "file": "src/widget.py",
                "line": 10,
                "problem": "Already fixed",
            },
        }
    elif variant == "antigravity":
        run["agent"] = "antigravity"
    else:
        raise ValueError(f"Unknown variant: {variant}")

    rendered = review_prompt._prompt(task, run, previous, tmp_path, ctx)
    return _normalize(rendered, tmp_path)


def _render_short_messages() -> str:
    provider = Antigravity()
    sections = [
        ("RESUME_LEAD", resume.RESUME_LEAD.format(task="CHG-0012.1")),
        ("RESUME_INTERRUPTED", resume.RESUME_INTERRUPTED.format(task="CHG-0012.1")),
        ("RESUME_REVIEWER", resume.RESUME_REVIEWER.format(review="R-0001", task="CHG-0012.1")),
        ("RELAUNCHED", resume.RELAUNCHED.format(attempt=2, time="2026-01-01T00:00:00Z", task="CHG-0012.1")),
        ("frame_reply.answer", run_control.frame_reply("answer", "run-1", "Yes, proceed.")),
        ("frame_reply.changes", run_control.frame_reply("changes", "run-1", "Rename the flag.")),
        ("frame_reply.note", run_control.frame_reply("note", "run-1", "Design updated.")),
        ("person_language_note.en", spawn.person_language_note({"language": {"person": "en"}})),
        ("person_language_note.es", spawn.person_language_note({"language": {"person": "es"}})),
    ]
    for role in ("lead", "designer", "analyst", "reviewer", "design_critic", "planner"):
        note = provider.prompt_note(role)
        sections.append((f"antigravity.prompt_note.{role}", "<None>" if note is None else note))
    return "\n\n".join(f"=== {name} ===\n{body}" for name, body in sections) + "\n"


REVIEWER_VARIANTS = [
    "full",
    "delta",
    "delta_incoming",
    "empty_diff",
    "integration",
    "deferred_and_findings",
    "antigravity",
]


@pytest.mark.parametrize("variant", REVIEWER_VARIANTS)
def test_reviewer_prompt_matches_golden(variant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    actual = _render_reviewer(variant, tmp_path, monkeypatch)
    expected = (FIXTURES / f"reviewer_{variant}.txt").read_text(encoding="utf-8")
    assert actual == expected


def test_short_messages_match_golden():
    actual = _render_short_messages()
    expected = (FIXTURES / "short_messages.txt").read_text(encoding="utf-8")
    assert actual == expected


def write_all() -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    mp = pytest.MonkeyPatch()
    try:
        with TemporaryDirectory() as td:
            tmp_path = Path(td)
            for variant in REVIEWER_VARIANTS:
                text = _render_reviewer(variant, tmp_path, mp)
                (FIXTURES / f"reviewer_{variant}.txt").write_text(text, encoding="utf-8")
        (FIXTURES / "short_messages.txt").write_text(_render_short_messages(), encoding="utf-8")
    finally:
        mp.undo()


if __name__ == "__main__":
    if "--write" not in sys.argv:
        raise SystemExit("Pass --write to regenerate tests/fixtures/prompts/*.txt")
    write_all()
