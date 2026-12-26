from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path

from swfactory import board_page, languages
from swfactory.board import page as board_page_mod
from swfactory.cli.dispatch import main

# JS files not yet converted to tr(); emptied in PR 2.
UNCONVERTED_JS_FILES: set[str] = {
    "design.js",
    "status.js",
    "usage.js",
}

# Brand names or identifiers that are never translated.
BRAND_LITERALS: set[str] = {
    "Antigravity",
    "Claude",
    "Codex",
    "GitHub",
    "Orca",
}

_T_CALL_RE = re.compile(r"""(?<![.\w])trn?\(\s*(["'])((?:\\.|(?!\1)[^\\])*)\1""")
_HTML_I18N_RE = re.compile(r'data-i18n(?:-[a-z-]+)?="([^"]+)"')
_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")
_UNWRAPPED_ATTR_RE = re.compile(r'(?:\btitle|\bplaceholder)\s*:\s*"([A-Z][^"\\]*(?:\\.[^"\\]*)*)"')
_UNWRAPPED_CALL_RE = re.compile(r'(?<![.\w])(?:button|h)\([^;\n]*?,\s*"([A-Z][^"\\]*(?:\\.[^"\\]*)*)"')


def _board_dir() -> Path:
    return Path(board_page.__file__).parent / "templates" / "board"


def _i18n_dir() -> Path:
    return _board_dir() / "i18n"


def _extracted_keys() -> set[str]:
    root = _board_dir()
    keys: set[str] = set()
    page_html = root.joinpath("page.html").read_text(encoding="utf-8")
    keys.update(_HTML_I18N_RE.findall(page_html))
    for rel in board_page.PARTS:
        text = root.joinpath(rel).read_text(encoding="utf-8")
        for match in _T_CALL_RE.finditer(text):
            keys.add(match.group(2))
    return keys


def test_languages_resolve_and_board_language() -> None:
    assert languages.resolve("en") == "en"
    assert languages.resolve("EN") == "en"
    assert languages.resolve("English") == "en"
    assert languages.resolve("en-US") == "en"
    assert languages.resolve("es") == "es"
    assert languages.resolve("ES") == "es"
    assert languages.resolve("Spanish") == "es"
    assert languages.resolve("español") == "es"
    assert languages.resolve("espanol") == "es"
    assert languages.resolve("es-ES") == "es"
    assert languages.resolve("es_MX") == "es"
    assert languages.resolve("castellano") == "es"
    assert languages.resolve("fr") is None
    assert languages.resolve("") is None

    assert languages.board_language(None) == "en"
    assert languages.board_language({}) == "en"
    assert languages.board_language({"language": {"artifacts": "es-ES"}}) == "es"
    assert languages.board_language({"language": {"artifacts": "fr"}}) == "en"


def test_every_language_has_catalog_file() -> None:
    i18n_dir = _i18n_dir()
    for code in languages.LANGUAGES:
        path = i18n_dir / f"{code}.json"
        assert path.is_file(), f"Missing catalog file for language {code!r}: {path}"
        data = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(data, dict), f"Catalog {path} must be a JSON object"


def test_non_english_catalogs_match_extracted_keys_and_placeholders() -> None:
    expected = _extracted_keys()
    assert expected, "Expected at least one extracted i18n key"
    i18n_dir = _i18n_dir()
    for code in languages.LANGUAGES:
        if code == "en":
            continue
        path = i18n_dir / f"{code}.json"
        catalog = json.loads(path.read_text(encoding="utf-8"))
        keys = list(catalog.keys())
        assert keys == sorted(keys), f"Catalog {path.name} keys must be sorted"
        missing = expected - set(keys)
        stale = set(keys) - expected
        assert not missing, f"{path.name} is missing keys: {sorted(missing)}"
        assert not stale, f"{path.name} has stale keys: {sorted(stale)}"
        for key, value in catalog.items():
            key_ph = set(_PLACEHOLDER_RE.findall(key))
            if isinstance(value, dict):
                assert "other" in value, f"{path.name}[{key!r}] plural object needs 'other'"
                for form, text in value.items():
                    assert isinstance(text, str) and text.strip(), f"{path.name}[{key!r}][{form!r}] is empty"
                    assert set(_PLACEHOLDER_RE.findall(text)) == key_ph, (
                        f"Placeholder mismatch in {path.name}[{key!r}][{form!r}]"
                    )
            else:
                assert isinstance(value, str) and value.strip(), f"{path.name}[{key!r}] is empty"
                assert set(_PLACEHOLDER_RE.findall(value)) == key_ph, (
                    f"Placeholder mismatch in {path.name}[{key!r}]"
                )


def test_no_unwrapped_capitalized_ui_literals() -> None:
    js_dir = _board_dir() / "js"
    offenders: list[str] = []
    for path in sorted(js_dir.glob("*.js")):
        if path.name in UNCONVERTED_JS_FILES:
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.lstrip()
            if stripped.startswith("//"):
                continue
            for pattern in (_UNWRAPPED_ATTR_RE, _UNWRAPPED_CALL_RE):
                for match in pattern.finditer(line):
                    literal = match.group(1)
                    if literal in BRAND_LITERALS:
                        continue
                    offenders.append(f"{path.name}:{lineno}: {literal!r}")
    assert not offenders, "Unwrapped capitalised UI literals:\n" + "\n".join(offenders)


def test_board_page_injects_language_and_catalog(tmp_path: Path) -> None:
    en_html = board_page_mod.page()
    assert '<html lang="en">' in en_html
    assert 'const LANG = "en";' in en_html
    en_match = re.search(r"const I18N = (\{.*?\});", en_html)
    assert en_match is not None
    assert json.loads(en_match.group(1)) == json.loads((_i18n_dir() / "en.json").read_text(encoding="utf-8"))
    assert "__BOARD_LANG__" not in en_html
    assert "__BOARD_I18N__" not in en_html

    es_html = board_page_mod.page(lang="es")
    assert '<html lang="es">' in es_html
    assert 'const LANG = "es";' in es_html
    match = re.search(r"const I18N = (\{.*?\});", es_html)
    assert match is not None
    embedded_i18n = json.loads(match.group(1))
    assert embedded_i18n["Planning"] == "Planificación"
    assert "__BOARD_LANG__" not in es_html
    assert "__BOARD_I18N__" not in es_html

    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "config.toml").write_text('schema_version = 1\n[language]\nartifacts = "es-ES"\n')
    assert board_page_mod.repo_language(tmp_path) == "es"

    # Template parts still present in resources
    assert resources.files("swfactory").joinpath("templates/board/i18n/es.json").is_file()


def test_doctor_warns_when_board_has_no_translation(repo, fake_orca, fake_gh, monkeypatch, capsys) -> None:
    monkeypatch.chdir(repo.root)
    (repo.root / ".factory").mkdir()
    (repo.root / ".factory" / "config.toml").write_text('schema_version = 1\n[language]\nartifacts = "fr"\n')
    code = main(["doctor", "--json", "--full"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    warnings = out["data"]["warnings"]
    assert any("the board has no fr translation; it shows in English" in w for w in warnings)

    (repo.root / ".factory" / "config.toml").write_text('schema_version = 1\n[language]\nartifacts = "es"\n')
    code = main(["doctor", "--json", "--full"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    warnings = out["data"]["warnings"]
    assert not any("translation; it shows in English" in w for w in warnings)
