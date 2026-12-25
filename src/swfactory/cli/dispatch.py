"""Parser construction, validation, dispatch, and output emission for `swfactory`."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Iterator
from typing import Any

from swfactory.cli.registry import COMMANDS, REGISTRY
from swfactory.cli.spec import Command, Group, Handler, Legacy, OneOf, Parser, UsageError
from swfactory.output import (
    COMPACT,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_USAGE,
    Compact,
    FactoryError,
    compact,
    error_envelope,
    mask_secrets,
    ok_envelope,
    render,
    verify_line,
)

LEVELS: tuple[tuple[str, str], ...] = (
    ("group", "<command>"),
    ("action", "<action>"),
    ("step", "<step>"),
)


def _iter_commands(nodes: tuple[Command | Group | Legacy, ...]) -> Iterator[Command]:
    for node in nodes:
        if isinstance(node, Group):
            yield from _iter_commands(node.commands)
        elif isinstance(node, Command):
            yield node


def _build_handlers() -> dict[str, Handler]:
    handlers: dict[str, Handler] = {}
    for node in REGISTRY:
        if isinstance(node, Legacy):
            handlers.update(node.handlers)
        elif isinstance(node, Group):
            for cmd in _iter_commands((node,)):
                handlers[cmd.name] = cmd.handler
        else:
            handlers[node.name] = node.handler
    return handlers


def _build_flag_rules() -> tuple[tuple[str, Callable[[argparse.Namespace], object], str], ...]:
    rules: list[tuple[str, Callable[[argparse.Namespace], object], str]] = []
    for node in REGISTRY:
        if isinstance(node, Legacy):
            rules.extend(node.rules)
        else:
            for cmd in _iter_commands((node,)):
                rules.extend((cmd.name, r.wrong, r.message) for r in cmd.rules)
    return tuple(rules)


def _build_markdown() -> dict[str, Callable[[dict[str, Any]], str]]:
    markdown: dict[str, Callable[[dict[str, Any]], str]] = {}
    for node in REGISTRY:
        if isinstance(node, Legacy):
            markdown.update(node.markdown)
        else:
            for cmd in _iter_commands((node,)):
                if cmd.markdown is not None:
                    markdown[cmd.name] = cmd.markdown
    return markdown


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
        if isinstance(node, Group):
            parents = [json_flag] if node.common_flags else []
            sub: Parser = subparsers.add_parser(leaf, help=node.help, parents=parents)
            if node.common_flags:
                sub.set_defaults(command=node.name)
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
        if isinstance(entry, Legacy):
            entry.build(groups, command)
        else:
            add(groups, entry, 1)
    return parser


def _validate(args: argparse.Namespace) -> None:
    for command, wrong, message in FLAG_RULES:
        if args.command == command and wrong(args):
            raise UsageError(message, f"swfactory {command} --help")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    as_json = "--json" in argv
    try:
        args = build_parser().parse_args(argv)
        args.full = getattr(args, "full", False)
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

    spec = COMMANDS.get(args.command)
    output_mode = spec.output if spec else (
        "exit_code" if args.command == "agent run" else
        "silent" if args.command == "agent-event" else "data"
    )
    if output_mode == "exit_code":  # the agent's own exit code; the banner was the output
        return int(data["exit_code"])
    if output_mode == "silent":  # silent: whatever a hook prints reaches the agent
        return EXIT_OK
    # A renderer gets the whole data; `task wait --full` prints it as any other command.
    markdown_unless_full = spec.markdown_unless_full if spec else (args.command == "task wait")
    markdown = None if as_json or (args.full and markdown_unless_full) else MARKDOWN.get(args.command)
    handled = data
    if not args.full and markdown is None:
        rule = spec.compact if spec else COMPACT.get(args.command, Compact())
        data = compact(rule, data)
    envelope = ok_envelope(data, warnings)
    line_fn = spec.line if spec else (verify_line if args.command == "task verify" else None)
    if not as_json and not args.full and line_fn is not None and (line := line_fn(dict(handled))):
        markdown = lambda _: "\n".join([line, *(f"warning: {w}" for w in warnings)])  # noqa: E731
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
