"""Closed CLI surface, JSON envelopes and validation before dispatch."""
from __future__ import annotations

import argparse
from functools import cache
import json
import sys
import uuid

from pydantic import ValidationError

from krita_relay.contract.registry.catalog import CATALOG, lookup, mounted
from krita_relay.contract.registry.models import GlobalOptions
from krita_relay.contract.wire import protocol
from . import envelope
from .config import load_config
from .validation import format_validation_error, validate_command
from .version import __version__

_GLOBAL_FLAGS = {"--dry-run"}
_GLOBAL_VALUES = {"--jq", "--timeout", "--layer"}
_COMMAND_WORDS = frozenset(entry.argv[0] for entry in CATALOG)


@cache
def _parser_fields(model) -> tuple[tuple[str, str | None, str], ...]:
    fields = []
    for name, shape in model.model_json_schema()["properties"].items():
        variants = [item for item in shape.get("anyOf", []) if item.get("type") != "null"]
        non_null = next((item for item in variants if item.get("type") == "number"),
                        variants[0] if variants else shape)
        flag = "--" + name.replace("_", "-")
        help_text = shape.get("description", name.replace("_", " "))
        if shape.get("default") is not None:
            help_text += f" (default: {shape['default']})"
        fields.append((flag, non_null.get("type"), help_text.replace("%", "%%")))
    return tuple(fields)


_VALUE_TAKING_OPTIONS = frozenset(
    flag for entry in CATALOG for flag, kind, _ in _parser_fields(entry.model) if kind != "boolean"
)


class ParseError(protocol.OpError):
    pass


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def error(self, message):
        raise ParseError(protocol.INVALID_PARAMS, message)


def main(argv=None):
    accepted = protocol.monotonic()
    request_id = uuid.uuid4().hex
    domain, command = "cli", "(parse-error)"
    try:
        config = load_config()
        raw = list(sys.argv[1:] if argv is None else argv)
        args, global_values = _extract_globals(raw)
        domain, command = _identity(args)
        parsed = vars(build_parser().parse_args(args))
        if parsed.pop("_version", False):
            print(__version__)
            return 0
        entry = lookup(domain, command)
        if entry is None:
            raise protocol.OpError(protocol.INVALID_PARAMS, "A mounted command is required")
        global_values.setdefault("timeout", config["request"]["default_timeout_seconds"])
        try:
            global_values["timeout"] = float(global_values["timeout"])
        except (ValueError, TypeError):
            raise protocol.OpError(protocol.INVALID_PARAMS, "--timeout must be a positive number") from None
        options = GlobalOptions.model_validate(global_values).model_dump()
        if options["doc_info"] and (domain, command) != ("cli", "status") and options["doc"] is None:
            raise protocol.OpError(protocol.INVALID_PARAMS, "--doc requires a document id or name for this command")
        projection = envelope.jq_path(options["jq"])
        params = {key: value for key, value in parsed.items()
                  if not key.startswith("_") and key not in {"doc", "layer", "timeout", "dry_run", "jq"} and value is not None}
        params = validate_command(entry, params, options, view_max_size=config["canvas"]["view_max_size"])
        schema_target = None
        if domain == "schema" and command == "inspect":
            schema_target = lookup(params["domain"], params["command"])
            if schema_target is None:
                raise protocol.OpError(protocol.UNSUPPORTED_OPERATION, "The requested command is not mounted")
        deadline_mono = accepted + options["timeout"]
        protocol.remaining(deadline_mono)
        if options["dry_run"]:
            result = {"dry_run": True, "request": {"domain": domain, "command": command, "params": params}}
        elif domain == "schema":
            result = _schema(command, schema_target, config, full=params.get("full", False))
        elif (domain, command) == ("cli", "setup"):
            from .installer import setup
            result = setup(**params, deadline_mono=deadline_mono)
        elif (domain, command) == ("bridge", "install"):
            from .installer import install_bridge
            result = install_bridge(deadline_mono=deadline_mono)
        elif (domain, command) == ("skill", "install"):
            from .installer import install_skill
            result = install_skill(**params, deadline_mono=deadline_mono)
        elif (domain, command) == ("cli", "doctor"):
            from .doctor import doctor
            result = doctor(request_id=request_id, deadline_mono=deadline_mono, config=config)
        else:
            from .kernel import execute
            result = execute(domain, command, params, request_id=request_id,
                             deadline_mono=deadline_mono, config=config, options=options)
        response = envelope.success(domain, command, request_id, result, projection)
        exit_code = 0
    except SystemExit as exc:
        return int(exc.code or 0)
    except ValidationError as exc:
        error = protocol.OpError(protocol.INVALID_PARAMS, format_validation_error(exc))
        response = envelope.failure(domain, command, request_id, error)
        exit_code = 1
    except ParseError as exc:
        response = envelope.failure("cli", "(parse-error)", request_id, exc)
        exit_code = 1
    except protocol.OpError as exc:
        response = envelope.failure(domain, command, request_id, exc)
        exit_code = 1
    except (OSError, ValueError) as exc:
        response = envelope.failure(domain, command, request_id,
                                    protocol.OpError(protocol.OPERATION_FAILED, str(exc)))
        exit_code = 1
    print(json.dumps(response, separators=(",", ":"), allow_nan=False))
    return exit_code


def build_parser():
    parser = Parser(prog="krita-relay", description="Control Krita 5 on macOS and Windows through KritaRelay Bridge.")
    parser.add_argument("--version", "-V", action="store_true", dest="_version", help="Print CLI release")
    _add_global_help(parser, mounted())
    roots = parser.add_subparsers(dest="_root")
    groups = {}
    for entry in mounted():
        if entry.domain == "schema":
            if "schema" not in groups:
                p = roots.add_parser("schema", help="List or inspect command schemas")
                _add_global_help(p, [entry])
                p.add_argument("domain", nargs="?")
                p.add_argument("command", nargs="?")
                p.add_argument("--full", action=argparse.BooleanOptionalAction, default=None,
                               help="Include full JSON Schema params for every mounted command (default: False)")
                groups["schema"] = p
            continue
        if len(entry.argv) == 1:
            p = roots.add_parser(entry.argv[0], help=entry.summary.replace("%", "%%"), description=entry.summary)
        else:
            if entry.domain not in groups:
                p = roots.add_parser(entry.domain, help=f"{entry.domain.capitalize()} commands")
                _add_global_help(p, [item for item in mounted() if item.domain == entry.domain])
                groups[entry.domain] = p.add_subparsers(dest="_shortcut", required=True)
            p = groups[entry.domain].add_parser(entry.command, help=entry.summary.replace("%", "%%"), description=entry.summary)
        _add_global_help(p, [entry])
        for flag, kind, help_text in _parser_fields(entry.model):
            if kind == "boolean":
                p.add_argument(flag, action=argparse.BooleanOptionalAction, default=None, help=help_text)
            else:
                value_type = {"integer": int, "number": float, "string": str}.get(kind, _json)
                p.add_argument(flag, type=value_type, help=help_text)
    return parser


def _add_global_help(parser, commands):
    group = parser.add_argument_group("global options (accepted before or after the command)")
    if any("doc" not in command.forbidden_options for command in commands):
        bare_doc = any(command.command == "status" for command in commands)
        help_text = "Document ID or name"
        if bare_doc:
            help_text += ". Use status --doc to inspect the active document"
        group.add_argument("--doc", nargs="?" if bare_doc else None, help=help_text)
    if any("layer" not in command.forbidden_options for command in commands):
        group.add_argument("--layer", help="Layer UUID or name")
    group.add_argument("--timeout", help="Deadline in seconds for requests and pre-swap install steps (default: configured 60)")
    group.add_argument("--dry-run", action="store_true", help="Validate locally without executing")
    group.add_argument("--jq", help="Project result using a dot-separated field path")


def _has_command_word(tokens: list[str]) -> bool:
    skip_next = False
    for token in tokens:
        if skip_next:
            skip_next = False
            continue
        if token == "--":
            break
        key, equals, _ = token.partition("=")
        if not equals and key in (_GLOBAL_VALUES | _VALUE_TAKING_OPTIONS):
            skip_next = True
            continue
        if not token.startswith("-") and token in _COMMAND_WORDS:
            return True
    return False


def _extract_globals(raw):
    args, values = [], {}
    index = 0
    expect_value = False
    while index < len(raw):
        token = raw[index]
        if expect_value:
            args.append(token)
            expect_value = False
            index += 1
            continue
        if token == "--":
            args.extend(raw[index:])
            break
        key, equals, inline = token.partition("=")
        if key in _GLOBAL_FLAGS:
            if equals:
                raise protocol.OpError(protocol.INVALID_PARAMS, f"{key} does not accept a value")
            values[key[2:].replace("-", "_")] = True
        elif key in _GLOBAL_VALUES:
            if not equals:
                index += 1
                if index >= len(raw) or raw[index].startswith("-"):
                    raise protocol.OpError(protocol.INVALID_PARAMS, f"{key} requires a value")
                inline = raw[index]
            values[key[2:]] = inline
        elif key == "--doc":
            values["doc_info"] = True
            if equals:
                values["doc"] = inline
            elif index + 1 < len(raw) and not raw[index + 1].startswith("-"):
                bare_status = not args and raw[index + 1] == "status" and not _has_command_word(raw[index + 2:])
                if not bare_status:
                    index += 1
                    values["doc"] = raw[index]
        else:
            args.append(token)
            if not equals and key in _VALUE_TAKING_OPTIONS:
                expect_value = True
        index += 1
    return args, values


def _identity(args):
    if not args:
        return "cli", "(parse-error)"
    if args[0] == "schema":
        return "schema", "inspect" if len(args) > 1 and not args[1].startswith("-") else "list"
    for entry in mounted():
        if args[:len(entry.argv)] == list(entry.argv):
            return entry.domain, entry.command
    return "cli", "(parse-error)"


def _json(value):
    try:
        return json.loads(value)
    except ValueError:
        raise argparse.ArgumentTypeError("value must be valid JSON") from None


def _schema(command, target, config, *, full=False):
    if command == "list":
        if not full:
            return {
                "commands": [entry.summary_schema() for entry in mounted()],
                "hint": "Use --full for all parameters or inspect one command with 'schema canvas +view' or 'schema cli batch'",
            }
        return {"commands": [_command_schema(entry, config) for entry in mounted()]}
    return _command_schema(target, config)


def _command_schema(entry, config):
    result = entry.schema()
    if (entry.domain, entry.command) == ("canvas", "+view"):
        result["params"]["properties"]["max_size"]["default"] = config["canvas"]["view_max_size"]
    return result
