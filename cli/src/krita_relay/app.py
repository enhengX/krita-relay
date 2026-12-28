"""Closed CLI surface, JSON envelopes and validation before dispatch."""
from __future__ import annotations

import argparse
from contextvars import ContextVar
from functools import cache
import json
import sys
import uuid

from krita_relay.contract.registry.catalog import CATALOG, _model_schema, lookup, mounted
from krita_relay.contract.wire import protocol
from . import envelope
from .version import __version__

_GLOBAL_FLAGS = {"--dry-run"}
_GLOBAL_VALUES = {"--jq", "--timeout", "--layer"}
_COMMAND_WORDS = frozenset(entry.argv[0] for entry in CATALOG)
_GROUPS = frozenset(entry.argv[0] for entry in CATALOG if len(entry.argv) > 1)


def _flag(name: str) -> str:
    return "--" + name.replace("_", "-")


@cache
def _parser_fields(model) -> tuple[tuple[str, str | None, str], ...]:
    fields = []
    for name, shape in _model_schema(model)["properties"].items():
        variants = [item for item in shape.get("anyOf", []) if item.get("type") != "null"]
        non_null = next((item for item in variants if item.get("type") == "number"),
                        variants[0] if variants else shape)
        help_text = shape.get("description", name.replace("_", " "))
        if shape.get("default") is not None:
            help_text += f" (default: {shape['default']})"
        fields.append((_flag(name), non_null.get("type"), help_text.replace("%", "%%")))
    return tuple(fields)


# Global extraction only needs option arity. Generating every schema here
# would also build validators for all commands before selecting one.
@cache
def _value_taking_options():
    return frozenset(
        _flag(name) for entry in CATALOG for name, field in entry.model.model_fields.items()
        if field.annotation not in (bool, bool | None)
    )


class ParseError(protocol.OpError):
    pass


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def error(self, message):
        raise ParseError(protocol.INVALID_PARAMS, message)


# A configuration file can first appear in the middle of a long-lived
# session. Exclude the one-time model import, even then, but never the
# actual file read or model validation. Isolate simultaneous callers.
_config_import_seconds = ContextVar("config_import_seconds", default=0.0)


@cache
def _config_module():
    from . import config
    return config


def load_config():
    if _no_config():
        return {"canvas": {"view_max_size": 1024, "view_ttl_seconds": 3600, "view_max_files": 100},
                "request": {"default_timeout_seconds": 60, "bridge_queue_limit": 8}}
    start = protocol.monotonic()
    module = _config_module()
    _config_import_seconds.set(protocol.monotonic() - start)
    return module.load_config()


def _catalog_query(args):
    # Only these exact invocations are independent of parameter schemas.
    if len(args) == 1:
        return args[0] in ("--help", "-h", "--version", "-V", "schema")
    return len(args) == 2 and args[0] in _GROUPS and args[1] in ("--help", "-h")


def _no_config():
    # Even informational queries must report existing configuration errors.
    try:
        return not (protocol.config_dir() / "config.toml").exists()
    except (OSError, ValueError, protocol.OpError):
        return False


@cache
def _parser(entry, summaries_only=False):
    # Only mounted entries reach this private cache. build_parser stays
    # independent for callers that want to customize a parser.
    return build_parser(entry, summaries_only=summaries_only)


def _params(parsed):
    return {key: value for key, value in parsed.items()
            if not key.startswith("_") and key not in {"doc", "layer", "timeout", "dry_run", "jq"} and value is not None}


def _common_request(raw):
    # Do not run actions that write help or exit speculatively. Unrecognized
    # options must use the full catalog to resolve global option boundaries.
    if not isinstance(raw, (list, tuple)) or not raw:
        return None
    if raw[0] not in ("status", "canvas", "file", "batch", "undo") and not raw[0].startswith("--"):
        return None
    from .common_params import FIELDS, VALUE_OPTIONS

    if any(arg.startswith(("-h", "-V", "--help", "--version")) or arg == "--" for arg in raw):
        return None
    try:
        args, values = _extract_globals(raw, VALUE_OPTIONS)
        entry = lookup(*_identity(args))
        if entry is None or entry.model_name not in FIELDS:
            return None
        if entry.model_name == "EmptyParams" and entry.command != "status":
            return None
        params = _params(vars(_parser(entry).parse_args(args)))
        return entry, values, params
    except (protocol.OpError, ValueError):
        return None


def main(argv=None):
    raw = sys.argv[1:] if argv is None else argv
    if isinstance(raw, (list, tuple)) and _catalog_query(raw) and _no_config():
        if len(raw) == 1 and raw[0] == "schema":
            result = _schema("list", None, None)
            response = envelope.success("schema", "list", uuid.uuid4().hex, result)
            print(json.dumps(response, separators=(",", ":"), allow_nan=False))
            return 0
        if raw[0] in ("--version", "-V"):
            print(__version__)
            return 0
        try:
            _parser(None, True).parse_args(raw)
        except SystemExit as exc:
            return int(exc.code or 0)

    accepted = protocol.monotonic()
    parsed_common = _common_request(raw)
    prepared = None
    if parsed_common is not None:
        from .common_params import prepare

        try:
            prepared = prepare(*parsed_common)
        except ValueError:
            # Keep the original model's error, including its command and field.
            pass
    if prepared is None:
        # Exclude validator imports, but keep the elapsed parsing time even
        # when a mixed batch needs full validation after decoding its JSON.
        loading = protocol.monotonic()
        from .validation import validate_request

        _config_module()
        accepted += protocol.monotonic() - loading
    request_id = uuid.uuid4().hex
    domain, command = "cli", "(parse-error)"
    try:
        token = _config_import_seconds.set(0.0)
        try:
            config = load_config()
            accepted += _config_import_seconds.get()
        finally:
            _config_import_seconds.reset(token)
        if parsed_common is None:
            args, global_values = _extract_globals(list(raw))
            domain, command = _identity(args)
            entry = lookup(domain, command)
            parsed = vars(_parser(entry).parse_args(args))
            if parsed.pop("_version", False):
                print(__version__)
                return 0
            if entry is None:
                raise protocol.OpError(protocol.INVALID_PARAMS, "A mounted command is required")
            params = _params(parsed)
        else:
            entry, global_values, params = parsed_common
            domain, command = entry.domain, entry.command
        if prepared is None:
            options, params, projection = validate_request(entry, global_values, params, config)
        else:
            options, params = prepared
            if options["timeout"] is None:
                options["timeout"] = float(config["request"]["default_timeout_seconds"])
            projection = envelope.jq_path(options["jq"])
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


def _command_fields(entry):
    from .common_params import FIELDS

    if entry.model_name in FIELDS:
        return FIELDS[entry.model_name]
    return _parser_fields(entry.model)


def build_parser(selected=None, *, summaries_only=False):
    """Build the selected command, keeping all choices for group help and unknown commands."""
    parser = Parser(prog="krita-relay", description="Control Krita 5 on macOS and Windows through KritaRelay Bridge.")
    parser.add_argument("--version", "-V", action="store_true", dest="_version", help="Print CLI release")
    _add_global_help(parser, mounted())
    roots = parser.add_subparsers(dest="_root")
    groups = {}
    commands = (selected,) if selected is not None else mounted()
    for entry in commands:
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
        if summaries_only:
            continue
        for flag, kind, help_text in _command_fields(entry):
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


def _has_command_word(tokens: list[str], value_options) -> bool:
    skip_next = False
    for token in tokens:
        if skip_next:
            skip_next = False
            continue
        if token == "--":
            break
        key, equals, _ = token.partition("=")
        if not equals and key in (_GLOBAL_VALUES | value_options):
            skip_next = True
            continue
        if not token.startswith("-") and token in _COMMAND_WORDS:
            return True
    return False


def _extract_globals(raw, value_options=None):
    if value_options is None:
        value_options = _value_taking_options()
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
                bare_status = not args and raw[index + 1] == "status" and not _has_command_word(raw[index + 2:], value_options)
                if not bare_status:
                    index += 1
                    values["doc"] = raw[index]
        else:
            args.append(token)
            if not equals and key in value_options:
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
