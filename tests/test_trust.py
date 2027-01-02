"""First-time trust (swfactory.app.init.trust): only on files inside tmp folders (conftest points HOME and
CODEX_HOME there)."""

import json
import os
import stat
import sys
import tomllib
from pathlib import Path

import pytest

from swfactory.adapters.agents import get
from swfactory.app.init import trust

MAIN = Path("/work/repo")


def claude_file(tmp_path: Path, content: str | None = None, mode: int = 0o600) -> Path:
    file = tmp_path / "cfg" / ".claude.json"
    file.parent.mkdir(exist_ok=True)
    if content is not None:
        file.write_text(content)
        file.chmod(mode)
    return file


def target(agent: str, file: Path, key: str) -> trust.Target:
    return trust.Target(agent, file, key)


# --- Claude ---


def test_claude_missing_file_is_created_with_only_the_project(tmp_path: Path) -> None:
    file = claude_file(tmp_path)
    t = target("claude", file, "/work/repo")
    assert trust.check(t) == (trust.UNTRUSTED, None)
    assert trust.apply(t, "T1") == ".claude.json"
    assert json.loads(file.read_text()) == {"projects": {"/work/repo": {"hasTrustDialogAccepted": True}}}
    if os.name != "nt":
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert not list(file.parent.glob("*swfactory-bak*"))  # nothing existed to back up
    assert trust.check(t) == (trust.TRUSTED, None)


def test_claude_missing_project_keeps_every_other_key_and_the_mode(tmp_path: Path) -> None:
    original = {"userID": "abc", "projects": {"/other": {"hasTrustDialogAccepted": True, "allowedTools": ["x"]}},
                "oauthAccount": {"emailAddress": "p@example.com"}}
    file = claude_file(tmp_path, json.dumps(original, indent=2), mode=0o640)
    t = target("claude", file, "/work/repo")
    backup = trust.apply(t, "T1")
    assert backup == ".claude.json.swfactory-bak-T1"
    assert json.loads((file.parent / backup).read_text()) == original
    data = json.loads(file.read_text())
    assert data["projects"].pop("/work/repo") == {"hasTrustDialogAccepted": True}
    assert data == original
    if os.name != "nt":
        assert stat.S_IMODE(file.stat().st_mode) == 0o640
        assert stat.S_IMODE((file.parent / backup).stat().st_mode) == 0o640


def test_claude_existing_entry_gets_only_the_flag(tmp_path: Path) -> None:
    file = claude_file(tmp_path, json.dumps({"projects": {"/work/repo": {"hasTrustDialogAccepted": False, "n": 1}}}))
    trust.apply(target("claude", file, "/work/repo"), "T1")
    assert json.loads(file.read_text())["projects"]["/work/repo"] == {"hasTrustDialogAccepted": True, "n": 1}


def test_claude_already_trusted_is_a_no_op(tmp_path: Path) -> None:
    text = json.dumps({"projects": {"/work/repo": {"hasTrustDialogAccepted": True}}})
    file = claude_file(tmp_path, text)
    t = target("claude", file, "/work/repo")
    assert trust.check(t) == (trust.TRUSTED, None)
    assert trust.apply(t, "T1") is None
    assert file.read_text() == text
    assert not list(file.parent.glob("*swfactory-bak*"))


@pytest.mark.parametrize("text", ["{not json", "[]", '{"projects": []}'])
def test_claude_file_it_cannot_parse_is_left_alone(tmp_path: Path, text: str) -> None:
    file = claude_file(tmp_path, text)
    t = target("claude", file, "/work/repo")
    assert trust.check(t)[0] == trust.UNREADABLE
    with pytest.raises(trust.TrustError):
        trust.apply(t, "T1")
    assert file.read_text() == text
    assert not list(file.parent.glob("*swfactory-bak*"))


def test_claude_keeps_half_an_emoji_of_a_cut_prompt(tmp_path: Path) -> None:
    file = claude_file(tmp_path, '{"history": "ma\u00f1ana \\ud83d", "projects": {}}')
    file.write_text('{"history": "ma\u00f1ana \\ud83d", "projects": {}}', encoding="utf-8")
    trust.apply(target("claude", file, "/work/repo"), "T1")
    data = json.loads(file.read_text(encoding="utf-8"))
    assert data["history"] == "ma\u00f1ana \ud83d"
    assert data["projects"]["/work/repo"]["hasTrustDialogAccepted"] is True


def test_claude_does_not_invent_a_config_folder(tmp_path: Path) -> None:
    t = target("claude", tmp_path / "nowhere" / ".claude.json", "/work/repo")
    with pytest.raises(trust.TrustError):
        trust.apply(t, "T1")
    assert not (tmp_path / "nowhere").exists()


def test_the_backup_is_made_once_per_run_even_if_apply_is_repeated(tmp_path: Path) -> None:
    file = claude_file(tmp_path, "{}")
    t = target("claude", file, "/work/repo")
    trust.apply(t, "T1")
    assert trust.apply(t, "T1") is None
    assert [p.name for p in file.parent.glob("*swfactory-bak*")] == [".claude.json.swfactory-bak-T1"]


def test_claude_matches_the_spelling_already_in_the_file() -> None:
    data = {"projects": {"/work/repo/": {"hasTrustDialogAccepted": False}}}
    new = trust.set_claude_trust(json.dumps(data), "/work/repo", Path("x"))
    assert json.loads(new or "") == {"projects": {"/work/repo/": {"hasTrustDialogAccepted": True}}}


def test_a_second_repository_in_the_same_second_keeps_the_original_backup(tmp_path: Path) -> None:
    file = claude_file(tmp_path, "{}")
    trust.apply(target("claude", file, "/work/a"), "T1")
    trust.apply(target("claude", file, "/work/b"), "T1")
    assert (file.parent / ".claude.json.swfactory-bak-T1").read_text() == "{}"
    assert set(json.loads(file.read_text())["projects"]) == {"/work/a", "/work/b"}


def test_a_missing_claude_folder_is_not_offered_as_something_to_fix(tmp_path: Path) -> None:
    state, why = trust.check(target("claude", tmp_path / "nowhere" / ".claude.json", "/work/repo"))
    assert state == trust.UNREADABLE and "does not exist" in (why or "")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX links and permissions")
def test_a_linked_file_stays_a_link_and_a_loop_is_reported(tmp_path: Path) -> None:
    real = tmp_path / "dotfiles.json"
    real.write_text("{}")
    file = claude_file(tmp_path)
    file.symlink_to(real)
    trust.apply(target("claude", file, "/work/repo"), "T1")
    assert file.is_symlink() and "/work/repo" in json.loads(real.read_text())["projects"]
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    with pytest.raises(trust.TrustError):
        trust.apply(target("codex", loop, "/work/repo"), "T1")


@pytest.mark.skipif(sys.platform == "win32" or not hasattr(os, "geteuid") or os.geteuid() == 0, reason="permissions")
def test_a_folder_that_cannot_be_made_is_reported(tmp_path: Path) -> None:
    closed = tmp_path / "closed"
    closed.mkdir(mode=0o500)
    with pytest.raises(trust.TrustError, match="could not be written"):
        trust.apply(target("codex", closed / ".codex" / "config.toml", "/work/repo"), "T1")


def test_the_backup_is_never_readable_by_others(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = claude_file(tmp_path, "{}")
    modes = []
    real = trust.shutil.copymode
    monkeypatch.setattr(trust.shutil, "copymode",
                        lambda a, b: (modes.append(stat.S_IMODE(os.stat(b).st_mode)), real(a, b)))
    trust.apply(target("claude", file, "/work/repo"), "T1")
    assert len(modes) == 2
    if os.name != "nt":
        assert modes == [0o600, 0o600]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")
def test_claude_windows_paths_match_in_any_case_and_slash() -> None:
    text = json.dumps({"projects": {"c:\\Users\\me\\Repo": {"hasTrustDialogAccepted": True}}})
    assert trust.set_claude_trust(text, "C:/Users/me/repo", Path("x")) is None


# --- Codex ---


CODEX_KEY = "/work/repo"


def codex_file(tmp_path: Path, content: str | None) -> Path:
    file = tmp_path / "codex" / "config.toml"
    file.parent.mkdir(exist_ok=True)
    if content is not None:
        file.write_text(content)
    return file


def test_codex_absent_file_gets_the_table(tmp_path: Path) -> None:
    file = codex_file(tmp_path, None)
    t = target("codex", file, CODEX_KEY)
    assert trust.check(t)[0] == trust.UNTRUSTED
    trust.apply(t, "T1")
    assert file.read_text() == '[projects."/work/repo"]\ntrust_level = "trusted"\n'


def test_codex_appends_without_touching_the_rest(tmp_path: Path) -> None:
    before = '# my settings\nmodel = "gpt-x"  # keep\n\n[projects."/other"]\ntrust_level = "untrusted"\n'
    file = codex_file(tmp_path, before)
    trust.apply(target("codex", file, CODEX_KEY), "T1")
    after = file.read_text()
    assert after.startswith(before)
    assert tomllib.loads(after)["projects"] == {"/other": {"trust_level": "untrusted"},
                                                 CODEX_KEY: {"trust_level": "trusted"}}
    assert (file.parent / "config.toml.swfactory-bak-T1").read_text() == before


def test_codex_appends_after_a_file_without_a_final_newline() -> None:
    new = trust.set_codex_trust('model = "x"', CODEX_KEY, Path("x"))
    assert new == 'model = "x"\n\n[projects."/work/repo"]\ntrust_level = "trusted"\n'


def test_codex_other_value_is_set_in_place() -> None:
    before = ('a = 1\n[projects."/work/repo"]\n# why\ntrust_level = "untrusted"  # no\nother = 2\n'
              '[projects."/z"]\ntrust_level = "untrusted"\n')
    new = trust.set_codex_trust(before, CODEX_KEY, Path("x"))
    assert new == before.replace('trust_level = "untrusted"  # no', 'trust_level = "trusted"', 1)


def test_codex_table_without_a_level_gets_one() -> None:
    new = trust.set_codex_trust('[projects."/work/repo"]\nother = 2\n', CODEX_KEY, Path("x"))
    assert tomllib.loads(new or "")["projects"][CODEX_KEY] == {"other": 2, "trust_level": "trusted"}


def test_codex_literal_quoted_key_is_found() -> None:
    new = trust.set_codex_trust("[projects.'/work/repo']\ntrust_level = \"untrusted\"\n", CODEX_KEY, Path("x"))
    assert new == "[projects.'/work/repo']\ntrust_level = \"trusted\"\n"


def test_codex_already_trusted_is_a_no_op(tmp_path: Path) -> None:
    text = '[projects."/work/repo"]\ntrust_level = "trusted"\n'
    file = codex_file(tmp_path, text)
    t = target("codex", file, CODEX_KEY)
    assert trust.check(t)[0] == trust.TRUSTED
    assert trust.apply(t, "T1") is None
    assert file.read_text() == text


def test_codex_inline_form_is_not_edited() -> None:
    text = 'projects = { "/work/repo" = { trust_level = "untrusted" } }\n'
    with pytest.raises(trust.TrustError):
        trust.set_codex_trust(text, CODEX_KEY, Path("x"))


def test_codex_keeps_windows_line_ends(tmp_path: Path) -> None:
    file = tmp_path / "config.toml"
    file.write_bytes(b'model = "x"\r\n')
    trust.apply(target("codex", file, "/work/repo"), "T1")
    assert file.read_bytes() == b'model = "x"\r\n\r\n[projects."/work/repo"]\r\ntrust_level = "trusted"\r\n'


def test_codex_path_with_a_hash_is_found() -> None:
    text = '[projects."/work/c#app"] # mine\ntrust_level = "untrusted"\n'
    assert trust.set_codex_trust(text, "/work/c#app", Path("x")) == (
        '[projects."/work/c#app"] # mine\ntrust_level = "trusted"\n')


def test_codex_edit_that_would_change_another_value_is_refused() -> None:
    text = '[projects."/work/repo"]\nnote = """\ntrust_level = "old"\n"""\n'
    with pytest.raises(trust.TrustError, match="edited safely"):
        trust.set_codex_trust(text, "/work/repo", Path("config.toml"))


def test_codex_file_it_cannot_parse_is_left_alone(tmp_path: Path) -> None:
    file = codex_file(tmp_path, "model = \n")
    t = target("codex", file, CODEX_KEY)
    assert trust.check(t)[0] == trust.UNREADABLE
    with pytest.raises(trust.TrustError):
        trust.apply(t, "T1")
    assert file.read_text() == "model = \n"


def test_codex_windows_key_is_a_quoted_basic_string() -> None:
    key = "c:\\users\\me\\my repo"
    new = trust.set_codex_trust('model = "x"\n', key, Path("x"))
    assert new is not None
    assert '[projects."c:\\\\users\\\\me\\\\my repo"]' in new
    assert tomllib.loads(new)["projects"][key] == {"trust_level": "trusted"}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")
def test_codex_windows_lookup_ignores_case() -> None:
    text = '[projects."C:\\\\Users\\\\Me\\\\Repo"]\ntrust_level = "trusted"\n'
    assert trust.set_codex_trust(text, "c:\\users\\me\\repo", Path("x")) is None


def test_codex_key_is_the_canonical_path(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("no symlinks")
    assert get("codex").trust_key(link) == get("codex").trust_key(real)


# --- Which files, for which agents ---


def test_only_installed_agents_have_targets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trust, "which", lambda name: "/bin/claude" if name == "claude" else None)
    found = trust.targets(tmp_path / "repo")
    assert [t.agent for t in found] == ["claude"]
    assert found[0].file == Path.home() / ".claude.json"


def test_config_dir_variables_decide_the_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trust, "which", lambda name: name)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-home"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.setenv("GROK_HOME", str(tmp_path / "grok-home"))
    files = {t.agent: t.file for t in trust.targets(tmp_path / "repo")}
    assert files == {"claude": tmp_path / "claude-home" / ".claude.json",
                     "codex": tmp_path / "codex-home" / "config.toml",
                     "grok": tmp_path / "grok-home" / "trusted_folders.toml"}


def test_default_files_are_in_the_home_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trust, "which", lambda name: name)
    monkeypatch.delenv("CODEX_HOME")
    files = {t.agent: t.file for t in trust.targets(tmp_path / "repo")}
    assert files == {"claude": Path.home() / ".claude.json", "codex": Path.home() / ".codex" / "config.toml",
                     "grok": Path.home() / ".grok" / "trusted_folders.toml"}
    assert Path.home().is_relative_to(tmp_path.parent)  # the conftest guard: never the real home


def test_orca_account_homes_are_added(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trust, "which", lambda name: name)
    accounts = {"claude": {"accounts": [{"id": "a", "home": str(tmp_path / "acc1")},
                                        {"id": "b", "home": str(tmp_path / "acc2")}, {"id": "c", "home": None}]},
                "codex": {"accounts": [{"id": "d", "home": str(tmp_path / "acc3")}]}}
    found = trust.targets(tmp_path / "repo", accounts)
    assert [(t.agent, t.file) for t in found] == [
        ("claude", Path.home() / ".claude.json"), ("claude", tmp_path / "acc1" / ".claude.json"),
        ("claude", tmp_path / "acc2" / ".claude.json"),
        ("codex", Path(os.environ["CODEX_HOME"]) / "config.toml"), ("codex", tmp_path / "acc3" / "config.toml"),
        ("grok", Path.home() / ".grok" / "trusted_folders.toml")]


def test_fix_hint_names_the_exact_key(tmp_path: Path) -> None:
    assert 'projects["/work/repo"].hasTrustDialogAccepted' in trust.fix_hint("claude", Path("/work/repo"))
    assert '[projects."' in trust.fix_hint("codex", tmp_path) and "/factory-init" in trust.fix_hint("codex", tmp_path)
