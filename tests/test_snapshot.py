"""The fixture snapshot (conftest) works on every OS: Git leaves objects and a worktree's `.git`
file read-only on Windows, and the restore must still replace and rewrite them."""

import json
import subprocess
from pathlib import Path

from conftest import restore_snapshot, save_snapshot

from swfactory.store import runs


def git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def test_a_snapshot_with_a_worktree_restores_twice(tmp_path_factory):
    first = tmp_path_factory.mktemp("first")
    project = first / "project"
    project.mkdir()
    git("init", "-q", "-b", "main", cwd=project)
    (project / "a.txt").write_text(str(first), encoding="utf-8")
    git("add", "a.txt", cwd=project)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "a", cwd=project)
    git("worktree", "add", "-q", str(first / "wt"), "-b", "wt", cwd=project)
    snapshots = tmp_path_factory.mktemp("snapshots")
    save_snapshot(snapshots, "s", first)
    for path in (snapshots / "s").rglob("*"):  # as Git leaves them on Windows; copies keep the mode
        if path.is_file():
            path.chmod(0o444)
    second = tmp_path_factory.mktemp("second")
    for _ in range(2):  # the second restore replaces the read-only files of the first
        assert restore_snapshot(snapshots, "s", second)
    assert (second / "project" / "a.txt").read_text(encoding="utf-8") == str(second)
    assert second.as_posix() in Path(second / "wt" / ".git").read_text(encoding="utf-8").replace("\\", "/")


def test_the_agents_of_an_old_copy_count_as_opened_now(tmp_path):
    """A slow run of the suite copies a snapshot minutes after it was made."""
    first, second, snapshots = tmp_path / "one", tmp_path / "two", tmp_path / "snapshots"
    runs_dir = first / "project" / ".factory" / "state" / "runs"
    for folder in (runs_dir, second, snapshots):
        folder.mkdir(parents=True)
    old = {"id": "r", "status": "created", "created_at": "2026-01-01T00:00:00Z", "opened_at": None}
    (runs_dir / "r.json").write_text(json.dumps(old), encoding="utf-8")
    assert runs.liveness(old) == "finished"
    save_snapshot(snapshots, "s", first)
    assert restore_snapshot(snapshots, "s", second)
    assert runs.liveness(runs.read(second / "project" / ".factory" / "state", "r")) == "unknown"


def test_the_approved_project_is_built_once_per_worker(project, snapshots):
    assert (snapshots / "project" / "project" / ".factory" / "state").is_dir()
