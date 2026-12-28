"""The configuration model: a root module and the local modules it calls
(tf-convert § Pipeline: load).

It is Terraform's own model (blocks, references, meta-arguments) with the
source range of every node. ``load`` reads every ``*.tf`` of the root
directory (override files merged the way Terraform merges them), follows
``source = "./…"`` and ``"../…"`` module calls (each directory loaded once,
however many calls reach it), and records the other module sources without
fetching them (registry and git modules are build step C8). It also reads
the variable files: ``terraform.tfvars`` and ``*.auto.tfvars`` (lexical
order), the base values, and each ``--env name=file`` overlay.

JSON syntax (``*.tf.json``, ``*.tfvars.json``) is a non-goal: such a file is
skipped with a warning.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .hcl import HclSyntaxError, parse_file
from .hcl import ast as A

__all__ = ["Config", "ConfigError", "Diagnostic", "Module", "ModuleCall", "Resource", "Variable", "load",
           "module_source_kind"]

META_RESOURCE = {"count", "for_each", "provider", "depends_on"}
META_RESOURCE_BLOCKS = {"lifecycle", "provisioner", "connection"}
META_MODULE = {"source", "version", "count", "for_each", "providers", "depends_on"}


@dataclass(frozen=True)
class Diagnostic:
    severity: str  # error | warning
    message: str
    rng: A.Range | None = None

    def text(self) -> str:
        where = f"{self.rng.file}:{self.rng.line}: " if self.rng else ""
        return f"{where}{self.message}"


class ConfigError(Exception):
    """The configuration cannot be loaded (bdz convert exits 1)."""

    def __init__(self, diagnostics: list[Diagnostic]):
        self.diagnostics = diagnostics
        super().__init__("; ".join(d.text() for d in diagnostics))


@dataclass(eq=False)
class Variable:
    name: str
    type: A.Expr | None
    default: A.Expr | None
    sensitive: bool
    nullable: bool
    validations: list[A.Block]
    rng: A.Range


@dataclass(eq=False)
class Local:
    name: str
    expr: A.Expr
    rng: A.Range


@dataclass(eq=False)
class Output:
    name: str
    expr: A.Expr | None
    sensitive: bool
    rng: A.Range


@dataclass(frozen=True)
class ProviderRef:
    name: str
    alias: str | None = None

    def __str__(self) -> str:
        return f"{self.name}.{self.alias}" if self.alias else self.name


@dataclass(eq=False)
class Resource:
    mode: str  # managed | data
    type: str
    name: str
    config: A.Body  # the provider's arguments (meta-arguments taken out)
    count: A.Expr | None
    for_each: A.Expr | None
    provider: ProviderRef | None  # explicit `provider = …`
    depends_on: list[A.Expr]
    lifecycle: A.Block | None
    provisioners: list[A.Block]
    connection: A.Block | None
    rng: A.Range

    @property
    def address(self) -> str:
        return f"{self.type}.{self.name}" if self.mode == "managed" else f"data.{self.type}.{self.name}"

    @property
    def implied_provider(self) -> str:
        """Terraform's implied provider local name: the type's first word."""
        return self.type.split("_", 1)[0]


@dataclass(eq=False)
class ModuleCall:
    name: str
    source: str
    version: str | None
    inputs: dict[str, A.Attribute]
    count: A.Expr | None
    for_each: A.Expr | None
    providers: dict[str, A.Expr]
    depends_on: list[A.Expr]
    rng: A.Range

    @property
    def kind(self) -> str:
        return module_source_kind(self.source)


@dataclass(eq=False)
class ProviderConfig:
    name: str
    alias: str | None
    config: A.Body
    rng: A.Range


@dataclass(frozen=True)
class RequiredProvider:
    name: str
    source: str  # namespace/type, host-independent (hashicorp/aws)
    version: str | None


@dataclass(eq=False)
class Module:
    path: Path
    rel: str  # "." for the root, else the path from the root (modules/x)
    files: dict[str, A.File] = field(default_factory=dict)
    variables: dict[str, Variable] = field(default_factory=dict)
    locals: dict[str, Local] = field(default_factory=dict)
    outputs: dict[str, Output] = field(default_factory=dict)
    resources: dict[str, Resource] = field(default_factory=dict)  # managed and data, by address
    module_calls: dict[str, ModuleCall] = field(default_factory=dict)
    provider_configs: list[ProviderConfig] = field(default_factory=list)
    required_providers: dict[str, RequiredProvider] = field(default_factory=dict)
    required_version: str | None = None
    backend: A.Block | None = None
    moved: list[A.Block] = field(default_factory=list)
    imports: list[A.Block] = field(default_factory=list)
    removed: list[A.Block] = field(default_factory=list)
    checks: list[A.Block] = field(default_factory=list)
    children: dict[str, Module] = field(default_factory=dict)  # local module calls → the loaded module
    parent_sources: dict[str, str] = field(default_factory=dict)  # the calling module's sources (first call)

    def provider_source(self, local_name: str) -> str:
        """The provider a local name stands for: the module's
        ``required_providers``, else its caller's (a module that names no source
        uses the provider passed down to it), else ``hashicorp/<name>``."""
        req = self.required_providers.get(local_name)
        if req:
            return req.source
        return self.parent_sources.get(local_name, f"hashicorp/{local_name}")


@dataclass(eq=False)
class Config:
    root: Module
    tfvars: dict[str, A.Attribute]  # merged base values (terraform.tfvars, *.auto.tfvars)
    tfvars_files: list[str]
    envs: dict[str, dict[str, A.Attribute]]  # --env name=file
    diagnostics: list[Diagnostic]
    sources_hash: str  # every file read, hashed (the address map's source.sources_hash)
    lock_versions: dict[str, str] = field(default_factory=dict)  # provider source → exact version (lock file)

    def modules(self) -> list[Module]:
        """The root, then each local module once, in call order."""
        seen: list[Module] = []

        def walk(m: Module) -> None:
            if any(s is m for s in seen):
                return
            seen.append(m)
            for child in m.children.values():
                walk(child)

        walk(self.root)
        return seen


_REGISTRY = re.compile(r"^(?:[a-z0-9.-]+/)?[A-Za-z0-9_-]+/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+(?://.*)?$")


def module_source_kind(source: str) -> str:
    """local | registry | git | other (http, s3, gcs, hg…)."""
    if source.startswith(("./", "../")):
        return "local"
    if source.startswith(("git::", "github.com/", "bitbucket.org/", "git@")) or ".git" in source.split("?")[0]:
        return "git"
    if _REGISTRY.match(source):
        return "registry"
    return "other"


def normalize_source(source: str) -> str:
    """``registry.terraform.io/hashicorp/aws`` → ``hashicorp/aws`` (host-independent, lower case)."""
    parts = source.strip().lower().split("/")
    return "/".join(parts[-2:]) if len(parts) >= 2 else f"hashicorp/{parts[0]}"


# ---------------------------------------------------------------- loading


def _is_override(name: str) -> bool:
    stem = name[: -len(".tf")]
    return stem == "override" or stem.endswith("_override")


class _Loader:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.diagnostics: list[Diagnostic] = []
        self.errors: list[Diagnostic] = []
        self.loaded: dict[Path, Module] = {}
        self.loading: list[Path] = []
        self.digests: dict[str, str] = {}  # path relative to the root → sha256 of its bytes

    def rel(self, path: Path) -> str:
        """A path relative to the root module (``../modules/x`` for a module
        outside it: never an absolute path, which would leak into the output)."""
        r = Path(os.path.relpath(os.path.abspath(path), self.root)).as_posix()  # a symlinked file keeps its name
        return r or "."

    def sources_hash(self) -> str:
        """tf-address-map.schema.json: sha256 of the JCS of {path: sha256 of the
        file's bytes} for every file read."""
        from buldoz_core.jcs import canonicalize

        return "sha256:" + hashlib.sha256(canonicalize(dict(sorted(self.digests.items())))).hexdigest()

    def parse(self, path: Path) -> A.File | None:
        name = self.rel(path)
        data = path.read_bytes()
        self.digests[name] = hashlib.sha256(data).hexdigest()
        try:
            return parse_file(path, name)
        except HclSyntaxError as exc:
            self.errors.extend(Diagnostic("error", msg, rng) for rng, msg in exc.errors)
            return None

    def module(self, path: Path) -> Module:
        path = path.resolve()
        if path in self.loading:
            cycle = " → ".join(self.rel(p) for p in [*self.loading, path])
            raise ConfigError([Diagnostic("error", f"module cycle: {cycle}")])
        if path in self.loaded:
            return self.loaded[path]
        if not path.is_dir():
            raise ConfigError([Diagnostic("error", f"module directory {self.rel(path)} does not exist")])
        self.loading.append(path)
        module = Module(path, self.rel(path))
        primary: list[A.File] = []
        overrides: list[A.File] = []
        for f in sorted(path.iterdir()):
            if f.name.endswith(".tf.json"):
                self.diagnostics.append(Diagnostic("warning", f"{self.rel(f)}: JSON syntax is not converted; "
                                                   "file skipped"))
            if not f.is_file() or not f.name.endswith(".tf"):
                continue
            parsed = self.parse(f)
            if parsed is None:
                continue
            module.files[parsed.name] = parsed
            (overrides if _is_override(f.name) else primary).append(parsed)
        blocks = [b for f in primary for b in f.body.blocks]
        for f in primary:
            for name, attr in f.body.attributes.items():
                self.errors.append(Diagnostic("error", f"unexpected top-level argument {name!r}", attr.rng))
        for f in overrides:
            blocks = _apply_override(blocks, f.body.blocks, self.diagnostics)
        if not self.errors:
            self.build(module, blocks)
        self.loaded[path] = module
        for call in module.module_calls.values():
            if call.kind == "local" and not self.errors:
                child = self.module(path / call.source)
                module.children[call.name] = child
                sources = {**module.parent_sources, **{k: r.source for k, r in module.required_providers.items()}}
                for local, source in sources.items():
                    child.parent_sources.setdefault(local, source)
                    for grandchild in child.children.values():  # already loaded through another call
                        grandchild.parent_sources.setdefault(local, source)
        self.loading.pop()
        return module

    def build(self, m: Module, blocks: list[A.Block]) -> None:
        for b in blocks:
            handler = getattr(self, f"_b_{b.type}", None)
            if handler is None:
                self.diagnostics.append(Diagnostic("warning", f"unknown top-level block {b.type!r} ignored", b.rng))
                continue
            handler(m, b)

    def _labels(self, b: A.Block, n: int) -> bool:
        if len(b.labels) != n:
            self.errors.append(Diagnostic("error", f"block {b.type!r} needs {n} label(s), got {len(b.labels)}",
                                          b.rng))
            return False
        return True

    def _dup(self, kind: str, name: str, first: A.Range, b: A.Block) -> None:
        self.errors.append(Diagnostic("error", f"duplicate {kind} {name!r} (first at {first})", b.rng))

    def _b_variable(self, m: Module, b: A.Block) -> None:
        if not self._labels(b, 1):
            return
        name = b.labels[0]
        if name in m.variables:
            return self._dup("variable", name, m.variables[name].rng, b)
        a = b.body.attributes
        m.variables[name] = Variable(
            name, a["type"].expr if "type" in a else None, a["default"].expr if "default" in a else None,
            _static_bool(a.get("sensitive")), _static_bool(a.get("nullable"), True),
            b.body.blocks_of("validation"), b.rng)

    def _b_locals(self, m: Module, b: A.Block) -> None:
        for name, attr in b.body.attributes.items():
            if name in m.locals:
                self.errors.append(Diagnostic("error", f"duplicate local {name!r} (first at {m.locals[name].rng})",
                                              attr.rng))
                continue
            m.locals[name] = Local(name, attr.expr, attr.rng)

    def _b_output(self, m: Module, b: A.Block) -> None:
        if not self._labels(b, 1):
            return
        name = b.labels[0]
        if name in m.outputs:
            return self._dup("output", name, m.outputs[name].rng, b)
        a = b.body.attributes
        m.outputs[name] = Output(name, a["value"].expr if "value" in a else None,
                                 _static_bool(a.get("sensitive")), b.rng)

    def _resource(self, m: Module, b: A.Block, mode: str) -> None:
        if not self._labels(b, 2):
            return
        type_, name = b.labels
        a = b.body.attributes
        provider = _provider_ref(a["provider"].expr) if "provider" in a else None
        if "provider" in a and provider is None:
            self.errors.append(Diagnostic("error", "provider must be a reference like aws.alias", a["provider"].rng))
        if "count" in a and "for_each" in a:
            self.errors.append(Diagnostic("error", "count and for_each cannot both be set", b.rng))
        lifecycle = b.body.blocks_of("lifecycle")
        connection = b.body.blocks_of("connection")
        config = A.Body({k: v for k, v in a.items() if k not in META_RESOURCE},
                        [x for x in b.body.blocks if x.type not in META_RESOURCE_BLOCKS], b.body.rng)
        r = Resource(mode, type_, name, config, a["count"].expr if "count" in a else None,
                     a["for_each"].expr if "for_each" in a else None, provider,
                     _tuple_items(a["depends_on"].expr) if "depends_on" in a else [],
                     lifecycle[0] if lifecycle else None, b.body.blocks_of("provisioner"),
                     connection[0] if connection else None, b.rng)
        if r.address in m.resources:
            return self._dup("resource" if mode == "managed" else "data source", r.address,
                             m.resources[r.address].rng, b)
        m.resources[r.address] = r

    def _b_resource(self, m: Module, b: A.Block) -> None:
        self._resource(m, b, "managed")

    def _b_data(self, m: Module, b: A.Block) -> None:
        self._resource(m, b, "data")

    def _b_ephemeral(self, m: Module, b: A.Block) -> None:
        self.diagnostics.append(Diagnostic("warning", "ephemeral resources are not converted", b.rng))

    def _b_module(self, m: Module, b: A.Block) -> None:
        if not self._labels(b, 1):
            return
        name = b.labels[0]
        a = b.body.attributes
        source = _static_string(a.get("source"))
        if source is None:
            self.errors.append(Diagnostic("error", f"module {name!r}: source must be a literal string", b.rng))
            return
        if name in m.module_calls:
            return self._dup("module", name, m.module_calls[name].rng, b)
        providers: dict[str, A.Expr] = {}
        if "providers" in a:
            expr = a["providers"].expr
            if isinstance(expr, A.ObjectCons):
                for key, value in expr.items:
                    providers[key.literal_name() or _traversal_text(key.wrapped) or "?"] = value
        m.module_calls[name] = ModuleCall(
            name, source, _static_string(a.get("version")),
            {k: v for k, v in a.items() if k not in META_MODULE},
            a["count"].expr if "count" in a else None, a["for_each"].expr if "for_each" in a else None,
            providers, _tuple_items(a["depends_on"].expr) if "depends_on" in a else [], b.rng)

    def _b_provider(self, m: Module, b: A.Block) -> None:
        if not self._labels(b, 1):
            return
        alias = _static_string(b.body.attributes.get("alias"))
        m.provider_configs.append(ProviderConfig(b.labels[0], alias, b.body, b.rng))

    def _b_terraform(self, m: Module, b: A.Block) -> None:
        a = b.body.attributes
        if "required_version" in a:
            m.required_version = _static_string(a["required_version"])
        for rp in b.body.blocks_of("required_providers"):
            for name, attr in rp.body.attributes.items():
                source, version = None, None
                if isinstance(attr.expr, A.ObjectCons):
                    for key, value in attr.expr.items:
                        k = key.literal_name() or _static_string_expr(key.wrapped)
                        if k == "source":
                            source = _static_string_expr(value)
                        elif k == "version":
                            version = _static_string_expr(value)
                else:  # legacy: aws = "~> 5.0"
                    version = _static_string_expr(attr.expr)
                m.required_providers[name] = RequiredProvider(name, normalize_source(source or name), version)
        for backend in b.body.blocks_of("backend") + b.body.blocks_of("cloud"):
            m.backend = backend

    def _b_moved(self, m: Module, b: A.Block) -> None:
        m.moved.append(b)

    def _b_import(self, m: Module, b: A.Block) -> None:
        m.imports.append(b)

    def _b_removed(self, m: Module, b: A.Block) -> None:
        m.removed.append(b)

    def _b_check(self, m: Module, b: A.Block) -> None:
        m.checks.append(b)


def _apply_override(blocks: list[A.Block], overrides: list[A.Block], diags: list[Diagnostic]) -> list[A.Block]:
    """Terraform's override files: a block overrides the primary block with the
    same type and labels attribute by attribute; a nested block type it holds
    replaces that type's blocks; ``locals`` override per name;
    ``terraform`` merges ``required_providers`` per provider."""
    out = list(blocks)

    def key(b: A.Block) -> tuple:
        if b.type == "provider":
            return (b.type, *b.labels, _static_string(b.body.attributes.get("alias")))
        return (b.type, *b.labels)

    for ob in overrides:
        if ob.type == "locals":
            for name, attr in ob.body.attributes.items():
                for i, b in enumerate(out):
                    if b.type == "locals" and name in b.body.attributes:
                        out[i] = A.Block(b.type, b.labels, A.Body({**b.body.attributes, name: attr}, b.body.blocks,
                                                                  b.body.rng), b.rng)
                        break
                else:
                    diags.append(Diagnostic("warning", f"override of local {name!r}: no such local", attr.rng))
            continue
        if ob.type == "terraform":
            out.append(ob)  # required_providers entries are keyed: the later one wins
            continue
        target = next((i for i, b in enumerate(out) if key(b) == key(ob)), None)
        if target is None:
            diags.append(Diagnostic("warning", f"override block {' '.join([ob.type, *ob.labels])} has no "
                                    "primary block", ob.rng))
            continue
        b = out[target]
        types = {x.type for x in ob.body.blocks}
        body = A.Body({**b.body.attributes, **ob.body.attributes},
                      [x for x in b.body.blocks if x.type not in types] + ob.body.blocks, b.body.rng)
        out[target] = A.Block(b.type, b.labels, body, b.rng)
    return out


def _static_string_expr(e: A.Expr | None) -> str | None:
    if isinstance(e, A.TemplateExpr) and e.is_string_literal():
        return e.parts[0].value  # type: ignore[return-value]
    if isinstance(e, A.TemplateExpr) and not e.parts:
        return ""
    if isinstance(e, A.Literal) and isinstance(e.value, str):
        return e.value
    return None


def _static_string(attr: A.Attribute | None) -> str | None:
    return _static_string_expr(attr.expr) if attr else None


def _static_bool(attr: A.Attribute | None, default: bool = False) -> bool:
    if attr and isinstance(attr.expr, A.Literal) and isinstance(attr.expr.value, bool):
        return attr.expr.value
    return default


def _traversal_text(e: A.Expr) -> str | None:
    return e.text() if isinstance(e, A.ScopeTraversal) else None


def _provider_ref(e: A.Expr) -> ProviderRef | None:
    if isinstance(e, A.ScopeTraversal) and all(isinstance(s, A.Attr) for s in e.steps) and len(e.steps) <= 1:
        return ProviderRef(e.root, e.steps[0].name if e.steps else None)  # type: ignore[union-attr]
    return None


def _tuple_items(e: A.Expr) -> list[A.Expr]:
    return list(e.items) if isinstance(e, A.TupleCons) else [e]


def _read_tfvars(loader: _Loader, path: Path) -> dict[str, A.Attribute]:
    parsed = loader.parse(path)
    if parsed is None:
        return {}
    for b in parsed.body.blocks:
        loader.errors.append(Diagnostic("error", f"unexpected block {b.type!r} in a variable file", b.rng))
    return dict(parsed.body.attributes)


def load(root: str | Path, envs: dict[str, str | Path] | None = None) -> Config:
    """Load the configuration rooted at ``root``. Raises ``ConfigError`` when
    a file does not parse or the configuration cannot be loaded."""
    root = Path(root)
    if not root.is_dir():
        raise ConfigError([Diagnostic("error", f"{root} is not a directory")])
    loader = _Loader(root)
    module = loader.module(root)
    tfvars: dict[str, A.Attribute] = {}
    files: list[str] = []
    candidates = [root / "terraform.tfvars"] + sorted(root.glob("*.auto.tfvars"))
    for f in candidates:
        if f.is_file():
            files.append(loader.rel(f))
            tfvars.update(_read_tfvars(loader, f))
    for f in [root / "terraform.tfvars.json", *sorted(root.glob("*.auto.tfvars.json"))]:
        if f.is_file():
            loader.diagnostics.append(Diagnostic("warning", f"{loader.rel(f)}: JSON syntax is not read; file "
                                                 "skipped"))
    env_values: dict[str, dict[str, A.Attribute]] = {}
    for name, file in (envs or {}).items():
        path = Path(file)
        if not path.is_file():
            loader.errors.append(Diagnostic("error", f"--env {name}={file}: no such file"))
            continue
        env_values[name] = _read_tfvars(loader, path)
    lock_versions = _read_lock(loader, root / ".terraform.lock.hcl")
    if loader.errors:
        raise ConfigError(loader.errors)
    for name, attr in tfvars.items():
        if name not in module.variables:
            loader.diagnostics.append(Diagnostic("warning", f"value for undeclared variable {name!r}", attr.rng))
    return Config(module, tfvars, files, env_values, loader.diagnostics, loader.sources_hash(), lock_versions)


def _read_lock(loader: _Loader, path: Path) -> dict[str, str]:
    """``.terraform.lock.hcl``: each provider's exact version, by source
    (``hashicorp/aws``)."""
    if not path.is_file():
        return {}
    parsed = loader.parse(path)
    if parsed is None:
        return {}
    out: dict[str, str] = {}
    for b in parsed.body.blocks_of("provider"):
        version = _static_string(b.body.attributes.get("version"))
        if b.labels and version:
            out[normalize_source(b.labels[0])] = version
    return out
