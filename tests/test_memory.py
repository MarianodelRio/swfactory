import json

import pytest

from swfactory.cli.dispatch import main


@pytest.fixture
def docs(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    (repo.root / "AGENTS.md").write_text("# AGENTS\n\nSee [conventions](docs/conventions.md).\n")
    (repo.root / "docs/decisions").mkdir(parents=True)
    (repo.root / "docs/conventions.md").write_text("# Conventions\n\nWe follow [0001](decisions/0001-use-x.md).\n")
    (repo.root / "docs/decisions/README.md").write_text(
        "# Decisions\n\n- [0001 — Use X](0001-use-x.md) — accepted\n")
    (repo.root / "docs/decisions/0001-use-x.md").write_text("# 0001 — Use X\n\nStatus: accepted\n")
    return repo


def check(capsys):
    code = main(["memory", "check", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    return out["data"]["findings"]


def test_clean_repo_has_no_findings(docs, capsys):
    assert check(capsys) == []


def test_agents_md_too_long(docs, capsys):
    (docs.root / "AGENTS.md").write_text("line\n" * 121)
    findings = check(capsys)
    assert [f["check"] for f in findings] == ["agents_md_size"]
    assert "121" in findings[0]["detail"]


def test_superseded_decision_still_cited(docs, capsys):
    (docs.root / "docs/decisions/0001-use-x.md").write_text("# 0001 — Use X\n\nStatus: superseded by 0002\n")
    (docs.root / "docs/decisions/0002-use-y.md").write_text("# 0002 — Use Y\n\nStatus: accepted\n")
    findings = check(capsys)
    assert [(f["check"], f["file"]) for f in findings] == [("superseded_cited", "docs/conventions.md")]


def test_duplicated_adr_numbers(docs, capsys):
    (docs.root / "docs/decisions/0001-use-z.md").write_text("# 0001 — Use Z\n\nStatus: accepted\n")
    findings = check(capsys)
    assert [f["check"] for f in findings] == ["duplicated_adr_number"]
    assert "0001" in findings[0]["detail"]


def test_link_to_missing_file(docs, capsys):
    (docs.root / "docs/architecture.md").write_text(
        "See [old](old-design.md), [web](https://example.com), [anchor](#top) and [ok](conventions.md#code).\n")
    findings = check(capsys)
    assert [(f["check"], f["file"]) for f in findings] == [("missing_link", "docs/architecture.md")]
    assert "old-design.md" in findings[0]["detail"]


def test_repo_without_docs(repo, monkeypatch, capsys):
    monkeypatch.chdir(repo.root)
    assert check(capsys) == []


def test_an_empty_docs_adr_keeps_the_default_decisions(docs, capsys):
    (docs.root / ".factory").mkdir()
    (docs.root / ".factory/config.toml").write_text("schema_version = 1\n\n[docs.adr]\n")
    (docs.root / "docs/decisions/0001-use-x.md").write_text("# 0001 — Use X\n\nStatus: superseded by 0002\n")
    (docs.root / "docs/decisions/0002-use-y.md").write_text("# 0002 — Use Y\n\nStatus: accepted\n")
    (docs.root / "docs/decisions/0002-use-z.md").write_text("# 0002 — Use Z\n\nStatus: accepted\n")
    findings = check(capsys)
    assert sorted((f["check"], f["file"], f["detail"]) for f in findings) == [
        ("duplicated_adr_number", "docs/decisions", "0002: 0002-use-y.md, 0002-use-z.md"),
        ("superseded_cited", "docs/conventions.md", "cites superseded decision 0001-use-x.md")]


@pytest.fixture
def custom_adrs(docs):
    (docs.root / ".factory").mkdir()
    (docs.root / ".factory/config.toml").write_text(
        "schema_version = 1\n\n[docs.adr]\n"
        "dir = 'docs/arquitectura/adr'\n"
        r"filename_regex = '(?i)^adr-(\d+)-.*\.md$'" "\n"
        r"superseded_marker = '(?m)^\*\*Estado:\*\*\s*sustituido'" "\n")
    adr = docs.root / "docs/arquitectura/adr"
    adr.mkdir(parents=True)
    (adr / "ADR-001-use-x.md").write_text("# ADR-001\n\n**Estado:** sustituido por ADR-002\n")
    (adr / "ADR-002-use-y.md").write_text("# ADR-002\n\n**Estado:** vigente\n")
    (docs.root / "docs/guide.md").write_text("Follow [ADR-001](arquitectura/adr/ADR-001-use-x.md).\n")
    return docs


def test_a_configured_adr_location_is_checked_instead(custom_adrs, capsys):
    (custom_adrs.root / "docs/arquitectura/adr/ADR-002-use-z.md").write_text("# ADR-002\n\n**Estado:** vigente\n")
    # docs/decisions is no longer read: a duplicated number or a superseded record there is not reported.
    (custom_adrs.root / "docs/decisions/0001-use-z.md").write_text("# 0001\n\nStatus: superseded\n")
    findings = check(capsys)
    assert sorted((f["check"], f["file"], f["detail"]) for f in findings) == [
        ("duplicated_adr_number", "docs/arquitectura/adr", "002: ADR-002-use-y.md, ADR-002-use-z.md"),
        ("superseded_cited", "docs/guide.md", "cites superseded decision ADR-001-use-x.md")]


def test_a_configured_adr_location_ignores_files_its_regex_does_not_match(custom_adrs, capsys):
    (custom_adrs.root / "docs/arquitectura/adr/index.md").write_text("# ADRs\n\n**Estado:** sustituido\n")
    (custom_adrs.root / "docs/guide.md").write_text("See [the index](arquitectura/adr/index.md).\n")
    assert check(capsys) == []


def test_valid_link_forms_are_not_missing(docs, capsys):
    (docs.root / "docs/a.md").write_text(
        "[root](/docs/conventions.md) [upper](HTTP://example.com/x) [query](conventions.md?plain=1) "
        "[both](conventions.md?plain=1#top)\n")
    assert check(capsys) == []
    (docs.root / "docs/a.md").write_text("[root](/docs/nope.md) [query](nope.md?plain=1)\n")
    assert [f["detail"] for f in check(capsys)] == [
        "links to /docs/nope.md, which does not exist", "links to nope.md, which does not exist"]
