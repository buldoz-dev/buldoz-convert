"""``bdz convert`` (tf-convert § CLI).

The engine's CLI finds this command through the ``buldoz.commands`` entry
point group (``convert = buldoz_convert.cli:command``) and imports it only
when ``bdz convert`` runs, so ``bdz --help`` stays within its budget (13).
``command(argv, prog)`` takes the arguments after ``convert`` and returns
the exit status; ``bdz-convert`` is the same command on its own.

Without ``--dry-run`` the program is written (build steps C3 and C6: plain
targets, local modules as components) into ``--out`` (default
``<dir>/buldoz``); ``--dry-run`` runs the same conversion and only prints
the report.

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
                "(one-shot): resources on the native types their provider's Terraform map names, else on their "
                "plain tf<name>: types.")
    p.add_argument("dir", help="the root module (a directory of .tf files)")
    p.add_argument("--lang", choices=("python", "typescript"), default="python")
    p.add_argument("--out", metavar="DIR", help="where the program goes (default <dir>/buldoz)")
    p.add_argument("--dry-run", action="store_true", help="print the report, write nothing")
    p.add_argument("--env", action="append", default=[], metavar="NAME=FILE.tfvars",
                   help="an [env.<name>] overlay from a Terraform var file (repeatable)")
    p.add_argument("--stack", help="the stack name of the program")
    p.add_argument("--project", help="the project name of the program")
    p.add_argument("--registries", action="append", default=[], metavar="NS=PATH",
                   help="a registry bundle: target types and their Terraform map (repeatable); overrides the "
                   "bundle found installed (package buldoz_<ns>, else the registry cache)")
    p.add_argument("--kind", action="append", default=[], metavar="PROVIDER=KEY",
                   help="the [providers] key of a plain provider (default tf<name>; repeatable)")
    p.add_argument("--plain", action="append", default=[], metavar="PROVIDER",
                   help="keep a provider's resources on its plain tf<name> types even where its bundle's Terraform "
                   "map names native ones (hashicorp/aws; repeatable)")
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


def _name(text: str) -> str:
    """A stack or project name from a directory name (01: ``[A-Za-z0-9][A-Za-z0-9_.-]*``)."""
    import re

    name = re.sub(r"[^A-Za-z0-9_.-]", "-", text).lstrip("_.-")[:128]
    return name or "converted"


def _run(args: argparse.Namespace, as_json: bool) -> int:
    import os

    from .config import ConfigError, load, normalize_source
    from .pipeline import convert
    from .registries import ProviderSchema, Registries, RegistryInput
    from .report import render_text, to_json
    from .writer import OutputNotEmpty, write

    if args.lang != "python":
        raise _UsageError("--lang typescript comes with build step C7")
    envs = dict(_pair(e, "--env") for e in args.env)
    kinds = dict(_pair(k, "--kind") for k in args.kind)
    given = [RegistryInput(ns, Path(path)) for ns, path in (_pair(r, "--registries") for r in args.registries)]
    registries = Registries.open(given)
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
    # the bundles not given: found as the engine finds them for `bdz plan` (registries.locate_bundle)
    registries.discover(*_wanted(config, kinds))
    if registries.errors:
        return _error("; ".join(registries.errors), as_json)
    root = Path(args.dir).resolve()
    out = Path(args.out).resolve() if args.out else root / "buldoz"
    native = {ns for ns, _ in registries.tfmaps.values()}
    plain = {ns: found.path.resolve() for ns, found in registries.found.items() if ns not in native}
    conversion = convert(config, registries, schemas, kinds, root_label=args.dir,
                         stack=args.stack or _name(root.name), project=args.project or _name(root.name),
                         map_root=Path(os.path.relpath(root, out)).as_posix(), plain_paths=plain,
                         plain_sources={normalize_source(x) for x in args.plain})
    report, files = conversion.report, conversion.files
    report["program"] = {"out": str(args.out or os.path.join(args.dir, "buldoz")), "written": not args.dry_run,
                         "files": sorted(files)}
    if not args.dry_run:
        try:
            write(out, files)
        except (OutputNotEmpty, OSError) as exc:
            return _error(str(exc), as_json)
    if args.report:
        Path(args.report).write_text(to_json(report))
    code = EXIT_TODO if args.fail_on_todo and report["needs_a_human"] else EXIT_OK
    if as_json:
        print(json.dumps({"event": "convert.report", **report}, ensure_ascii=False, sort_keys=True))
        print(json.dumps({"code": code, "event": "exit"}))
    else:
        sys.stdout.write(render_text(report))
    return code


def _wanted(config: Any, kinds: dict[str, str]) -> tuple[dict[str, str | None], dict[str, str]]:
    """The bundles a configuration needs: its plain kinds (``tf<local name>``
    or ``--kind``) → the provider version its lock file pins, and the native
    candidates (the provider's name: ``aws`` for ``hashicorp/aws``) → the
    provider source."""
    plain: dict[str, str | None] = {}
    native: dict[str, str] = {}
    for m in config.modules():
        locals_ = {r.provider.name if r.provider else r.implied_provider for r in m.resources.values()}
        locals_ |= {p.name for p in m.provider_configs} | set(m.required_providers)
        for local in sorted(locals_ - {"terraform"}):
            source = m.provider_source(local)
            plain.setdefault(kinds.get(local, f"tf{local}"), config.lock_versions.get(source))
            native.setdefault(source.rsplit("/", 1)[-1], source)
    return plain, native


def command(argv: list[str], prog: str = "bdz convert") -> int:
    """The ``buldoz.commands`` entry point: ``bdz convert <argv…>``."""
    return main(list(argv), prog)


def entry() -> None:
    """The ``bdz-convert`` console script."""
    sys.exit(main(sys.argv[1:], "bdz-convert"))
