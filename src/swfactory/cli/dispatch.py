"""Parser construction, validation, dispatch, and output emission for `swfactory`."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Iterator
from typing import Any

from swfactory.cli.registry import COMMANDS, REGISTRY
from swfactory.cli.spec import Command, Group, Handler, OneOf, Parser, UsageError
from swfactory.core.output import (
    EXIT_ERROR,
    EXIT_OK,
    EXIT_USAGE,
    FactoryError,
    compact,
    error_envelope,
    mask_secrets,
    ok_envelope,
    render,
)

LEVELS: tuple[tuple[str, str], ...] = (
    ("group", "<command>"),
    ("action", "<action>"),
    ("step", "<step>"),
)


def _iter_commands(nodes: tuple[Command | Group, ...]) -> Iterator[Command]:
    for node in nodes:
        if isinstance(node, Group):
            yield from _iter_commands(node.commands)
        else:
            yield node


def _build_handlers() -> dict[str, Handler]:
    return {cmd.name: cmd.handler for cmd in _iter_commands(REGISTRY)}


def _build_flag_rules() -> tuple[tuple[str, Callable[[argparse.Namespace], object], str], ...]:
    return tuple(
        (cmd.name, r.wrong, r.message)
        for cmd in _iter_commands(REGISTRY)
        for r in cmd.rules
    )


def _build_markdown() -> dict[str, Callable[[dict[str, Any]], str]]:
    return {cmd.name: cmd.markdown for cmd in _iter_commands(REGISTRY) if cmd.markdown is not None}


HANDLERS: dict[str, Handler] = _build_handlers()
FLAG_RULES: tuple[tuple[str, Callable[[argparse.Namespace], object], str], ...] = _build_flag_rules()
MARKDOWN: dict[str, Callable[[dict[str, Any]], str]] = _build_markdown()


class _Version(argparse.Action):
    """`--version` reading the installed version only when asked: looking it up costs about 50 ms."""

    def __call__(self, parser: argparse.ArgumentParser, *args: Any, **kwargs: Any) -> None:
        from swfactory import __version__

        print(f"swfactory {__version__}")
        parser.exit()


def build_parser() -> Parser:
    json_flag = Parser(add_help=False)
    json_flag.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS, help="print one JSON object"
    )
    json_flag.add_argument(
        "--full", action="store_true", default=argparse.SUPPRESS,
        help="print everything, not the compact output")

    description = "swfactory: a local software factory for coding agents (Claude Code, Codex, Antigravity)."
    parser = Parser(prog="swfactory", description=description, parents=[json_flag])
    parser.add_argument("--version", action=_Version, nargs=0, help="show the version and exit")
    groups = parser.add_subparsers(dest="group", required=True, metavar="<command>")

    def command(subparsers: Any, name: str, full_name: str, help_text: str) -> Parser:
        sub: Parser = subparsers.add_parser(name, help=help_text, parents=[json_flag])
        sub.set_defaults(command=full_name)
        return sub

    def add(subparsers: Any, node: Command | Group, depth: int) -> None:
        leaf = node.name.split()[-1]
        if isinstance(node, Group):  # --json/--full also go after a group (`task --json list`)
            sub: Parser = subparsers.add_parser(leaf, help=node.help, parents=[json_flag])
            dest, metavar = LEVELS[depth]
            children = sub.add_subparsers(dest=dest, required=True, metavar=metavar)
            for child in node.commands:
                add(children, child, depth + 1)
            return
        sub = command(subparsers, leaf, node.name, node.help)
        for item in node.args:
            target: Any = sub.add_mutually_exclusive_group(required=item.required) if isinstance(item, OneOf) else sub
            for a in (item.args if isinstance(item, OneOf) else (item,)):
                target.add_argument(*a.flags, **a.options)

    for entry in REGISTRY:
        add(groups, entry, 1)
    return parser


def _validate(args: argparse.Namespace) -> None:
    for command, wrong, message in FLAG_RULES:
        if args.command == command and wrong(args):
            raise UsageError(message, f"swfactory {command} --help")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    # Before parsing succeeds, only an option `--json` (not a value after `--`) asks for JSON.
    as_json = "--json" in argv[:argv.index("--")] if "--" in argv else "--json" in argv
    try:
        args = build_parser().parse_args(argv)
        args.full = getattr(args, "full", False)
        as_json = getattr(args, "json", False)
        _validate(args)
    except UsageError as exc:
        error = FactoryError("usage_error", str(exc), EXIT_USAGE, next=exc.next)
        return _emit(error_envelope(error), as_json, EXIT_USAGE)

    handler = HANDLERS[args.command]
    try:
        data, warnings = handler(args)
    except FactoryError as exc:
        return _emit(error_envelope(exc, args.full), as_json, exc.exit_code)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001 - last resort: still answer with the contract
        error = FactoryError("unexpected_error", f"{type(exc).__name__}: {exc}", EXIT_ERROR)
        return _emit(error_envelope(error), as_json, EXIT_ERROR)

    spec = COMMANDS[args.command]
    if spec.output == "exit_code":  # the agent's own exit code; the banner was the output
        return int(data["exit_code"])
    if spec.output == "silent":  # silent: whatever a hook prints reaches the agent
        return EXIT_OK
    # A renderer gets the whole data; `task wait --full` prints it as any other command.
    markdown = None if as_json or (args.full and spec.markdown_unless_full) else MARKDOWN.get(args.command)
    handled = data
    if not args.full and markdown is None:
        data = compact(spec.compact, data)
    envelope = ok_envelope(data, warnings)
    if not as_json and not args.full and spec.line is not None and (line := spec.line(dict(handled))):
        markdown = lambda _: "\n".join([line, *(f"warning: {w}" for w in warnings)])  # noqa: E731
    elif markdown is not None and warnings:  # a page (report, task wait) still shows the warnings after it
        page = markdown
        markdown = lambda d: "\n".join([page(d), *(f"warning: {w}" for w in warnings)])  # noqa: E731
    return _emit(envelope, as_json, EXIT_OK, markdown)


def _emit(envelope: dict[str, Any], as_json: bool, code: int,
          markdown: Callable[[dict[str, Any]], str] | None = None) -> int:
    stream = sys.stdout if as_json or envelope["ok"] else sys.stderr
    text = markdown(envelope["data"]) if markdown and envelope["ok"] else render(envelope, as_json)
    try:
        print(mask_secrets(text), file=stream)  # every error message too: git's stderr may carry a remote URL
    except BrokenPipeError:  # `swfactory ... | head`: the reader left, nothing to report
        pass
    return code


def run() -> None:
    for stream in (sys.stdout, sys.stderr):  # Windows pipes default to the ANSI code page
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
