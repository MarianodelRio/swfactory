from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path

import swfactory
from swfactory.adapters import names
from swfactory.app import activity
from swfactory.board import attention, timeline
from swfactory.board import page as board_page_mod
from swfactory.board import template as board_page
from swfactory.cli.dispatch import main
from swfactory.core import languages
from swfactory.domain import limit_text

# Every board JS file is converted: keep this empty so the lint covers all of them.
UNCONVERTED_JS_FILES: set[str] = set()

# Brand names or identifiers that are never translated.
BRAND_LITERALS: set[str] = {
    "Antigravity",
    "Claude",
    "Codex",
    "GitHub",
    "Orca",
}

_T_CALL_RE = re.compile(r"""(?<![.\w])trn?\(\s*(["'])((?:\\.|(?!\1)[^\\])*)\1""")
_SAY_RE = re.compile(r"""(?:(?<![.\w])|languages\.)say\(\s*(["'])((?:\\.|(?!\1)[^\\])*)\1""")
_FACTORY_ERROR_RE = re.compile(r"""FactoryError\(\s*(["'])([a-z0-9_]+)\1""")
_HTML_I18N_RE = re.compile(r'data-i18n(?:-[a-z-]+)?="([^"]+)"')
_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")
_UNWRAPPED_ATTR_RE = re.compile(r'(?:\btitle|\bplaceholder)\s*:\s*"([A-Z][^"\\]*(?:\\.[^"\\]*)*)"')
_UNWRAPPED_CALL_RE = re.compile(r'(?<![.\w])(?:button|h)\([^;\n]*?,\s*"([A-Z][^"\\]*(?:\\.[^"\\]*)*)"')


def _board_dir() -> Path:
    return Path(swfactory.__file__).parent / "templates" / "board"


def _i18n_dir() -> Path:
    return _board_dir() / "i18n"


def _src_dir() -> Path:
    return Path(swfactory.__file__).parent


def _extracted_keys() -> set[str]:
    root = _board_dir()
    keys: set[str] = set()
    page_html = root.joinpath("page.html").read_text(encoding="utf-8")
    keys.update(_HTML_I18N_RE.findall(page_html))
    for rel in board_page.PARTS:
        text = root.joinpath(rel).read_text(encoding="utf-8")
        for match in _T_CALL_RE.finditer(text):
            keys.add(match.group(2))
    for py_path in sorted(_src_dir().rglob("*.py")):
        text = py_path.read_text(encoding="utf-8")
        if "languages" not in text:
            continue
        for match in _SAY_RE.finditer(text):
            keys.add(match.group(2))
    return keys


def _known_error_codes() -> set[str]:
    codes: set[str] = set()
    for py_path in sorted(_src_dir().rglob("*.py")):
        text = py_path.read_text(encoding="utf-8")
        for match in _FACTORY_ERROR_RE.finditer(text):
            codes.add(match.group(2))
    return codes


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
    known_errors = _known_error_codes()
    assert expected, "Expected at least one extracted i18n key"
    i18n_dir = _i18n_dir()
    for code in languages.LANGUAGES:
        if code == "en":
            continue
        path = i18n_dir / f"{code}.json"
        catalog = json.loads(path.read_text(encoding="utf-8"))
        keys = list(catalog.keys())
        assert keys == sorted(keys), f"Catalog {path.name} keys must be sorted"
        ui_keys = {k for k in keys if not k.startswith("error:")}
        error_keys = {k for k in keys if k.startswith("error:")}
        missing = expected - ui_keys
        stale = ui_keys - expected
        assert not missing, f"{path.name} is missing keys: {sorted(missing)}"
        assert not stale, f"{path.name} has stale keys: {sorted(stale)}"
        unknown_errors = {k.removeprefix("error:") for k in error_keys} - known_errors
        assert not unknown_errors, f"{path.name} has error: keys with unknown codes: {sorted(unknown_errors)}"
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


def test_attention_items_carry_msg_matching_english_text() -> None:
    en_catalog = json.loads((_i18n_dir() / "en.json").read_text(encoding="utf-8"))

    def render_en(msg: dict) -> str:
        key = msg["key"]
        params = dict(msg.get("params") or {})
        if "count" in msg:
            count = msg["count"]
            params["count"] = count
            forms = en_catalog[key]
            template = forms["one"] if count == 1 else forms["other"]
        else:
            template = key
        return template.format(**params)

    base = {
        "state": "in_progress", "reason": None, "pull_request": {}, "broken_link": False,
        "liveness": "alive", "design_changed": False, "sensitive": [], "approval_waiting": False,
        "runs": [],
    }
    cases = [
        {**base, "start_failed": {"reason": "disk full"}},
        {**base, "broken_link": True},
        {**base, "state": "blocked", "reason": "usage_limit", "limit": {"provider": "claude"}},
        {**base, "state": "blocked", "reason": "design_changed"},
        {**base, "state": "blocked", "reason": "design_change_requested"},
        {**base, "state": "blocked", "reason": "paused"},
        {**base, "state": "blocked", "reason": "review_not_converging"},
        {**base, "state": "blocked", "reason": "custom reason"},
        {**base, "state": "interrupted"},
        {**base, "liveness": "finished"},
        {**base, "design_changed": True},
        {**base, "sensitive": [{"state": "outdated", "changed": ["a.py"], "files": ["a.py"]}]},
        {**base, "approval_waiting": True, "sensitive": [{"state": "needed", "category": "sql", "files": ["a.sql"]}]},
        {**base, "state": "in_progress", "runs": [{"kind": "agent", "role": "lead", "active": True, "state": "idle"}]},
        {**base, "state": "to_merge", "pull_request": {"closed": True, "number": 12}},
        {**base, "state": "to_merge", "pull_request": {"number": 12}, "ci": {"status": "failed"}},
        {**base, "state": "to_merge", "pull_request": {"number": 12}, "code_scanning": {"blocked": True, "count": 1}},
        {**base, "state": "to_merge", "pull_request": {"number": 12}, "code_scanning": {"blocked": True, "count": 3}},
        {**base, "state": "to_merge", "pull_request": {"number": 12}},
        {**base, "state": "to_merge", "unpublished": True},
        {**base, "state": "to_merge"},
        {**base, "state": "to_merge", "next_step": "merge it"},
    ]
    for row in cases:
        att = attention.attention(row)
        assert att is not None and "msg" in att, f"Missing msg in {att!r}"
        assert render_en(att["msg"]) == att["text"]

    # Designer and change attention
    asking = {"kind": "agent", "state": "asking", "detail": "Which port?", "active": True}
    att = attention.designer_asks(asking)
    assert att is not None and "msg" in att and render_en(att["msg"]) == att["text"]
    stopped = {"kind": "agent", "state": "idle", "active": True}
    att = attention.designer_stopped(stopped)
    assert att is not None and "msg" in att and render_en(att["msg"]) == att["text"]
    for chg in [
        {"phase": "awaiting_approval", "reapproval": True},
        {"phase": "awaiting_approval", "reapproval": False, "critique": {"status": "running"}},
        {"phase": "awaiting_approval", "reapproval": False, "critique": {"blockers": ["b1"]}},
        {"phase": "awaiting_approval", "reapproval": False, "critique": {"blockers": ["b1", "b2"]}},
        {"phase": "awaiting_approval", "reapproval": False},
    ]:
        att = attention.change_attention(chg, None)
        assert att is not None and "msg" in att and render_en(att["msg"]) == att["text"]

    # limit_text.describe_say and activity.needs_say
    described = limit_text.describe_say({"provider": "claude"}, labels=names.NAMES)
    assert render_en(described["msg"]) == described["text"] == limit_text.describe(
        {"provider": "claude"}, labels=names.NAMES
    )
    for who in ("An agent", "The designer", "The analyst"):
        for ag in (
            {"state": "unstarted", "run": "r1"},
            {"state": "waiting"},
            {"state": "asking", "detail": "Continue?"},
            {"state": "asking"},
            {"state": "limited"},
            {"state": "error", "error_kind": "account", "provider": "claude", "detail": "expired"},
            {"state": "error", "error_kind": "account", "provider": "claude"},
            {"state": "setup_failed", "task": "CHG-0001-01"},
            {"state": "error", "detail": "boom"},
            {"state": "error"},
        ):
            said = activity.needs_say(ag, who)
            assert render_en(said["msg"]) == said["text"] == activity.needs_words(ag, who)


def test_timeline_items_carry_msg_matching_english_text(tmp_path: Path) -> None:
    en_catalog = json.loads((_i18n_dir() / "en.json").read_text(encoding="utf-8"))

    def render_en(msg: dict) -> str:
        key = msg["key"]
        params = dict(msg.get("params") or {})
        if "count" in msg:
            count = msg["count"]
            params["count"] = count
            forms = en_catalog[key]
            template = forms["one"] if count == 1 else forms["other"]
        else:
            template = key
        return template.format(**params)

    state_dir = tmp_path / ".factory" / "state"
    state_dir.mkdir(parents=True)
    task_id = "CHG-0001-01"
    (state_dir / f"{task_id}.json").write_text(
        json.dumps({"id": task_id, "state": "in_progress"}), encoding="utf-8"
    )
    events = [
        {"at": "2026-12-19T10:00:00Z", "event": "launch",
         "state": {"attempts": [{"agent": "claude", "model": "sonnet"}]}},
        {"at": "2026-12-19T10:01:00Z", "event": "launch",
         "state": {"attempts": [{"agent": "codex"}]}},
        {"at": "2026-12-19T10:02:00Z", "event": "checkpoint", "state": {}},
        {"at": "2026-12-19T10:03:00Z", "event": "checkpoint", "state": {}},
        {"at": "2026-12-19T10:04:00Z", "event": "verify", "state": {"checks": {"status": "passed"}}},
        {"at": "2026-12-19T10:05:00Z", "event": "verify", "state": {"checks": {"status": "failed"}}},
        {"at": "2026-12-19T10:06:00Z", "event": "review",
         "state": {"reviews": [{"type": "review", "verdict": "pass"}]}},
        {"at": "2026-12-19T10:07:00Z", "event": "review",
         "state": {"reviews": [{"type": "review", "verdict": "fail", "findings": [{}]}]}},
        {"at": "2026-12-19T10:08:00Z", "event": "review",
         "state": {"reviews": [{"type": "security", "verdict": "fail", "findings": [{}, {}]}]}},
        {"at": "2026-12-19T10:09:00Z", "event": "review", "state": {"reviews": [{}]}},
        {"at": "2026-12-19T10:10:00Z", "event": "publish", "state": {"pull_request": {"number": 7}}},
        {"at": "2026-12-19T10:11:00Z", "event": "rework", "state": {"rework": [{"feedback": "fix it"}]}},
        {"at": "2026-12-19T10:12:00Z", "event": "note", "state": {"notes": [{"text": "a note"}]}},
        {"at": "2026-12-19T10:13:00Z", "event": "pause_note", "state": {"notes": [{"text": "brb"}]}},
        {"at": "2026-12-19T10:14:00Z", "event": "block", "state": {"blocked_reason": "paused"}},
        {"at": "2026-12-19T10:15:00Z", "event": "unblock", "state": {}},
        {"at": "2026-12-19T10:16:00Z", "event": "interrupted", "state": {}},
        {"at": "2026-12-19T10:17:00Z", "event": "recover", "state": {}},
        {"at": "2026-12-19T10:18:00Z", "event": "design_changed", "state": {}},
        {"at": "2026-12-19T10:19:00Z", "event": "reapproved", "state": {}},
        {"at": "2026-12-19T10:20:00Z", "event": "resume", "state": {}},
        {"at": "2026-12-19T10:21:00Z", "event": "pr_closed", "state": {}},
        {"at": "2026-12-19T10:22:00Z", "event": "finish", "state": {}},
        {"at": "2026-12-19T10:23:00Z", "event": "merged", "state": {"pull_request": {"number": 7}}},
    ]
    (state_dir / f"{task_id}.events.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8"
    )
    tl = timeline.task_timeline(state_dir, task_id)
    assert tl["rounds"], "Expected timeline rounds"
    for r in tl["rounds"]:
        assert "msg" in r, f"Missing msg in round {r!r}"
        assert render_en(r["msg"]) == r["label"]
        for s in r["steps"]:
            assert "msg" in s, f"Missing msg in step {s!r}"
            assert render_en(s["msg"]) == s["what"]

    # Truncated timeline carries notice_msg matching notice
    many = [{"at": "2026-12-19T10:00:00Z", "event": "checkpoint", "state": {}} for _ in range(505)]
    (state_dir / f"{task_id}.events.jsonl").write_text(
        "\n".join(json.dumps(e) for e in many) + "\n", encoding="utf-8"
    )
    tl_trunc = timeline.task_timeline(state_dir, task_id)
    assert tl_trunc["truncated"] is True
    assert "notice_msg" in tl_trunc
    assert render_en(tl_trunc["notice_msg"]) == tl_trunc["notice"]


def test_board_js_translates_roles_and_enums() -> None:
    js_dir = _board_dir() / "js"
    drawer_js = (js_dir / "drawer.js").read_text(encoding="utf-8")
    development_js = (js_dir / "development.js").read_text(encoding="utf-8")
    actions_js = (js_dir / "actions.js").read_text(encoding="utf-8")

    # Roles in drawer.js and development.js must go through trRole(), not raw r.role
    assert "cap(r.role" not in drawer_js
    assert "{ role: r.role }" not in drawer_js
    assert "unstarted(task).role ||" not in development_js

    # Raw underscore-to-space enum formatting must not appear outside core.js's trEnum fallback
    for name, text in (("drawer.js", drawer_js), ("development.js", development_js), ("actions.js", actions_js)):
        assert 'replaceAll("_", " ")' not in text, f"Raw enum replaceAll in {name}"
        assert '.replace(/_/g, " ")' not in text, f"Raw enum replace in {name}"
