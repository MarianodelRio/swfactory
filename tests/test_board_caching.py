"""Counting and invalidation tests for catalog reuse and awaiting-design caching."""

import yaml
from conftest import CHANGE, FOLDER
from test_board_speed import collect, home, twenty, twenty_tasks_design  # noqa: F401

from swfactory.app import task_context
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import status as task_status
from swfactory.board import changes as board_changes
from swfactory.board import collect as board_collect
from swfactory.domain import design_parse
from swfactory.store import designs


def test_other_tasks_builds_catalog_once_per_collect(twenty, home, monkeypatch):  # noqa: F811
    repo, store, _ = twenty
    tasks_file = repo.root / FOLDER / "tasks.yaml"
    data = yaml.safe_load(tasks_file.read_text(encoding="utf-8"))
    for task in data["tasks"]:
        task["review"] = False
    tasks_file.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    board_collect._rows.clear()
    task_catalog._catalog_cache.clear()
    catalog_calls = 0
    real_catalog = task_catalog.catalog

    def counted_catalog(*args, **kwargs):
        nonlocal catalog_calls
        catalog_calls += 1
        return real_catalog(*args, **kwargs)

    monkeypatch.setattr(task_catalog, "catalog", counted_catalog)
    collect(repo, home)
    assert catalog_calls == 1

    catalog_calls = 0
    ctx = task_context.Context(repo.root, store)
    task_status._status_read(ctx, False, [])
    assert catalog_calls == 1


def test_awaiting_design_caches_tasks_and_draft_until_files_change(twenty, home, monkeypatch):  # noqa: F811
    repo, _, _ = twenty
    await_dir = repo.root / ".factory" / "changes" / "CHG-0099"
    await_dir.mkdir(parents=True)
    design_file = await_dir / "design.md"
    design_file.write_text(twenty_tasks_design().replace(CHANGE, "CHG-0099"), encoding="utf-8")

    board_changes._changes_cache.clear()
    board_changes._approved_cache.clear()
    board_changes._draft_cache.clear()

    approved_calls = 0
    draft_calls = 0
    real_approved = designs.approved_task_ids
    real_draft = design_parse.draft

    def counted_approved(*args, **kwargs):
        nonlocal approved_calls
        approved_calls += 1
        return real_approved(*args, **kwargs)

    def counted_draft(*args, **kwargs):
        nonlocal draft_calls
        draft_calls += 1
        return real_draft(*args, **kwargs)

    monkeypatch.setattr(designs, "approved_task_ids", counted_approved)
    monkeypatch.setattr(design_parse, "draft", counted_draft)

    collect(repo, home)
    assert approved_calls == 2
    assert draft_calls == 1

    approved_calls = 0
    draft_calls = 0
    collect(repo, home)
    assert approved_calls == 0
    assert draft_calls == 0

    # Updating the awaiting design re-parses the draft without re-reading tasks.yaml
    design_file.write_text(design_file.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    collect(repo, home)
    assert approved_calls == 0
    assert draft_calls == 1

    # Updating an approved change's tasks.yaml re-reads that tasks.yaml and re-parses if task ids changed
    approved_calls = 0
    draft_calls = 0
    tasks_file = repo.root / FOLDER / "tasks.yaml"
    data = yaml.safe_load(tasks_file.read_text(encoding="utf-8"))
    data["tasks"].append({**data["tasks"][0], "id": f"{CHANGE}-99"})
    tasks_file.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    collect(repo, home)
    assert approved_calls == 1
    assert draft_calls == 1
