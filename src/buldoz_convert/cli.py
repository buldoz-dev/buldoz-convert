"""``bdz convert`` (tf-convert § CLI).

The engine's CLI finds this command through the ``buldoz.commands`` entry
point group (``convert = buldoz_convert.cli:command``) and imports it only
when ``bdz convert`` runs, so ``bdz --help`` stays within its budget (13).
``command(argv, prog)`` takes the arguments after ``convert`` and returns
the exit status; ``bdz-convert`` is the same command on its own.

Build step C2 serves ``--dry-run`` (the report, nothing written); writing a
program is C3.

Exit status: 0 when the program could be written (even with TODOs), 1 on an
error (an unparsable file, a module that cannot load, a bad option), 3 with
``--fail-on-todo`` when anything needs a human.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

__all__ = ["command", "entry", "main"]

EXIT_OK, EXIT_ERROR, EXIT_TODO = 0, 1, 3


class _UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:  # type: ignore[override]
        raise _UsageError(f"{self.prog}: {message}")


def _pair(text: str, option: str) -> tuple[str, str]:
    key, sep, value = text.partition("=")
    if not sep or not key or not value:
        raise _UsageError(f"{option} {text}: expected <name>=<value>")
    return key, value


def build_parser(prog: str) -> argparse.ArgumentParser:
    p = _Parser(prog=prog, description="Convert a Terraform configuration into a Buldoz program you own "
                "(one-shot). Build step C2: --dry-run only (the report).")
    p.add_argument("dir", help="the root module (a directory of .tf files)")
    p.add_argument("--lang", choices=("python", "typescript"), default="python")
    p.add_argument("--out", metavar="DIR", help="where the program goes (default <dir>/buldoz)")
    p.add_argument("--dry-run", action="store_true", help="print the report, write nothing")
    p.add_argument("--env", action="append", default=[], metavar="NAME=FILE.tfvars",
                   help="an [env.<name>] overlay from a Terraform var file (repeatable)")
    p.add_argument("--stack", help="the stack name of the program")
    p.add_argument("--project", help="the project name of the program")
    p.add_argument("--registries", action="append", default=[], metavar="NS=PATH",
                   help="a registry bundle: target types and their Terraform map (repeatable)")
    p.add_argument("--kind", action="append", default=[], metavar="PROVIDER=KEY",
                   help="the [providers] key of a plain provider (default tf<name>; repeatable)")
    p.add_argument("--schema", action="append", default=[], metavar="PROVIDER=RECORDING",
                   help="a provider's recorded schema (bdz-registry record) to check names against (repeatable)")
    p.add_argument("--offline", action="store_true", help="use cached schemas and modules only")
    p.add_argument("--fail-on-todo", action="store_true", help="exit 3 when anything needs a human")
    p.add_argument("--report", metavar="FILE", help="also write the JSON report to FILE")
    p.add_argument("--json", action="store_true", help="one convert.report event (JSON lines) on stdout")
    return p


def main(argv: list[str], prog: str = "bdz convert") -> int:
    as_json = "--json" in argv
    try:
        return _run(build_parser(prog).parse_args(argv), as_json)
    except _UsageError as exc:
        return _error(str(exc), as_json)


def _error(message: str, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"event": "error", "message": message}, ensure_ascii=False, sort_keys=True))
        print(json.dumps({"code": EXIT_ERROR, "event": "exit"}))
    else:
        print(f"error: {message}", file=sys.stderr)
    return EXIT_ERROR


def _run(args: argparse.Namespace, as_json: bool) -> int:
    from .classify import Classifier
    from .config import ConfigError, load, normalize_source
    from .registries import ProviderSchema, Registries, RegistryInput
    from .report import build_report, render_text, to_json

    if not args.dry_run:
        raise _UsageError("writing a program comes with build step C3; use --dry-run for the report")
    envs = dict(_pair(e, "--env") for e in args.env)
    kinds = dict(_pair(k, "--kind") for k in args.kind)
    registries = Registries.open([RegistryInput(ns, Path(path)) for ns, path in
                                  (_pair(r, "--registries") for r in args.registries)])
    if registries.errors:
        return _error("; ".join(registries.errors), as_json)
    schemas: dict[str, ProviderSchema] = {}
    for item in args.schema:
        provider, path = _pair(item, "--schema")
        try:
            schemas[normalize_source(provider)] = ProviderSchema.from_recording(path)
        except (OSError, ValueError) as exc:
            return _error(f"--schema {item}: {exc}", as_json)
    try:
        config = load(args.dir, envs)
    except ConfigError as exc:
        return _error("the configuration cannot be loaded:\n  " + "\n  ".join(d.text() for d in exc.diagnostics),
                      as_json)
    classifier = Classifier(config, registries, schemas, kinds)
    classifier.run()
    report = build_report(classifier, args.dir)
    if args.report:
        Path(args.report).write_text(to_json(report))
    code = EXIT_TODO if args.fail_on_todo and report["needs_a_human"] else EXIT_OK
    if as_json:
        print(json.dumps({"event": "convert.report", **report}, ensure_ascii=False, sort_keys=True))
        print(json.dumps({"code": code, "event": "exit"}))
    else:
        sys.stdout.write(render_text(report))
    return code


def command(argv: list[str], prog: str = "bdz convert") -> int:
    """The ``buldoz.commands`` entry point: ``bdz convert <argv…>``."""
    return main(list(argv), prog)


def entry() -> None:
    """The ``bdz-convert`` console script."""
    sys.exit(main(sys.argv[1:], "bdz-convert"))
