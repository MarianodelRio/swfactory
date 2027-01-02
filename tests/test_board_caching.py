"""Counting and invalidation tests for catalog reuse, awaiting-design, page, design, timeline, and detail caching."""

import gzip
import http.client
import json
import os
import urllib.parse
from pathlib import Path

import pytest
import yaml
from conftest import CHANGE, FOLDER, TASK, project  # noqa: F401
from test_board import live  # noqa: F401
from test_board_speed import collect, home, twenty, twenty_tasks_design  # noqa: F401

from swfactory.app import task_context
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import status as task_status
from swfactory.board import changes as board_changes
from swfactory.board import collect as board_collect
from swfactory.board import daemon, details, timeline
from swfactory.board import page as board_page
from swfactory.core.output import FactoryError
from swfactory.domain import design_parse
from swfactory.store import config, designs
from swfactory.store.state import TaskStore

_TASK = "CHG-0007-01"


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


def _change(root: Path, change_id: str, body: str) -> task_context.Context:
    folder = root / ".factory" / "changes" / change_id
    folder.mkdir(parents=True)
    (folder / "design.md").write_text(body, encoding="utf-8")
    return task_context.Context(root, TaskStore(root / ".factory" / "state"))


def _design_body(title: str) -> str:
    task = f"- id: CHG-0007-01\n  title: {title}\n  depends_on: []\n  complexity: normal\n  review: true\n"
    return f"# CHG-0007 — {title}\n\n## Goal and scope\n\n{title}.\n\n## Tasks\n```yaml\n{task}```\n"


def test_design_text_is_cached_until_design_md_changes(tmp_path, monkeypatch):
    details._design_cache.clear()
    ctx = _change(tmp_path, "CHG-0007", _design_body("Ship the cache"))
    reads = 0
    real = designs.read_change_meta

    def counted(folder):
        nonlocal reads
        reads += 1
        return real(folder)

    monkeypatch.setattr(designs, "read_change_meta", counted)
    first = details.design_text(ctx, "chg-0007")
    second = details.design_text(ctx, "CHG-0007")
    assert second == first and reads == 1
    assert first["summary"]["tasks"][0]["id"] == "CHG-0007-01"

    design = tmp_path / ".factory" / "changes" / "CHG-0007" / "design.md"
    design.write_text(_design_body("Ship the cache again"), encoding="utf-8")
    third = details.design_text(ctx, "CHG-0007")
    assert reads == 2 and "again" in third["markdown"] and third != first

    design.unlink()
    with pytest.raises(FactoryError):
        details.design_text(ctx, "CHG-0007")


def test_design_text_cache_does_not_cross_change_directories(tmp_path):
    details._design_cache.clear()
    left = _change(tmp_path / "left", "CHG-0007", _design_body("alpha title"))
    right = _change(tmp_path / "right", "CHG-0007", _design_body("beta title!"))
    # Same length and the same stamp would collide if the key were only the change id.
    paths = (left.changes_dir / "CHG-0007" / "design.md", right.changes_dir / "CHG-0007" / "design.md")
    assert paths[0].stat().st_size == paths[1].stat().st_size
    for path in paths:
        _same_stamp(path)
    assert "alpha" in details.design_text(left, "CHG-0007")["markdown"]
    assert "beta" in details.design_text(right, "CHG-0007")["markdown"]
    assert "alpha" in details.design_text(left, "CHG-0007")["markdown"]


def _same_stamp(path: Path) -> None:
    """Give `path` a fixed mtime so two files can share a `(mtime_ns, size)` stamp."""
    stamp = 1_700_000_000_000_000_000
    os.utime(path, ns=(stamp, stamp))


def _task_files(state: Path, task_id: str, events: list[str]) -> Path:
    state.mkdir(parents=True, exist_ok=True)
    (state / f"{task_id}.json").write_text("{}", encoding="utf-8")
    path = state / f"{task_id}.events.jsonl"
    path.write_text("".join(events), encoding="utf-8")
    return path


def _note(text: str, at: str = "2026-06-01T00:00:00Z") -> str:
    return json.dumps({"at": at, "event": "note", "state": {"notes": [{"text": text, "at": at}]}}) + "\n"


def test_timeline_is_cached_until_the_events_file_changes(tmp_path, monkeypatch):
    timeline._timeline_cache.clear()
    state = tmp_path / "state"
    path = _task_files(state, _TASK, [_note("first note")])
    reads = 0
    real_open = Path.open

    def counted_open(self, mode="r", *args, **kwargs):
        nonlocal reads
        if self == path:
            reads += 1
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counted_open)
    first = timeline.task_timeline(state, _TASK)
    opened = reads
    second = timeline.task_timeline(state, _TASK)
    assert second == first and reads == opened and "first note" in json.dumps(first)

    path.write_text(path.read_text(encoding="utf-8") + _note("second note", "2026-06-01T00:01:00Z"), encoding="utf-8")
    after_write = reads
    third = timeline.task_timeline(state, _TASK)
    assert reads > after_write and "second note" in json.dumps(third)


def test_timeline_cache_is_per_state_directory_even_with_the_same_stamp(tmp_path):
    timeline._timeline_cache.clear()
    left = _task_files(tmp_path / "a", _TASK, [_note("alpha note!")])
    right = _task_files(tmp_path / "b", _TASK, [_note("beta note!!")])
    assert left.stat().st_size == right.stat().st_size
    _same_stamp(left)
    _same_stamp(right)
    assert "alpha" in json.dumps(timeline.task_timeline(left.parent, _TASK))
    assert "beta" in json.dumps(timeline.task_timeline(right.parent, _TASK))


def test_timeline_tails_a_long_log_and_still_masks_secrets(tmp_path, monkeypatch):
    timeline._timeline_cache.clear()
    secret = "sk-ant-api03-" + "a" * 32
    marker = "PREFIX-MARKER-" + ("x" * 2_000_000)
    lines = [marker + "\n"]
    lines.extend(_note(f"old {i}") for i in range(520))
    lines.append(_note(f"see {secret}", "2026-06-02T00:00:00Z"))
    state = tmp_path / "state"
    path = _task_files(state, _TASK, lines)
    size = path.stat().st_size
    read_bytes = 0
    real_open = Path.open

    def counting_open(self, mode="r", *args, **kwargs):
        handle = real_open(self, mode, *args, **kwargs)
        if self != path:
            return handle

        class _Count:
            def read(self, n=-1):
                nonlocal read_bytes
                data = handle.read(n)
                read_bytes += len(data)
                return data

            def seek(self, *seek_args, **seek_kwargs):
                return handle.seek(*seek_args, **seek_kwargs)

            def __enter__(self):
                return self

            def __exit__(self, *exit_args):
                handle.close()
                return False

        return _Count()

    monkeypatch.setattr(Path, "open", counting_open)
    found = timeline.task_timeline(state, _TASK)
    dumped = json.dumps(found)
    assert found["truncated"] is True and marker not in dumped and secret not in dumped
    assert "[redacted]" in dumped
    assert read_bytes < size // 2


def test_repo_language_and_page_encoded_caching(tmp_path, monkeypatch):
    board_page._LANG_CACHE.clear()
    board_page._cached_page.cache_clear()

    load_calls = 0
    real_load = config.load_config

    def counted_load(*args, **kwargs):
        nonlocal load_calls
        load_calls += 1
        return real_load(*args, **kwargs)

    monkeypatch.setattr(config, "load_config", counted_load)

    # Missing config.toml is cached for None stamp
    assert board_page.repo_language(tmp_path) == "en"
    assert board_page.repo_language(tmp_path) == "en"
    assert load_calls == 1

    # Creating config.toml invalidates cache and loads once
    cfg_path = tmp_path / ".factory" / "config.toml"
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text('[language]\nartifacts = "es"\n', encoding="utf-8")
    assert board_page.repo_language(tmp_path) == "es"
    assert board_page.repo_language(tmp_path) == "es"
    assert load_calls == 2

    # Updating config.toml (changing size/mtime) invalidates cache
    cfg_path.write_text('[language]\nartifacts = "en"\n# updated\n', encoding="utf-8")
    assert board_page.repo_language(tmp_path) == "en"
    assert load_calls == 3

    # page_encoded caches (raw, gz, etag) per (lang, token)
    page_calls = 0
    real_page = board_page.page

    def counted_page(*args, **kwargs):
        nonlocal page_calls
        page_calls += 1
        return real_page(*args, **kwargs)

    monkeypatch.setattr(board_page, "page", counted_page)
    raw1, gz1, etag1 = board_page.page_encoded(token="tok-a", lang="es")
    raw2, gz2, etag2 = board_page.page_encoded(token="tok-a", lang="es")
    assert (raw1, gz1, etag1) == (raw2, gz2, etag2)
    assert page_calls == 1
    assert gzip.decompress(gz1) == raw1
    assert etag1.startswith('"') and etag1.endswith('"')

    raw3, gz3, etag3 = board_page.page_encoded(token="tok-b", lang="es")
    assert page_calls == 2
    assert etag3 != etag1 and raw3 != raw1 and gzip.decompress(gz3) == raw3


def test_server_caches_and_gzips_page_and_gzips_detail_routes(live):  # noqa: F811
    url, token, state = live
    TaskStore(state).update_task(TASK, lambda s: s, "claimed")
    parsed = urllib.parse.urlparse(url)
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=10)
    try:
        # GET / with gzip
        conn.request("GET", "/", headers={"Accept-Encoding": "gzip"})
        resp = conn.getresponse()
        raw_gz = resp.read()
        assert resp.status == 200
        assert resp.getheader("Content-Encoding") == "gzip"
        assert resp.getheader("Vary") == "Accept-Encoding"
        assert resp.getheader("Cache-Control") == "no-cache"
        etag = resp.getheader("ETag")
        assert etag
        assert int(resp.getheader("Content-Length") or "0") == len(raw_gz)

        # GET / with If-None-Match -> 304
        conn.request("GET", "/", headers={"Accept-Encoding": "gzip", "If-None-Match": etag})
        resp304 = conn.getresponse()
        body304 = resp304.read()
        assert resp304.status == 304 and body304 == b""
        assert resp304.getheader("ETag") == etag
        assert resp304.getheader("Cache-Control") == "no-cache"
        assert resp304.getheader("Vary") == "Accept-Encoding"

        # GET / without gzip -> identical HTML
        conn.request("GET", "/", headers={"Accept-Encoding": "identity"})
        resp_plain = conn.getresponse()
        raw_plain = resp_plain.read()
        assert resp_plain.status == 200
        assert resp_plain.getheader("Content-Encoding") is None
        assert resp_plain.getheader("Vary") == "Accept-Encoding"
        assert resp_plain.getheader("ETag") == etag
        assert gzip.decompress(raw_gz) == raw_plain

        # Detail routes: /api/design, /api/tokens, /api/timeline support gzip
        for path, hdrs in (
            (f"/api/design?change={CHANGE}", {}),
            (f"/api/tokens?task={TASK}", {daemon.TOKEN_HEADER: token}),
            (f"/api/timeline?task={TASK}", {daemon.TOKEN_HEADER: token}),
        ):
            conn.request("GET", path, headers={**hdrs, "Accept-Encoding": "gzip"})
            r_gz = conn.getresponse()
            b_gz = r_gz.read()
            assert r_gz.status == 200, path
            assert r_gz.getheader("Content-Encoding") == "gzip", path
            assert r_gz.getheader("Vary") == "Accept-Encoding", path

            conn.request("GET", path, headers={**hdrs, "Accept-Encoding": "identity"})
            r_id = conn.getresponse()
            b_id = r_id.read()
            assert r_id.status == 200, path
            assert r_id.getheader("Content-Encoding") is None, path
            assert r_id.getheader("Vary") == "Accept-Encoding", path
            assert json.loads(gzip.decompress(b_gz)) == json.loads(b_id), path
    finally:
        conn.close()
