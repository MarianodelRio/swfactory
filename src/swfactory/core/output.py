"""JSON envelope, exit codes and human formatting shared by every command."""

from __future__ import annotations

import contextlib
import contextvars
import json
import re
from collections.abc import Callable, Iterator, Mapping
from pathlib import PurePath
from typing import Any, NamedTuple

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_PRECONDITION = 3
EXIT_CONFLICT = 4
EXIT_UNAVAILABLE = 5


_ERROR_SINK: contextvars.ContextVar[Callable[..., Any] | None] = contextvars.ContextVar("error_sink", default=None)


@contextlib.contextmanager
def capture_errors(sink: Callable[..., Any]) -> Iterator[None]:
    """Route background read failures in this context to `sink`."""
    token = _ERROR_SINK.set(sink)
    try:
        yield
    finally:
        _ERROR_SINK.reset(token)


def report_error(job: str, detail: str, **params: Any) -> None:
    """Send a background failure of `job` to the active `capture_errors` sink, if any."""
    sink = _ERROR_SINK.get()
    if sink is not None:
        sink(job, detail, **params)


class FactoryError(Exception):
    """An expected failure: short snake_case code, message for the person, exit code and, when
    there are several problems, one line per problem in `details`. `next` is one line: the exact
    command or action that fixes it."""

    unconfirmed: bool = False

    def __init__(
        self, code: str, message: str, exit_code: int = EXIT_ERROR, details: list[str] | None = None,
        next: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.details = details or []
        self.next = next


def ok_envelope(data: Mapping[str, Any], warnings: list[str] | None = None) -> dict[str, Any]:
    return {"ok": True, "data": data, "warnings": list(warnings or [])}


MAX_DETAILS = 5


def _cap(details: list[str]) -> list[str]:
    """The first five details, each cut to its last five lines (a command's output ends with why)."""
    kept = ["\n".join(str(d).rstrip().splitlines()[-MAX_DETAILS:]) for d in details[:MAX_DETAILS]]
    if len(details) > MAX_DETAILS:
        kept.append(f"… and {len(details) - MAX_DETAILS} more (use --full)")
    return kept


def error_envelope(error: FactoryError, full: bool = False) -> dict[str, Any]:
    body: dict[str, Any] = {"code": error.code, "message": error.message}
    if error.next:
        body["next"] = error.next
    if error.details:
        body["details"] = error.details if full else _cap(error.details)
    return {"ok": False, "error": body, "warnings": []}


def render(envelope: dict[str, Any], as_json: bool) -> str:
    if as_json:
        return json.dumps(envelope, ensure_ascii=False)
    if envelope["ok"]:
        lines = _human(envelope["data"], 0)
    else:
        error = envelope["error"]
        lines = [f"error ({error['code']}): {error['message']}"]
        lines += [f"  - {d}" for d in error.get("details", [])]
        lines += [f"next: {error['next']}"] if "next" in error else []
    lines += [f"warning: {w}" for w in envelope["warnings"]]
    return "\n".join(lines)


def _human(value: Any, indent: int) -> list[str]:
    pad = "  " * indent
    if isinstance(value, dict):
        lines = []
        for key, item in value.items():
            if isinstance(item, dict | list) and item:
                lines.append(f"{pad}{key}:")
                lines += _human(item, indent + 1)
            else:
                lines.append(f"{pad}{key}: {_scalar(item)}")
        return lines
    if isinstance(value, list):
        lines = []
        for item in value:
            if isinstance(item, dict | list) and item:
                lines.append(f"{pad}-")
                lines += _human(item, indent + 1)
            else:
                lines.append(f"{pad}- {_scalar(item)}")
        return lines
    return [f"{pad}{_scalar(value)}"]


def _scalar(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, dict | list):
        return "none"
    return str(value)


# --- Compact output -------------------------------------------------------------------------------
# Handlers return everything; without `--full` this is what is printed.

LONG_STRING = 2000
LINE_KEPT = 200
FAILURE_LINES = 20




def compact_checks(data: dict[str, Any]) -> dict[str, Any]:
    checks = {}
    for name, result in data["checks"].items():
        kept = {"status": result["status"], "seconds": result.get("seconds")}
        if result["status"] != "passed":
            kept["output"] = "\n".join(result.get("output", "").splitlines()[-FAILURE_LINES:])
            if result.get("log"):
                kept["log"] = result["log"]
        checks[name] = kept
    return {**data, "checks": checks}


ALL = "*"


class Compact(NamedTuple):
    keep: tuple[str, ...] | Callable[[dict[str, Any]], dict[str, Any]] | None = None
    payload: tuple[str, ...] = ()  # keys whose lists and strings are what the command is for; ALL: everything


def compact(rule: Compact, data: Mapping[str, Any]) -> Mapping[str, Any]:
    """`data` as an agent needs it: the command's own projection (`rule`), then a
    long list of objects as `{count, latest}` and a long string as its first line."""
    if ALL in rule.payload:
        return data
    if callable(rule.keep):
        data = rule.keep(dict(data))
    elif rule.keep:
        data = {key: data[key] for key in rule.keep if key in data}
    return {key: value if key in rule.payload else _shrink(value, rule.payload) for key, value in data.items()}


def _shrink(value: Any, payload: tuple[str, ...]) -> Any:
    if isinstance(value, dict):
        return {k: v if k in payload else _shrink(v, payload) for k, v in value.items()}
    if isinstance(value, list):
        if len(value) > 1 and all(isinstance(item, dict) for item in value):
            return {"count": len(value), "latest": _shrink(value[-1], payload)}
        return [_shrink(item, payload) for item in value]
    if isinstance(value, str) and len(value) > LONG_STRING:
        first = value.split("\n", 1)[0][:LINE_KEPT]
        return f"{first}… ({len(value)} chars, use --full)"
    return value


# Common secret shapes. Values stop at quotes, commas and backslashes, and quoted or multiline ones never
# run past the end of a JSON string, so that masking one-line JSON keeps it valid.
# A quote, possibly inside escaped JSON, followed by what only comes after a JSON string.
_STRING_END = r"""\\?"\s*(?:$|:|[}\]]\s*(?:[,}\]]|$)|,\s*(?:\\?"|[{\[\d-]|true\b|false\b|null\b))"""
_PRIVATE_KEY_MARK = r"[A-Z ]*PRIVATE KEY(?: BLOCK)?-----"  # also PGP's `... PRIVATE KEY BLOCK`
PRIVATE_KEY = re.compile(
    r"-----BEGIN " + _PRIVATE_KEY_MARK + r"(?:(?!" + _STRING_END + r").)*?-----END " + _PRIVATE_KEY_MARK, re.DOTALL)
# Token patterns omit leading `\b` so sre uses its C-level prefix search; `_sub_word_start` checks `\b`.
_TOKEN_PATTERNS = [
    (("ghp_", "gho_", "ghu_", "ghs_", "ghr_"), re.compile(r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}")),
    (("github_pat_",), re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    (("sk-",), re.compile(r"sk-[A-Za-z0-9_-]{20,}")),
    (("AKIA", "ASIA"), re.compile(r"(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (("xoxa-", "xoxb-", "xoxp-", "xoxr-", "xoxs-"), re.compile(r"xox[abprs]-[A-Za-z0-9-]{10,}")),
    (("glpat-",), re.compile(r"glpat-[A-Za-z0-9_-]{20,}")),
    (("AIza",), re.compile(r"AIza[A-Za-z0-9_-]{35}")),
    (("sk_live_", "sk_test_", "rk_live_", "rk_test_"), re.compile(r"[sr]k_(?:live|test)_[A-Za-z0-9]{16,}")),
    (("eyJ",), re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+")),  # JWT
    (("npm_",), re.compile(r"npm_[A-Za-z0-9]{36,}")),  # npm
    (("hf_",), re.compile(r"hf_[A-Za-z0-9]{30,}")),  # Hugging Face
    (("pypi-AgE",), re.compile(r"pypi-AgE[A-Za-z0-9_-]{20,}")),  # PyPI: every token starts `pypi-AgE`
]
SECRET_PATTERNS = [(("PRIVATE KEY",), PRIVATE_KEY), *_TOKEN_PATTERNS]
# The password of `scheme://[user]:password@host`. It may hold `@`: it runs to the last one before the path or query.
URL_CREDENTIALS = re.compile(r"(://[^/\s:@\"'\\]*:)[^@\s/\"'\\]+(?:@[^@\s/\"'\\?#]*)*(?=@)")
# The credential of `Bearer x` / `Authorization: Basic x` / `Authorization: token x`.
_AUTH_BODY = r"(bearer\s+|authorization\s*[:=]\s*(?:(?:basic|token)\s+)?)[A-Za-z0-9._~+/=-]{8,}"
AUTHORIZATION = re.compile(r"\b" + _AUTH_BODY, re.IGNORECASE)
_AUTHORIZATION_AT = re.compile(_AUTH_BODY, re.IGNORECASE)
# `--password x` (a space instead of `=`).
SECRET_FLAG = re.compile(
    r"(?i)(--?(?:password|passwd|passphrase|token|secret|api[_-]?key)\s+)[^\s\-\"',\\][^\s\"',\\]*")
SECRET_NAME = (r"(?:password|passwd|passphrase|secret[_-]?access[_-]?key|secret[_-]?key(?:[_-]?base)?|secret|token"
               r"|api[_-]?key|access[_-]?key|account[_-]?key|encryption[_-]?key|credentials|private[_-]?key)")
# Also a prefixed name such as `DB_PASSWORD=` or `API_TOKEN:` (`_` is a word character, so `\b` alone misses it).
# The value is quoted (possibly with spaces, possibly inside escaped JSON) or runs to a space, quote, comma or brace.
# The quote of `"password:"` closes a JSON string, it does not open a value. `\\\"` is a quote inside an escaped value.
SECRET_ASSIGNMENT = re.compile(
    r"(?i)(" + SECRET_NAME + r"""\\?["']?\s*[=:]\s*)(?:(?!""" + _STRING_END + r""")(?:(")(?:[^"\\\n]|\\.)*"|"""
    r"""(\\"|\\?')(?:(?!""" + _STRING_END + r""")(?:\\{4}|\\{3}["']|[^\\\n]|\\.))*?\3)|([^\s"',\\{}\[\]]+))""")
_JSON_KEY_COLON = re.compile(r'(\\?)"\s*:\s*$')  # group 1: the key is inside escaped JSON
_JSON_KEEP = re.compile(r"^(?:null|true|false)$")  # no secret in them: kept as they are
_JSON_NUMBER = re.compile(r"^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?$")
SECRET_FILES = (".env", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa", "id_ecdsa", "id_ed25519", ".env.*")
MASK = "[redacted]"
_AUTH_WORDS = ("bearer", "authorization")
_FLAG_WORDS = ("-pass", "-token", "-secret", "-api")
# Every SECRET_NAME alternative starts with one of these exact prefixes.
_ASSIGNMENT_WORDS = (
    "password", "passwd", "passphrase", "secret", "token", "credentials",
    "api_key", "api-key", "apikey",
    "access_key", "access-key", "accesskey",
    "account_key", "account-key", "accountkey",
    "encryption_key", "encryption-key", "encryptionkey",
    "private_key", "private-key", "privatekey",
)
_FOLLOW_NORMAL = frozenset("'\"\\=:")
_FOLLOW_SECRET = frozenset("_-\"'\\=:aAkK")


def _is_word_boundary_before(text: str, idx: int) -> bool:
    return idx == 0 or not (text[idx - 1].isalnum() or text[idx - 1] == "_")


def _sub_word_start(pattern: re.Pattern[str], text: str) -> str:
    """Substitute `pattern` only at word boundaries without a leading `\\b` in the regex."""
    out: list[str] = []
    last = 0
    pos = 0
    n = len(text)
    while pos < n:
        match = pattern.search(text, pos)
        if match is None:
            break
        start = match.start()
        if not _is_word_boundary_before(text, start):
            pos = start + 1
            continue
        out.append(text[last:start])
        out.append(MASK)
        last = pos = match.end()
    if not out:
        return text
    out.append(text[last:])
    return "".join(out)


def _sub_at_words(
    pattern: re.Pattern[str],
    words: tuple[str, ...],
    text: str,
    lower: str,
    repl: Callable[[re.Match[str]], str],
    can_start: Callable[[str, int, str], bool],
) -> str:
    """Match `pattern` only at C-found occurrences of `words` in `lower`."""
    present = [w for w in words if w in lower]
    if not present:
        return text
    out: list[str] = []
    last = 0
    pos = 0
    next_idx = {w: lower.find(w) for w in present}
    while next_idx:
        word, idx = min(next_idx.items(), key=lambda item: item[1])
        if idx < pos:
            nxt = lower.find(word, pos)
            if nxt == -1:
                del next_idx[word]
            else:
                next_idx[word] = nxt
            continue
        if can_start(text, idx, word):
            match = pattern.match(text, idx)
            if match is not None:
                out.append(text[last:idx])
                out.append(repl(match))
                last = pos = match.end()
            else:
                pos = idx + 1
        else:
            pos = idx + 1
        nxt = lower.find(word, pos)
        if nxt == -1:
            del next_idx[word]
        else:
            next_idx[word] = nxt
    if not out:
        return text
    out.append(text[last:])
    return "".join(out)


def _can_start_auth(text: str, idx: int, _word: str) -> bool:
    return _is_word_boundary_before(text, idx)


def _can_start_assignment(text: str, idx: int, word: str) -> bool:
    after = idx + len(word)
    if after >= len(text):
        return False
    ch = text[after]
    return ch in (_FOLLOW_SECRET if word == "secret" else _FOLLOW_NORMAL) or ch.isspace()


def mask_secrets(text: str) -> str:
    if "-----BEGIN " in text and "PRIVATE KEY" in text:
        text = PRIVATE_KEY.sub(MASK, text)
    for literals, pattern in _TOKEN_PATTERNS:
        if any(literal in text for literal in literals):
            text = _sub_word_start(pattern, text)
    if "://" in text and "@" in text:
        text = URL_CREDENTIALS.sub(lambda m: f"{m.group(1)}{MASK}", text)
    lower = text.lower()
    same_len = len(lower) == len(text)
    if same_len:
        masked = _sub_at_words(
            _AUTHORIZATION_AT, _AUTH_WORDS, text, lower, lambda m: f"{m.group(1)}{MASK}", _can_start_auth
        )
        if masked is not text:
            text = masked
            lower = text.lower()
            same_len = len(lower) == len(text)
    elif "bearer" in lower or "authorization" in lower:
        text, count = AUTHORIZATION.subn(lambda m: f"{m.group(1)}{MASK}", text)
        if count:
            lower = text.lower()
            same_len = len(lower) == len(text)
    if "-" in text and any(word in lower for word in _FLAG_WORDS):
        text, count = SECRET_FLAG.subn(lambda m: f"{m.group(1)}{MASK}", text)
        if count:
            lower = text.lower()
            same_len = len(lower) == len(text)
    if "=" in text or ":" in text:
        if same_len:
            text = _sub_at_words(
                SECRET_ASSIGNMENT, _ASSIGNMENT_WORDS, text, lower, _mask_assignment, _can_start_assignment
            )
        elif any(word in lower for word in _ASSIGNMENT_WORDS):
            text = SECRET_ASSIGNMENT.sub(_mask_assignment, text)
    return text


def _mask_assignment(match: re.Match[str]) -> str:
    quote = match.group(2) or match.group(3) or ""  # kept, so that masked JSON stays valid
    key = None if quote else _JSON_KEY_COLON.search(match.group(1))
    if key and _JSON_KEEP.match(match.group(4) or ""):
        return match.group(0)
    if key and _JSON_NUMBER.match(match.group(4) or ""):  # a JSON number: a quoted mask keeps it valid
        quote = key.group(1) + '"'
    return f"{match.group(1)}{quote}{MASK}{quote}"


def is_secret_file(path: str) -> bool:
    name = PurePath(path).name
    return any(PurePath(name).match(pattern) for pattern in SECRET_FILES)
