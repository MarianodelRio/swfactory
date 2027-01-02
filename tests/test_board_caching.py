"""Counting and invalidation tests for catalog reuse, awaiting-design, page, and detail caching."""

import gzip
import http.client
import json
import urllib.parse

import yaml
from conftest import CHANGE, FOLDER, TASK, project  # noqa: F401
from test_board import live  # noqa: F401
from test_board_speed import collect, home, twenty, twenty_tasks_design  # noqa: F401

from swfactory.app import task_context
from swfactory.app.task import catalog as task_catalog
from swfactory.app.task import status as task_status
from swfactory.board import changes as board_changes
from swfactory.board import collect as board_collect
from swfactory.board import daemon
from swfactory.board import page as board_page
from swfactory.domain import design_parse
from swfactory.store import config, designs
from swfactory.store.state import TaskStore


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
