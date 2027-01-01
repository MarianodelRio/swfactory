"""The fixture snapshot (conftest) works on every OS: Git leaves objects and a worktree's `.git`
file read-only on Windows, and the restore must still replace and rewrite them."""

import json
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from conftest import build_once, restore_snapshot, save_snapshot

from swfactory.store import runs


def git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.mark.integration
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
    old = {"id": "r", "status": "created", "created_at": "2026-01-01T00:00:00Z", "opened_at": None,
           "subject": {"kind": "task", "id": "T-1"}}
    (runs_dir / "r.json").write_text(json.dumps(old), encoding="utf-8")
    assert runs.liveness(old) == "finished"
    save_snapshot(snapshots, "s", first)
    assert restore_snapshot(snapshots, "s", second)
    assert runs.liveness(runs.read(second / "project" / ".factory" / "state", "r")) == "unknown"


def test_racing_workers_build_a_snapshot_once_and_all_get_it_whole(tmp_path):
    """Contenders for one name, as xdist workers are: one builds, the rest wait and copy all of it."""
    workers, snapshots = 4, tmp_path / "snapshots"
    snapshots.mkdir()
    start, builds = threading.Barrier(workers), []

    def contend(number: int) -> list[str]:
        folder = tmp_path / f"worker{number}"
        root = folder / "project"
        root.mkdir(parents=True)

        def build() -> None:
            builds.append(number)
            for index in range(20):  # slow enough for the others to arrive while it is half built
                (root / f"{index}.txt").write_text(str(folder), encoding="utf-8")
                time.sleep(0.005)

        start.wait()
        with pytest.MonkeyPatch.context() as patch:
            patch.chdir = lambda path: None  # threads share one working directory
            build_once(snapshots, "s", folder, patch, root, build)
        return [(root / f"{index}.txt").read_text(encoding="utf-8") for index in range(20)]

    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(contend, range(workers)))
    assert len(builds) == 1
    assert results == [[str(tmp_path / f"worker{number}")] * 20 for number in range(workers)]


def test_the_approved_project_is_built_once_per_run(project, snapshots, worker_id, tmp_path_factory):
    assert (snapshots / "project" / "project" / ".factory" / "state").is_dir()
    if worker_id != "master":  # xdist workers share one folder, not one each
        assert snapshots == tmp_path_factory.getbasetemp().parent / "shared-snapshots"
