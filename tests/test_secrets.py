"""No secret appears in the state, the cards, the PRs or the evidence."""

import json

import pytest
from conftest import TASK, cli
from test_claim_launch import orca_calls
from test_verify import claimed as claimed  # noqa: F401
from test_verify import configure

from swfactory.board import timeline
from swfactory.core.output import is_secret_file, redact_secrets
from swfactory.store.state import TaskStore

TOKENS = [
    "ghp_" + "a" * 36,
    "github_pat_" + "B" * 30,
    "sk-ant-" + "c" * 30,
    "AKIA" + "ABCDEFGHIJKLMNOP",
    "xoxb-" + "1234567890-abc",
]
KEY = "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk\n-----END OPENSSH PRIVATE KEY-----"


@pytest.mark.parametrize("secret", TOKENS)
def test_tokens_are_masked(secret):
    assert secret not in redact_secrets(f"value {secret} here")


def test_private_key_and_assignments_are_masked():
    masked = redact_secrets(f"{KEY}\npassword=hunter2 api_key: abc123 token = t0k")
    assert "b3BlbnNzaC1rZXk" not in masked
    assert "hunter2" not in masked and "abc123" not in masked and "t0k" not in masked
    assert "password=[redacted]" in masked


def test_masking_keeps_json_valid():
    text = json.dumps({"a": "password=hunter2", "b": ["token: x", "ghp_" + "z" * 36]})
    assert json.loads(redact_secrets(text))["a"] == "password=[redacted]"


def test_normal_text_is_untouched():
    text = "Add recurrence model; tests in tests/test_recurrence.py pass (sk-learn is fine)"
    assert redact_secrets(text) == text


@pytest.mark.parametrize(("name", "secret"), [(".env", True), (".env.local", True), ("server.pem", True),
                                              ("id_rsa", True), ("deploy.key", True), ("shot.png", False),
                                              ("notes.txt", False), ("environment.md", False)])
def test_secret_files(name, secret):
    assert is_secret_file(f"/tmp/{name}") is secret


def test_state_never_stores_secrets(claimed, capsys):  # noqa: F811
    cli(capsys, "task", "note", TASK, "--text", f"use token {TOKENS[0]}")
    store_dir = claimed.root / ".factory" / "state"
    for path in store_dir.glob(f"{TASK}*"):
        assert TOKENS[0] not in path.read_text()
    assert "[redacted]" in TaskStore(store_dir).read_task(TASK)["notes"][0]["text"]


def test_evidence_is_masked(claimed, capsys):  # noqa: F811
    configure(claimed, {"leak": f"python -c \"print('{TOKENS[3]}')\""})
    _, out = cli(capsys, "task", "verify", TASK)
    evidence = (claimed.root / ".factory/state" / out["data"]["checks"]["evidence"]["leak"]).read_text()
    assert TOKENS[3] not in evidence


def test_secret_files_are_refused_as_evidence(claimed, capsys, tmp_path):  # noqa: F811
    (tmp_path / ".env").write_text("DB_PASSWORD=x\n")
    code, out = cli(capsys, "task", "verify", TASK, "--manual", "AC-02", "--evidence", str(tmp_path / ".env"))
    assert (code, out["error"]["code"]) == (3, "secret_file_refused")


def test_cards_are_masked(claimed, fake_orca, capsys):  # noqa: F811
    cli(capsys, "task", "block", TASK, "--reason", f"need the key {TOKENS[1]}")
    card = orca_calls(fake_orca, "worktree set")[-1]
    assert TOKENS[1] not in " ".join(card)


@pytest.mark.parametrize("text", ["DB_PASSWORD=hunter2", "API_TOKEN: abc123", "export GH-TOKEN=abc123",
                                  "client_secret = s3cr3t"])
def test_prefixed_secret_names_are_masked(text):
    masked = redact_secrets(text)
    assert "[redacted]" in masked and not any(v in masked for v in ("hunter2", "abc123", "s3cr3t"))


@pytest.mark.parametrize(("text", "secret"), [
    ("git clone https://user:hunter2pass@github.com/x/y.git", "hunter2pass"),
    ("postgres://admin:s3cr3t@db:5432/x", "s3cr3t"),
    ("Authorization: Bearer abcdef1234567890abcdef", "abcdef1234567890abcdef"),
    ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA"),
    ("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.dozjgNryP4J3jVmNHl0w5N", "eyJzdWIi"),
    ('PASSWORD="hunter two"', "hunter two"),
    ("{'password': 'hunter two'}", "hunter two"),
    ('{"password": "hunter2"}', "hunter2"),
    ("run --password hunter2 --verbose", "hunter2"),
    ("aws_secret_access_key=AbC/123+xyz", "AbC/123+xyz"),
    ("private_key: abc123def", "abc123def"),
    ("glpat-" + "a1" * 12, "a1a1a1a1"),
    ("AIza" + "b" * 35, "bbbbbbbbbb"),
    ("sk_live_" + "c" * 24, "cccccccccc"),
    ("ASIA" + "ABCDEFGHIJKLMNOP", "ABCDEFGHIJKLMNOP"),
])
def test_more_secret_shapes_are_masked(text, secret):
    assert secret not in redact_secrets(text)


def test_masked_json_stays_valid_and_ordinary_text_stays():
    inner = json.dumps({"password": "two words", "url": "https://u:p4ss@h/x"})
    text = json.dumps({"a": inner, "b": {"token": "t k", "cmd": "x --token abc"}, "c": "http://host:8080/p@q"})
    masked = json.loads(redact_secrets(text))
    assert "two words" not in masked["a"] and "p4ss" not in masked["a"] and json.loads(masked["a"])
    assert masked["b"]["token"] == "[redacted]" and "abc" not in masked["b"]["cmd"]
    assert masked["c"] == "http://host:8080/p@q"
    assert redact_secrets("basic configuration of the token-file flag") == "basic configuration of the token-file flag"


def test_text_evidence_is_masked_and_links_are_resolved(claimed, capsys, tmp_path):  # noqa: F811
    log = tmp_path / "run.log"
    log.write_text(f"deploy ok\ntoken: {TOKENS[0]}\n{KEY}\n")
    code, out = cli(capsys, "task", "verify", TASK, "--manual", "AC-02", "--evidence", str(log))
    assert code == 0, out
    stored = (claimed.root / ".factory/state" / out["data"]["acceptance"]["AC-02"]["evidence"]).read_text()
    assert "deploy ok" in stored and TOKENS[0] not in stored and "b3BlbnNzaC1rZXk" not in stored
    (tmp_path / "id_rsa").write_text("secret")
    (tmp_path / "notes.txt").symlink_to(tmp_path / "id_rsa")
    code, out = cli(capsys, "task", "verify", TASK, "--manual", "AC-02", "--evidence", str(tmp_path / "notes.txt"))
    assert (code, out["error"]["code"]) == (3, "secret_file_refused")


def test_error_messages_are_masked_when_printed(capsys):
    from swfactory.cli import dispatch as cli_module
    from swfactory.core.output import FactoryError, error_envelope

    error = FactoryError("git_failed", "fatal: https://u:hunter2pass@github.com/x.git not found", 1)
    cli_module._emit(error_envelope(error), True, 1)
    captured = capsys.readouterr()
    assert "hunter2pass" not in captured.err + captured.out and "[redacted]" in captured.out


@pytest.mark.parametrize("payload", [
    {"token": None},
    {"password": 3},
    {"password": -3.14e2},
    {"secret": True},
    {"credentials": False},
    {"api_key": {"a": 1}},
    {"api_key": [1, 2]},
    {"token": None, "password": 3, "secret": True, "credentials": False,
     "api_key": {"nested": "ok"}, "access_key": [1, 2]},
])
def test_masking_json_with_non_string_secret_values_stays_valid(payload):
    for text in (json.dumps(payload), json.dumps(payload, indent=2), json.dumps({"inner": json.dumps(payload)})):
        masked = redact_secrets(text)
        parsed = json.loads(masked)
        if "inner" in parsed:
            json.loads(parsed["inner"])


def test_masking_nested_secrets_inside_json_containers():
    payload = {
        "api_key": {"token": "s3cr3t", "count": 2},
        "credentials": [{"password": "p1"}, {"password": None}],
    }
    parsed = json.loads(redact_secrets(json.dumps(payload)))
    assert parsed["api_key"]["token"] == "[redacted]"
    assert parsed["api_key"]["count"] == 2
    assert parsed["credentials"][0]["password"] == "[redacted]"
    assert parsed["credentials"][1]["password"] is None



def test_a_number_under_a_secret_name_is_masked_and_null_or_booleans_are_kept():
    parsed = json.loads(redact_secrets(json.dumps({"password": 1234, "token": None, "secret": True})))
    assert parsed == {"password": "[redacted]", "token": None, "secret": True}
    inner = json.loads(json.loads(redact_secrets(json.dumps({"inner": json.dumps({"password": 1234})})))["inner"])
    assert inner == {"password": "[redacted]"}


@pytest.mark.parametrize(("text", "secret"), [
    ("SECRET_KEY=django-insecure-abc123", "django-insecure"),
    ("SECRET_KEY_BASE=0123456789abcdef", "0123456789abcdef"),
    ("ENCRYPTION_KEY=0123456789abcdef", "0123456789abcdef"),
    ("redis://:hunter2pass@localhost:6379/0", "hunter2pass"),
    ("postgres://app:p@ssw0rd@db/x", "ssw0rd"),
    ("Authorization: token 0123456789abcdef0123", "0123456789abcdef0123"),
    ("npm_abcdefghijklmnopqrstuvwxyz0123456789", "npm_abcdefghij"),
    ("hf_abcdefghijklmnopqrstuvwxyz012345", "hf_abcdefghij"),
    ("pypi-AgEIcHlwaS5vcmc" + "a1B2" * 10, "a1B2a1B2"),
    ("AccountName=x;AccountKey=abcdefghij0123456789==", "abcdefghij"),
    ("-----BEGIN PGP PRIVATE KEY BLOCK-----\nlQOYBF\n-----END PGP PRIVATE KEY BLOCK-----", "lQOYBF"),
    ('password=",x y"', ",x y"),
    ('password="}x y"', "}x y"),
    ("password='a\"b c'", "b c"),
])
def test_further_secret_shapes_are_masked(text, secret):
    assert secret not in redact_secrets(text)
    assert secret not in json.loads(redact_secrets(json.dumps({"a": text, "b": 1})))["a"]


@pytest.mark.parametrize("text", [
    "https://u@host/x",
    "pypi-publish-and-release-workflow-for-the-package",
    "npm_config_registry and hf_hub_download are settings",
    "the primary_key = id column",
])
def test_lookalikes_are_untouched(text):
    assert redact_secrets(text) == text


def test_a_url_password_does_not_take_the_query():
    assert redact_secrets("https://u:pw@host?mail=a@b.com") == "https://u:[redacted]@host?mail=a@b.com"


ENDINGS = ["password:", "Password: ", "token=", "secret:", "api_key =", 'token: "', "password='", 'password="x',
           "password:\\", "--password", "Authorization:", "redis://:", "-----BEGIN RSA PRIVATE KEY-----"]
FOLLOWERS = ["x", "it's \"quoted\"", "a, b} c]", ", ", "}", ":", "", "-----END RSA PRIVATE KEY-----", "u@h", 5,
             None, True, {"k": "v'"}, ["'", 1]]


@pytest.mark.parametrize("ending", ENDINGS)
def test_one_line_json_stays_json(ending):
    value = f"I need the {ending}"
    for follower in FOLLOWERS:
        for payload in ({"m": value, "next": follower}, {"m": [value, follower], "z": "'\""},
                        {"a": {"m": value}, "next": follower}, {value: follower, "z": 1}):
            for separators in (None, (",", ":")):
                text = json.dumps(payload, separators=separators)
                assert json.loads(redact_secrets(text)).keys() and redact_secrets(text).count("\n") == 0, text
                nested = json.loads(redact_secrets(json.dumps({"inner": text})))["inner"]
                json.loads(nested)


def test_a_value_ending_like_a_secret_name_keeps_the_next_field():
    payload = {"message": "Password:", "next": "x", "note": "the token=", "n": 1}
    assert json.loads(redact_secrets(json.dumps(payload))) == payload


def test_a_note_ending_like_a_secret_name_stays_in_the_timeline(tmp_path):
    store = TaskStore(tmp_path, "me")
    store.update_task("CHG-0001-01", lambda s: {**s, "notes": [{"text": "I still need the token:", "at": "x"}],
                                                "blocked_reason": "waiting for the token:"}, "note")
    for line in (tmp_path / "CHG-0001-01.events.jsonl").read_text(encoding="utf-8").splitlines():
        json.loads(line)
    assert timeline.task_timeline(tmp_path, "CHG-0001-01")["rounds"]


def test_all_secret_patterns_masked_when_mixed():
    examples = [
        ("-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk\n-----END OPENSSH PRIVATE KEY-----", "b3BlbnNzaC1rZXk"),
        ("ghp_" + "a" * 36, "ghp_"),
        ("github_pat_" + "B" * 30, "github_pat_"),
        ("sk-ant-" + "c" * 30, "sk-ant-"),
        ("AKIA" + "ABCDEFGHIJKLMNOP", "AKIAABCDEFGHIJKLMNOP"),
        ("xoxb-" + "1234567890-abc", "xoxb-1234567890"),
        ("glpat-" + "d" * 24, "glpat-"),
        ("AIza" + "e" * 35, "AIza"),
        ("sk_live_" + "f" * 24, "sk_live_"),
        ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.dozjgNryP4J3jVmNHl0w5N", "eyJzdWIi"),
        ("npm_" + "g" * 36, "npm_"),
        ("hf_" + "h" * 30, "hf_"),
        ("pypi-AgEIcHlwaS5vcmc" + "i" * 20, "pypi-AgE"),
        ("https://user:s3cr3tpass@example.com/repo.git", "s3cr3tpass"),
        ("Authorization: Bearer abcdef1234567890", "abcdef1234567890"),
        ("cmd --password cli_secret_val --ok", "cli_secret_val"),
        ("DB_PASSWORD=assign_secret_val", "assign_secret_val"),
    ]
    mixed = " ".join(text for text, _ in examples)
    masked = redact_secrets(mixed)
    for _, secret in examples:
        assert secret not in masked
    assert json.loads(redact_secrets(json.dumps({"log": mixed})))["log"] == masked


@pytest.mark.parametrize(("text", "expected_unchanged"), [
    ("a" * 100_000, True),
    ("=" * 100_000, True),
    ("://" * 30_000, True),
    ("://:" * 25_000 + "@", True),
    ("://" + "u:p@" * 25_000, False),
    ("password=" + "a" * 100_000, False),
])
def test_pathological_inputs_finish_without_backtracking(text, expected_unchanged):
    import time

    t0 = time.monotonic()
    masked = redact_secrets(text)
    elapsed = time.monotonic() - t0
    assert elapsed < 5.0
    if expected_unchanged:
        assert masked == text
    else:
        assert "[redacted]" in masked

