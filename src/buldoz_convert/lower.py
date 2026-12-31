"""Lowering (tf-convert § Pipeline: lower): the configuration model → the
program model, the address map and the program's ``buldoz.toml`` content.

Each managed resource goes where ``targets`` decided (build step C4): a
node of the native type the provider's tfmap names, its attributes renamed
and transformed by the entry (``json_string``, ``number_string``,
``value``, ``unit``, map-form tags, ``name_prefix``, ``drop``,
``state_only``), references read through the entry's ``refs``; an item of
its parent's property (``folded``: a constructor argument when the parent
is in the same module and both are known at synth, else an
``add_<item>``/``set_<prop>`` call, 12 § A9); or its plain ``tf<name>:``
type, the identity mapping (Terraform's type and attribute names). A
provider whose resources need both a native and a plain type is declared
once per kind. C6 turns local modules into components. What cannot be
written yet is a ``TODO`` in the code and an item of the report's "needs a
human" list: ``split``/``extra`` structure, data sources other than backend
facts and policy documents (C9: lookups, ``terraform_remote_state``,
``Type.get``), registry and git modules (C8).

Layout of the program (tf-convert § Output layout):

- ``main.py``: the root module, declarations in dependency order (source
  order otherwise), each preceded by its origin comment;
- ``modules/<name>.py``: one per local module, converted once however many
  calls reach it: a ``ComponentResource`` class (variables → keyword
  parameters, outputs → attributes, resources → children), or, for a module
  that declares no resource, a function returning a dataclass (no address
  segment);
- ``_tf.py``: the helpers the code calls (owned by the user).
"""

from __future__ import annotations

import heapq
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from buldoz_core.naming import binding, property_name

from . import model as M
from .classify import Classifier, _Human, _is_toggle, dynamic_iterator
from .config import Config, Module, ModuleCall, ProviderConfig, Resource, _static_string, _static_string_expr
from .evaluate import ERROR, KNOWN, UNKNOWN, Scope, _Trace, for_each_items
from .exprs import (
    COMPONENT,
    FACTS,
    POLICY,
    RESOURCE,
    TODO,
    Ctx,
    IterRef,
    Sym,
    Translator,
    _Todo,
    value_to_model,
)
from .hcl import ast as A
from .naming import Scope as Names
from .naming import address_name, camel, export_name, identifier, key_valid, slug_keys
from .policy import NotConverted, PolicyWriter, legacy_sid
from .shapes import Shapes, TypeShape
from .targets import Local, Out, Target, Var, _unwrap, plain_kind
from .values import EvalError, TfSet, Unknown, find_unknown

__all__ = ["Lowered", "lower"]

CREDENTIAL_ATTRS = frozenset({"access_key", "secret_key", "token", "profile", "shared_credentials_files",
                              "shared_config_files", "shared_credentials_file"})
CREDENTIAL_BLOCKS = frozenset({"assume_role", "assume_role_with_web_identity"})
RESOURCE_PARAMS = frozenset({"args", "opts", "key", "sinks", "resource_name"})
TODO_TAG = "TODO(bdz convert)"
_ARN_ACCOUNT = re.compile(r"^arn:[^:]+:iam::(\d{12}):")


@dataclass
class ProviderInfo:
    """A root provider configuration as a backend."""

    local: str  # aws
    alias: str | None
    kind: str  # tfaws
    backend: str  # tfaws.default
    var: str | None  # the Python variable holding the Provider, None for config keys
    account: M.Expr | None = None
    region: M.Expr | None = None
    config_keys: bool = False

    @property
    def ref(self) -> str:
        return f"{self.local}.{self.alias}" if self.alias else self.local


@dataclass
class ModuleInfo:
    """How a local module is written."""

    module: Module
    file: str  # modules/queue_alarms.py
    import_path: str  # modules.queue_alarms
    name: str  # QueueAlarms, or naming (a function)
    conventions: bool  # no resource: a function returning a dataclass
    result: str = ""  # the dataclass of a conventions module
    params: dict[str, str] = field(default_factory=dict)  # variable → parameter
    aliases: dict[str, str] = field(default_factory=dict)  # configuration alias (aws.east) → parameter
    outputs: dict[str, str] = field(default_factory=dict)  # output → attribute
    keyed: bool = False  # some call has count or for_each
    unknown_vars: set[str] = field(default_factory=set)  # variables some call gives a value known only at apply
    alias_params: dict[tuple[str, str | None], str] = field(default_factory=dict)  # (alias, kind) → parameter
    parent_params: dict[str, str] = field(default_factory=dict)  # variable → parameter holding a fold's parent
    res_attrs: dict[str, str] = field(default_factory=dict)  # resource address → component attribute
    call_attrs: dict[str, str] = field(default_factory=dict)  # module call → component attribute


@dataclass
class Lowered:
    program: M.Program
    address_map: dict[str, Any]
    toml: dict[str, Any]  # project, config, providers, registries, credentials, store, envs, comments
    local_modules: set[str]


@dataclass
class _Node:
    """A declaration to order: its key, source position, dependencies."""

    key: str
    pos: tuple[str, int]
    deps: set[str]
    payload: Any


class _Lowering:
    def __init__(self, config: Config, classifier: Classifier, shapes: Shapes, kinds: dict[str, str],
                 stack: str, project: str, root_label: str, plain_bundles: dict[str, Path]):
        self.config = config
        self.c = classifier
        self.t = classifier.targets
        self.native_kinds: set[str] = {ns for ns, _ in classifier.registries.tfmaps.values()}
        self.by_kind: dict[tuple[str, str], ProviderInfo] = {}  # (root provider ref, kind) → info
        self._ref_kinds_memo: dict[int, dict[str, list[str]]] = {}
        self._ctor: dict[tuple[int, str], bool] = {}  # folded resource → written as its parent's argument
        self._inline: dict[tuple[int, str], tuple[Translator, Ctx]] = {}  # fold parents whose inputs are inlined
        self.ev = classifier.ev
        self.shapes = shapes
        self.kinds = kinds
        self.stack = stack
        self.project = project
        self.root_label = root_label
        self.plain_bundles = plain_bundles
        self.modules: dict[int, ModuleInfo] = {}
        self.providers: dict[str, ProviderInfo] = {}  # root provider ref (aws, aws.root) → info
        self.kinds_used: dict[str, str] = {}  # kind → provider source
        self.toml: dict[str, Any] = {"config": {}, "config_comments": {}, "credentials": {}, "comments": []}
        self.entries: list[dict[str, Any]] = []
        # the address map's accounts: backend → the config key left empty for bdz import terraform
        self.map_accounts: dict[str, str] = {}
        self._deferred_providers: list[tuple[ProviderConfig, list[M.Stmt], set[str]]] = []  # placed by dependencies
        self.map_root = "."

    # ---------------------------------------------------------------- report

    def human(self, kind: str, message: str, rng: A.Range | None = None, address: str | None = None) -> None:
        origin = f"{rng.file}:{rng.line}" if rng else None
        for h in self.c.human:
            if h.kind == kind and h.message == message and h.origin == origin:
                return
        self.c.human.append(_Human(kind, message, origin, address))

    def difference(self, kind: str, message: str, address: str) -> None:
        self.c.differences.setdefault((kind, message), []).append(address)

    def kind_of(self, local: str, m: Module) -> str:
        kind = self.kinds.get(local, f"tf{local}")
        self.kinds_used.setdefault(kind, m.provider_source(local))
        return kind

    def _namespaces(self) -> set[str]:
        """The provider modules the program imports (``aws``, ``tfaws``)."""
        return set(self.kinds_used)

    def _collide_names(self, m: Module) -> set[str]:
        """Names several node-making resources of a module share (a folded
        resource makes no node)."""
        return _name_collisions(m, {a for a, r in m.resources.items()
                                    if r.mode == "managed" and self.t.of(m, r).rung == "folded"})

    def _collisions(self, m: Module) -> set[str]:
        names = self._collide_names(m)
        return {r.address for r in m.resources.values() if r.mode == "managed" and r.name in names}

    def res_kind(self, m: Module, r: Resource) -> str:
        """The backend kind of a resource's node (a folded resource: its parent's)."""
        t = self.t.of(m, r)
        local = r.provider.name if r.provider else r.implied_provider
        if t.rung in ("native", "folded"):
            self.kinds_used.setdefault(t.kind, f"buldoz/{t.kind}")
            return t.kind
        return self.kind_of(local, m)

    def _ref_kinds(self, m: Module) -> dict[str, list[str]]:
        """Provider reference in ``m`` (``aws``, ``aws.east``) → the backend
        kinds its resources and the modules it calls need from it, native
        first."""
        if id(m) in self._ref_kinds_memo:
            return self._ref_kinds_memo[id(m)]
        out: dict[str, list[str]] = {}

        def add(ref: str, kind: str) -> None:
            kinds = out.setdefault(ref, [])
            if kind not in kinds:
                kinds.append(kind)

        for r in m.resources.values():
            local = r.provider.name if r.provider else r.implied_provider
            if r.mode != "managed" or local == "terraform" or self.t.of(m, r).rung == "folded":
                continue
            add(str(r.provider) if r.provider else local, self.res_kind(m, r))
        for call in m.module_calls.values():
            child = m.children.get(call.name)
            if child is None:
                continue
            for ref, kinds in self._ref_kinds(child).items():
                if ref in call.providers:
                    target = _traversal_text(call.providers[ref])
                elif "." not in ref:
                    target = ref
                else:
                    continue
                for kind in kinds:
                    if target:
                        add(target, kind)
        for kinds in out.values():
            kinds.sort(key=lambda k: k not in self.native_kinds)
        self._ref_kinds_memo[id(m)] = out
        return out

    def _kind_for(self, m: Module, ref: str) -> str:
        """The kind a module's backend facts read for provider ``ref``."""
        kinds = self._ref_kinds(m).get(ref)
        if kinds:
            return kinds[0]
        info = self.providers.get(ref)
        local = ref.split(".")[0]
        return info.kind if info is not None else plain_kind(self.kinds, local)

    def source_text(self, m: Module, rng: A.Range) -> str:
        f = m.files.get(rng.file)
        return f.text(rng) if f is not None else ""

    # ---------------------------------------------------------------- entry

    def run(self) -> Lowered:
        self._plan_modules()
        files: list[M.SourceFile] = [self._root()]
        for info in sorted(self.modules.values(), key=lambda i: i.file):
            files.append(self._module_file(info))
        self._address_map()
        self._toml_rest()
        return Lowered(M.Program(files), self._map_doc(), self.toml,
                       {"_tf", "modules"})

    # ---------------------------------------------------------------- modules: names and analysis

    def _plan_modules(self) -> None:
        taken_files: set[str] = set()
        for m in self.config.modules()[1:]:
            base = identifier(Path(m.rel).name) or "module"
            stem = base
            n = 2
            while f"modules/{stem}.py" in taken_files:
                stem = f"{identifier(Path(m.rel).parent.name) or 'm'}_{base}" if n == 2 else f"{base}_{n}"
                n += 1
            taken_files.add(f"modules/{stem}.py")
            conventions = not _declares_resources(m)
            info = ModuleInfo(m, f"modules/{stem}.py", f"modules.{stem}",
                              stem if conventions else camel(stem), conventions)
            info.result = camel(stem)
            names = Names({"resource_name", "opts", "key", "self", "super"})
            for vname in m.variables:
                info.params[vname] = names.add(vname, "param")
            aliases = _configuration_aliases(m)
            ref_kinds = self._ref_kinds(m)
            for alias in aliases:  # one parameter per backend kind the module needs from it
                for i, kind in enumerate(ref_kinds.get(alias) or [None]):
                    param = names.add(alias.replace(".", "_") + ("_plain" if i else ""), "provider")
                    info.alias_params[(alias, kind)] = param
                    info.aliases.setdefault(alias, param)
            for vname in self.t.parent_params(m):
                info.parent_params[vname] = names.add(f"{vname}_parent", "param")
            taken: set[str] = set()
            for oname in m.outputs:
                info.outputs[oname] = _attribute(oname, taken)
            # a component's resources and module calls are attributes (self.x): their own namespace, after the
            # outputs; known before the files are written (a fold reaches a resource through a module's output)
            attrs = Names(set(info.outputs.values()) | _COMPONENT_ATTRS)
            collide = self._collide_names(m)
            for r in m.resources.values():
                if r.mode == "managed":
                    info.res_attrs[r.address] = attrs.add(r.name if r.name not in collide
                                                          else f"{r.name}_{_stem(r.type)}", "resource")
            for call in m.module_calls.values():
                info.call_attrs[call.name] = attrs.add(call.name, Path(call.source).name or "module")
            self.modules[id(m)] = info
        for m in self.config.modules():
            for call in m.module_calls.values():
                child = m.children.get(call.name)
                if child is not None and (call.count is not None or call.for_each is not None) \
                        and not _toggle_or_one(call.count):
                    self.modules[id(child)].keyed = True
        # variables some call gives a value known only at apply (fixpoint over the module graph)
        for _ in range(len(self.modules) + 1):
            changed = False
            for m in self.config.modules():
                scope = self._generic_scope(m)
                for call in m.module_calls.values():
                    child = m.children.get(call.name)
                    if child is None:
                        continue
                    info = self.modules[id(child)]
                    inst = self._call_scope(scope, call)
                    for vname, attr in call.inputs.items():
                        if vname in info.unknown_vars or vname not in child.variables:
                            continue
                        if self.ev.evaluate(attr.expr, inst).status == UNKNOWN:
                            info.unknown_vars.add(vname)
                            changed = True
            if not changed:
                break

    def _generic_scope(self, m: Module) -> Scope:
        """The scope a module's code is written in: the root's own; a local
        module's variables stand for any call's values (known at synth, or
        only at apply when some call passes such a value)."""
        if m is self.config.root:
            if not hasattr(self, "_root_scope"):
                self._root_scope = self.ev.root_scope()
            return self._root_scope
        info = self.modules[id(m)]
        variables = {name: (Unknown({f"var.{name}"}, config=name not in info.unknown_vars),
                            frozenset({f"var.{name}"})) for name in m.variables}
        return Scope(m, variables, m.rel)

    def _call_scope(self, scope: Scope, block: Resource | ModuleCall) -> Scope:
        count_index: Any = Unknown({"count.index"}, config=True) if block.count is not None else _missing()
        each = None
        if block.for_each is not None:
            each_value: Any = Unknown({"each.value"}, config=True)
            try:
                coll = self.ev.eval(block.for_each, scope.with_instance(), {}, _Trace())
                if isinstance(coll, dict) and find_unknown(list(coll.values())):
                    each_value = Unknown({"each.value"})
            except EvalError:
                pass
            each = (Unknown({"each.key"}, config=True), each_value)
        self_value = Unknown({"self"}) if isinstance(block, Resource) else _missing()
        return scope.with_instance(count_index, each, self_value)

    # ---------------------------------------------------------------- the root module

    def _root(self) -> M.SourceFile:
        m = self.config.root
        scope = self._generic_scope(m)
        self._ref_kinds(m)  # every kind the program uses is known: their modules' names are taken
        names = Names(_reserved_root(self.modules.values()) | self._namespaces())
        syms: dict[str, Sym] = {}
        f = M.SourceFile("main.py", f"Converted from Terraform by bdz convert (source: {self.root_label}; "
                         "see tf-address-map.json).", [])
        f.imports.add(("buldoz", "Config"))
        body: list[M.Stmt] = [M.Assign(M.Name("config"), M.Call(M.Name("Config")))]
        # variables first: configuration reads, in source order
        for var in _by_pos(m.variables.values()):
            ident = names.add(var.name, "var")
            syms[f"var.{var.name}"] = Sym(M.Name(ident))
        tr = self._translator(m, syms, f, root=True)
        for var in _by_pos(m.variables.values()):
            body.append(M.Blank())
            body.extend(self._root_variable(var, syms[f"var.{var.name}"].expr, tr, scope))
        self._symbols(m, scope, names, syms, component=False)
        self._providers(m, scope, names, syms, tr, body, f)
        for r in m.resources.values():  # backend facts read the providers
            if r.mode == "data":
                syms[r.address] = self._data_sym(r, m, scope, names, prev=syms.get(r.address))
        decls = self._declarations(m, scope, names, syms, tr, f, component=False, root=True)
        body.extend(decls)
        exports: list[M.Stmt] = []
        for out in _by_pos(m.outputs.values()):
            exports.extend(self._root_output(m, out, tr, scope, f))
        if exports:
            body.append(M.Blank())
            body.extend(exports)
        f.body = body
        self._uses(tr, f)
        return f

    def _translator(self, m: Module, syms: dict[str, Sym], f: M.SourceFile, root: bool) -> Translator:
        def note(kind: str, message: str) -> None:
            self.human(kind, f"{m.rel}: {message}" if m.rel != "." else message)

        return Translator(self.ev, syms, lambda rng: self.source_text(m, rng), note,
                          M.Intr("module_dir", []), self.kinds)

    def _uses(self, tr: Translator, f: M.SourceFile) -> None:
        for use in tr.uses:
            if use == "buldoz":
                f.imports.add(("buldoz", None))
            elif use == "_tf":
                f.imports.add(("_tf", None))
            elif use.startswith("provider:"):
                f.imports.add(("buldoz.providers", use.split(":", 1)[1]))
            else:
                f.imports.add(("buldoz", use))

    def _root_variable(self, var: Any, target: M.Expr, tr: Translator, scope: Scope) -> list[M.Stmt]:
        cfg = self.config
        name = var.name
        kind = _var_kind(var.type)
        default = None
        if var.default is not None:
            value = scope.variables[name][0] if name not in cfg.tfvars else tr.ev._quiet(var.default, scope)
            if not isinstance(value, Unknown):
                try:
                    default = value_to_model(_plain(value))
                except ValueError:
                    default = None
        comments = [f"{var.rng.file}:{var.rng.line} variable \"{name}\""]
        if var.sensitive:
            method = "get_secret" if var.default is not None else "require_secret"
            call = M.Call(M.Attr(M.Name("config"), method), [M.Lit(name)])
            self.toml["config_comments"][name] = (f'{name} = {{ secret = "…" }}  # {TODO_TAG}: the secret ref '
                                                  "of a sensitive variable (never copied from tfvars)")
        else:
            if name in cfg.tfvars:
                value = tr.ev._quiet(cfg.tfvars[name].expr, scope)
                if not find_unknown(value):
                    self.toml["config"][name] = _plain(value)
            elif var.default is None:
                self.toml["config_comments"][name] = f'{name} = …  # {TODO_TAG}: variable "{name}" has no value'
            suffix = {"int": "_int", "float": "_float", "bool": "_bool", "object": "_object"}.get(kind, "")
            if kind == "number":
                suffix = "_int" if _integral(default) else "_float"
            if var.default is not None:
                args: list[M.Expr] = [M.Lit(name)] + ([default] if default is not None and
                                                      not (isinstance(default, M.Lit) and default.value is None)
                                                      else [])
                call = M.Call(M.Attr(M.Name("config"), "get" + suffix), args)
            else:
                call = M.Call(M.Attr(M.Name("config"), "require" + suffix), [M.Lit(name)])
        for env, values in cfg.envs.items():
            if name in values and not var.sensitive:
                value = tr.ev._quiet(values[name].expr, scope)
                if not find_unknown(value):
                    self.toml.setdefault("envs", {}).setdefault(env, {})[name] = _plain(value)
        if isinstance(var.type, A.FunctionCall) and var.type.name == "set" and not var.sensitive:
            tr.uses.add("_tf")  # Terraform's set: unique elements, in its order
            call = M.Call(M.Attr(M.Name("_tf"), "toset"), [call])
        out: list[M.Stmt] = [M.Assign(target, call, comments)]
        out.extend(self._validations(var, tr, Ctx(scope)))
        return out

    def _validations(self, var: Any, tr: Translator, ctx: Ctx) -> list[M.Stmt]:
        out: list[M.Stmt] = []
        for v in var.validations:
            cond = v.body.attributes.get("condition")
            msg = v.body.attributes.get("error_message")
            if cond is None:
                continue
            test = tr.expr(cond.expr, ctx)
            message = tr.expr(msg.expr, ctx) if msg is not None else M.Lit(f"invalid value for {var.name}")
            if isinstance(test, M.Todo) or isinstance(message, M.Todo):
                out.append(M.Comment([f"{TODO_TAG}: validation of {var.name}: {test.reason if isinstance(test, M.Todo) else 'message'}"]))
                continue
            out.append(M.If(M.Unary("not", test), [M.Raise(message)],
                            [f"{v.rng.file}:{v.rng.line} validation"]))
        return out

    def _root_output(self, m: Module, out: Any, tr: Translator, scope: Scope, f: M.SourceFile) -> list[M.Stmt]:
        if out.expr is None:
            return []
        value = tr.expr(out.expr, Ctx(scope))
        comments = [f"{out.rng.file}:{out.rng.line} output \"{out.name}\""]
        if isinstance(value, M.Todo):
            comments.append(f"{TODO_TAG}: {value.reason}")
            self.human("todo_expression", f"output {out.name}: {value.reason}", out.rng)
        if out.sensitive and isinstance(value, (M.Attr, M.Index)) and tr.unknown(out.expr, Ctx(scope)):
            f.imports.add(("buldoz", "Output"))
            value = M.Call(M.Attr(M.Name("Output"), "secret"), [value])
        elif out.sensitive:
            comments.append("sensitive in Terraform: an export is a pointer, sensitive where the values it points "
                            "to are (16)")
        name = export_name(out.name)
        if name != out.name:
            comments.append(f"export name {name!r} (Terraform output {out.name!r})")
        f.imports.add(("buldoz", "export"))
        return [M.ExprStmt(M.Call(M.Name("export"), [M.Lit(name), value]), comments)]

    # ---------------------------------------------------------------- providers (root)

    def _default_kind(self, local: str, m: Module) -> str:
        """The kind of a provider no resource needs (backend facts only)."""
        source = m.provider_source(local)
        ns = self.t.native_ns(source)
        if ns is not None:
            self.kinds_used.setdefault(ns, f"buldoz/{ns}")
            return ns
        return self.kind_of(local, m)

    def _providers(self, m: Module, scope: Scope, names: Names, syms: dict[str, Sym], tr: Translator,
                   body: list[M.Stmt], f: M.SourceFile) -> None:
        explicit = _explicit_default_refs(m)
        needed = self._ref_kinds(m)
        accounts: dict[str, str] = {}  # role_arn source text → account config key
        empty_keys: set[str] = set()  # the keys left empty (bdz import terraform fills them)
        for p in m.provider_configs:
            ref = f"{p.name}.{p.alias}" if p.alias else p.name
            kinds = needed.get(ref) or [self._default_kind(p.name, m)]
            backend_name = p.alias or "default"
            infos = [ProviderInfo(p.name, p.alias, kind, f"{kind}.{backend_name}", None) for kind in kinds]
            info = infos[0]
            self.providers[info.ref] = info
            for i in infos:
                self.by_kind[(info.ref, i.kind)] = i
            attrs = p.config.attributes
            settings = {k: a for k, a in attrs.items() if k not in CREDENTIAL_ATTRS and k != "alias"}
            ctx = Ctx(scope)
            known = all(tr.status(a.expr, ctx)[0] == KNOWN for a in settings.values()) and \
                not any(b.type == "default_tags" for b in p.config.blocks)
            literal_account = "account" in settings or "allowed_account_ids" in settings
            for i in infos:
                self._credentials(p, i, tr, ctx, m)
            role_arn = _role_arn(p)
            account_from_arn = None
            if role_arn is not None:
                status, value = tr.status(role_arn.expr, ctx)
                if status == KNOWN and isinstance(value, str) and _ARN_ACCOUNT.match(value):
                    account_from_arn = _ARN_ACCOUNT.match(value).group(1)  # type: ignore[union-attr]
            if not p.alias and p.name not in explicit and known and (literal_account or account_from_arn):
                for i in infos:
                    kind = i.kind
                    i.config_keys = True
                    for k, a in settings.items():
                        value = tr.status(a.expr, ctx)[1]
                        if k == "allowed_account_ids" and isinstance(value, list) and len(value) == 1:
                            self.toml["config"][f"{kind}:account"] = value[0]
                        else:
                            self.toml["config"][f"{kind}:{k}"] = _plain(value)
                    if account_from_arn and not literal_account:
                        self.toml["config"][f"{kind}:account"] = account_from_arn
                    cfg = M.Call(M.Name("Config"), [M.Lit(kind)])
                    i.account = M.Call(M.Attr(cfg, "require"), [M.Lit("account")])
                    i.region = M.Call(M.Attr(cfg, "get"), [M.Lit("region")])
                continue
            base = f"{p.name}_{p.alias}" if p.alias else \
                (f"{p.name}_default" if p.name in self._namespaces() else p.name)  # never the module's name
            for n, i in enumerate(infos):  # one Provider per kind: the native one first, then <name>_plain
                i.var = names.add(base + ("_plain" if n else ""), "provider")
            kwargs: list[tuple[str, M.Expr]] = []
            comments = [f"{p.rng.file}:{p.rng.line} provider \"{p.name}\"" + (f" (alias {p.alias})" if p.alias else "")]
            pre: list[M.Stmt] = []
            region: M.Expr | None = None
            account: M.Expr | None = None
            for k, a in settings.items():
                value = tr.expr(a.expr, ctx)
                if isinstance(value, M.Todo) or tr.unknown(a.expr, ctx):
                    comments.append(f"{TODO_TAG}: {k} = {_one_line(self.source_text(m, a.expr.rng))}: "
                                    f"{value.reason if isinstance(value, M.Todo) else 'known only at apply'}")
                    self.human("todo_provider", f"provider {info.ref}: {k} is known only at apply or not "
                               "converted (a backend's config is known at synth)", a.rng)
                    continue
                if k == "region":
                    region = value
                if k == "account":
                    account = value
                kwargs.append((k, value))
            if "account" not in settings and "allowed_account_ids" not in settings:
                text = _one_line(self.source_text(m, role_arn.expr.rng)) if role_arn is not None else None
                key = accounts.get(text) if text else None
                if key is None:
                    key = f"{backend_name}_account"
                    if text:
                        accounts[text] = key
                    if account_from_arn:
                        self.toml["config"][key] = account_from_arn
                    else:
                        self.toml["config"][key] = ""
                        self.toml["config_comments"][key] = (
                            f"{TODO_TAG}: the account of provider {info.ref} (Terraform does not state it); "
                            "bdz import terraform fills it from the ARNs in state")
                        self.human("config_value", f"provider {info.ref}: its account is config key {key!r}, "
                                   "left empty for bdz import terraform to fill", p.rng)
                        empty_keys.add(key)
                    acct = Names(names.taken).add(key)
                    if acct not in names.taken:
                        names.taken.add(acct)
                        pre.append(M.Assign(M.Name(acct), M.Call(M.Attr(M.Name("config"), "require"), [M.Lit(key)]),
                                            [f"the account of provider {info.ref}"
                                             + ("" if account_from_arn else ", filled by bdz import terraform")]))
                    syms[f"account:{key}"] = Sym(M.Name(acct))
                account = syms[f"account:{key}"].expr
                kwargs.append(("account", account))
                if key in empty_keys:
                    self.map_accounts.update({i.backend: key for i in infos if _MAP_BACKEND.match(i.backend)})
            for i in infos:
                i.region, i.account = region, account
            for b in p.config.blocks:
                if b.type == "default_tags":
                    tags = b.body.attributes.get("tags")
                    if tags is not None:
                        value = tr.expr(tags.expr, ctx)
                        if isinstance(value, M.Todo):
                            comments.append(f"{TODO_TAG}: default_tags: {value.reason}")
                        else:
                            kwargs.append(("default_tags", value))
                elif b.type == "ignore_tags":
                    comments.append(f"{TODO_TAG}: ignore_tags (partial ownership of foreign tags) is not converted")
                    self.human("todo_provider", f"provider {info.ref}: ignore_tags is partial ownership of foreign "
                               "tags (not designed): not converted", b.rng)
                elif b.type not in CREDENTIAL_BLOCKS:
                    comments.append(f"{TODO_TAG}: block {b.type} is not converted")
                    self.human("todo_provider", f"provider {info.ref}: block {b.type} is not converted", b.rng)
            stmts: list[M.Stmt] = []
            for n, i in enumerate(infos):
                f.imports.add(("buldoz.providers", i.kind))
                stmts.append(M.Assign(M.Name(i.var), M.Call(M.Attr(M.Name(i.kind), "Provider"),  # type: ignore[arg-type]
                                                            [M.Lit(backend_name)], kwargs),
                                      comments if not n else [f"the same configuration for the plain types ({i.kind})"]))
            body.append(M.Blank())
            body.extend(pre)
            if pre:
                body.append(M.Blank())
            # providers referencing other declarations are placed with them (ordered below)
            deps = _refs_of([a.expr for a in settings.values()] + [b.body.attributes["tags"].expr
                                                                   for b in p.config.blocks
                                                                   if b.type == "default_tags" and
                                                                   "tags" in b.body.attributes])
            if deps - {d for d in deps if d.startswith("var.")}:
                body.pop()  # the blank
                self._deferred_providers.append((p, stmts, deps))
            else:
                body.extend(stmts)
        # resources whose provider has no configuration block (Terraform configured it from the
        # environment, or it needs none): an explicit backend with an empty config
        for local, kinds in sorted(needed.items()):
            if "." in local or local in self.providers:
                continue
            for n, kind in enumerate(kinds):
                var = names.add(local + ("_plain" if n else ""), "provider")
                info = ProviderInfo(local, None, kind, f"{kind}.default", var)
                self.providers.setdefault(local, info)
                self.by_kind[(local, kind)] = info
                f.imports.add(("buldoz.providers", kind))
                body.append(M.Blank())
                body.append(M.Assign(M.Name(var), M.Call(M.Attr(M.Name(kind), "Provider"), [M.Lit("default")]),
                                     [f"provider \"{local}\" has no configuration block",
                                      f"{TODO_TAG}: set its backend config (Terraform read it from the environment)"]))
                self.human("todo_provider", f"provider {local} has no configuration block: {kind}.Provider(\"default\") "
                           "is declared with an empty config; set its backend config")

    def _credentials(self, p: ProviderConfig, info: ProviderInfo, tr: Translator, ctx: Ctx, m: Module) -> None:
        attrs = p.config.attributes
        entry: dict[str, Any] = {}
        comments: list[str] = []
        for b in p.config.blocks:
            if b.type == "assume_role":
                entry["source"] = "assume_role"
                for k, a in b.body.attributes.items():
                    if k not in ("role_arn", "session_name", "external_id", "duration"):
                        comments.append(f"{TODO_TAG}: assume_role.{k} is not converted")
                        continue
                    status, value = tr.status(a.expr, ctx)
                    if status == KNOWN and isinstance(value, str):
                        entry[k] = value
                    else:
                        text = _one_line(self.source_text(m, a.expr.rng))
                        comments.append(f"{TODO_TAG}: {k} = {text} (computed in Terraform: write the value)")
                        if k == "role_arn":
                            entry[k] = ""
                            self.human("credentials", f"provider {info.ref}: assume_role.role_arn is computed "
                                       f"({text}): write it in buldoz.toml [credentials.\"{info.backend}\".default]",
                                       a.rng)
            elif b.type == "assume_role_with_web_identity":
                comments.append(f"{TODO_TAG}: assume_role_with_web_identity: use source = \"assume_role\" with "
                                "base = \"web_identity\"")
        if "profile" in attrs:
            status, value = tr.status(attrs["profile"].expr, ctx)
            if entry:
                entry["base"] = f"profile:{value}" if status == KNOWN else "ambient"
            else:
                entry["source"] = f"profile:{value}" if status == KNOWN else "profile:…"
        static = sorted(k for k in attrs if k in ("access_key", "secret_key", "token"))
        if static:
            comments.append(f"{TODO_TAG}: static keys ({', '.join(static)}) are refused, never copied")
        if entry or comments:
            self.toml["credentials"][info.backend] = (entry, comments)

    # ---------------------------------------------------------------- declarations of a module

    def _declarations(self, m: Module, scope: Scope, names: Names, syms: dict[str, Sym], tr: Translator,
                      f: M.SourceFile, component: bool, root: bool = False) -> list[M.Stmt]:
        """Locals, resources, data sources and module calls, in dependency
        order (source order otherwise)."""
        nodes: dict[str, _Node] = {}
        local_blocks = _local_blocks(m)
        for local in m.locals.values():
            nodes[f"local.{local.name}"] = _Node(f"local.{local.name}", _pos(local.rng),
                                                  _refs_of([local.expr]), ("local", local))
        for r in m.resources.values():
            deps = _refs_of([e for e, _ in _body_items(r.config)] + [x for x in (r.count, r.for_each) if x] +
                            list(r.depends_on))
            if r.lifecycle is not None:
                deps |= _refs_of([e for e, _ in _body_items(r.lifecycle.body)])
            if root:
                deps |= self._provider_dep(r)
            nodes[r.address] = _Node(r.address, _pos(r.rng), deps, ("resource", r))
        for r in m.resources.values():
            # a fold whose item depends on the parent (a policy named after the group it is attached to) would
            # be a cycle: references to the parent's own inputs read the value the program gives them
            t = self.t.of(m, r) if r.mode == "managed" else None
            if t is not None and t.rung == "folded" and isinstance(t.parent, Local) and t.parent_module is m \
                    and t.parent_address in nodes \
                    and _reaches(nodes, nodes[r.address].deps - {t.parent_address}, t.parent_address):
                self._inline[(id(m), t.parent_address)] = (tr, Ctx(scope))
        for r in m.resources.values():  # constructor folds: the child's dependencies are its parent's
            if r.mode == "managed" and self._ctor_candidate(m, r, scope):
                parent = self.t.of(m, r).parent_address
                assert parent is not None
                rest = nodes[r.address].deps - {parent}
                self._ctor[(id(m), r.address)] = parent in nodes and not _reaches(nodes, rest, parent)
                if self._ctor[(id(m), r.address)]:
                    nodes[parent].deps |= rest
                    del nodes[r.address]
        for call in m.module_calls.values():
            deps = _refs_of([a.expr for a in call.inputs.values()] + [x for x in (call.count, call.for_each) if x] +
                            list(call.depends_on) + list(call.providers.values()))
            if root:
                deps |= {f"provider:{p}" for p in self.providers if "." not in p}
                deps |= {f"provider:{_traversal_text(v)}" for v in call.providers.values()}
            nodes[f"module.{call.name}"] = _Node(f"module.{call.name}", _pos(call.rng), deps, ("module", call))
        for p, stmt, deps in self._deferred_providers if root else []:
            info = self.providers[f"{p.name}.{p.alias}" if p.alias else p.name]
            nodes[f"provider:{info.ref}"] = _Node(f"provider:{info.ref}", _pos(p.rng), deps, ("provider", stmt))
        if root:
            self._deferred_providers = []
        if "@symbols" not in syms:
            self._symbols(m, scope, names, syms, component)
        order = _toposort(nodes)
        out: list[M.Stmt] = []
        prev_block: A.Range | None = None
        for node in order:
            kind, payload = node.payload
            if kind == "local":
                block = local_blocks.get(id(payload))
                stmt = self._local(payload, m, scope, syms, tr)
                if block is None or block is not prev_block:
                    out.append(M.Blank())
                    stmt.comments.insert(0, f"{payload.rng.file}:{block.line if block else payload.rng.line} locals")
                prev_block = block
                out.append(stmt)
                continue
            prev_block = None
            out.append(M.Blank())
            if kind == "provider":
                out.extend(payload)
            elif kind == "resource":
                if payload.mode == "managed":
                    out.extend(self._resource(payload, m, scope, syms, tr, f, component))
                else:
                    out.extend(self._data(payload, m, scope, syms, tr))
            else:
                out.extend(self._module_call(payload, m, scope, syms, tr, f, component))
        return out

    def _symbols(self, m: Module, scope: Scope, names: Names, syms: dict[str, Sym], component: bool) -> None:
        """What each declaration's name stands for (references may come before
        declarations in the source, and providers read module outputs)."""
        syms["@symbols"] = Sym(M.Lit(None))
        collide = self._collide_names(m)
        info = self.modules.get(id(m))
        for r in m.resources.values():
            if r.mode == "data":  # values (policy documents): the function's own names
                syms[r.address] = self._data_sym(r, m, scope, names)
            else:
                ident = info.res_attrs[r.address] if component and info is not None else \
                    names.add(r.name if r.name not in collide else f"{r.name}_{_stem(r.type)}", "resource")
                syms[r.address] = self._resource_sym(r, m, scope, ident, component)
        for call in m.module_calls.values():
            ident = info.call_attrs[call.name] if component and info is not None else \
                names.add(call.name, Path(call.source).name or "module")
            syms[f"module.{call.name}"] = self._call_sym(call, m, ident, component)
        for local in m.locals.values():
            syms[f"local.{local.name}"] = Sym(M.Name(names.add(local.name, "local")))

    def _provider_dep(self, r: Resource) -> set[str]:
        ref = str(r.provider) if r.provider else r.implied_provider
        return {f"provider:{ref}"} if ref in self.providers else set()

    def _local(self, local: Any, m: Module, scope: Scope, syms: dict[str, Sym], tr: Translator) -> M.Assign:
        value = tr.expr(local.expr, Ctx(scope))
        comments = []
        if isinstance(value, M.Todo):
            comments.append(f"{TODO_TAG}: local.{local.name}: {value.reason}")
            self.human("todo_expression", f"{_mod(m)}local.{local.name}: {value.reason}", local.rng)
        return M.Assign(syms[f"local.{local.name}"].expr, value, comments)

    # ---------------------------------------------------------------- resources

    def _resource_sym(self, r: Resource, m: Module, scope: Scope, ident: str, component: bool) -> Sym:
        expr: M.Expr = M.Attr(M.Name("self"), ident) if component else M.Name(ident)
        local = r.provider.name if r.provider else r.implied_provider
        mode = _mode(r.count, r.for_each)
        status = self._instances_status(r.count, r.for_each, scope)
        if status == UNKNOWN:
            return Sym(expr, TODO, mode, todo=f"{r.address}: count/for_each known only at apply")
        t = self.t.of(m, r)
        if t.rung == "folded":
            return Sym(expr, TODO, mode, todo=f"{r.address} is folded into its parent's "
                       f"{'/'.join(t.target['property'])} (no object of its own)")
        if t.rung == "native":
            shape = self._native_shape(t)
            return Sym(expr, RESOURCE, mode,
                       attr_expr=lambda obj, a, t=t, s=shape, r=r, m=m: self._native_ref(obj, a, t, s, r, m=m))
        kind = self.kind_of(local, m)
        shape = self.shapes.resource(kind, m.provider_source(local), r.type)
        return Sym(expr, RESOURCE, mode, attr_name=(lambda a, s=shape: s.py_name([a]) if s else a))

    def _input_expr(self, r: Resource, attr: str, t: Target, inline: tuple[Translator, Ctx],
                    m: Module) -> M.Expr | None:
        """The expression the program gives the property ``attr`` reads, when
        it is one of the resource's own inputs (None otherwise)."""
        entry = t.entry or {}
        attrs = entry.get("attrs") or {}
        target = (entry.get("refs") or {}).get(attr) or (attrs.get(attr) or {}).get("path")
        if not isinstance(target, list):
            return None
        for name, a in r.config.attributes.items():
            spec = attrs.get(name) or {}
            if spec.get("path") == target and not ({"codec", "value", "unit"} & set(spec)):
                tr, ctx = inline
                value = tr.expr(a.expr, ctx)
                if isinstance(value, M.Todo):
                    return None
                self.difference("fold_cycle", f"{_mod(m)}{r.address}.{attr}: read as the value the program gives "
                                f"it (a fold into {r.address} would otherwise form a dependency cycle)",
                                _mod(m) + r.address)
                return value
        return None

    def _native_shape(self, t: Target) -> TypeShape | None:
        bundle = self.c.registries.bundles.get(t.kind)
        return self.shapes.native(bundle, t.type) if bundle is not None and t.type else None

    def _native_ref(self, obj: M.Expr, attr: str, t: Target, shape: TypeShape | None, r: Resource,
                    seen: frozenset[str] = frozenset(), m: Module | None = None) -> M.Expr:
        """``x.<attr>`` of a native resource: the attribute the tfmap's
        ``refs`` name (``id`` → ``RoleName``), a template of them, or the
        property the attribute maps to."""
        entry = t.entry or {}
        inline = self._inline.get((id(m), r.address)) if m is not None else None
        if inline is not None and r.count is None and r.for_each is None:
            got = self._input_expr(r, attr, t, inline, m)  # type: ignore[arg-type]
            if got is not None:
                return got
        spec: Any = (entry.get("refs") or {}).get(attr)
        if spec is None:
            a = (entry.get("attrs") or {}).get(attr) or {}
            if "path" in a and not ({"codec", "value", "unit"} & set(a)):
                spec = a["path"]
            elif a.get("tags"):
                spec = ["Tags"]
        if spec is None or attr in seen:
            raise _Todo(f"{r.type}.{attr}: the tfmap maps it to no attribute of {t.type}")
        if isinstance(spec, list):
            if len(spec) != 1 or spec[0] == "*":
                raise _Todo(f"{r.type}.{attr}: a nested attribute of {t.type} ({'/'.join(spec)})")
            return M.Attr(obj, _py_top(shape, spec[0]))
        parts: list[str | M.Expr] = []
        for kind, value in _template_parts(str(spec)):
            if kind == "text":
                parts.append(value)
            elif kind == "self":
                parts.append(M.Attr(obj, _py_top(shape, value)))
            else:
                parts.append(self._native_ref(obj, value, t, shape, r, seen | {attr}))
        return _fstr_parts(parts)

    def _instances_status(self, count: A.Expr | None, for_each: A.Expr | None, scope: Scope) -> str:
        if count is None and for_each is None:
            return KNOWN
        res = self.ev.evaluate(count if count is not None else for_each, scope.with_instance())  # type: ignore[arg-type]
        if res.status == UNKNOWN:
            value = res.value
            if for_each is not None and isinstance(value, dict) and not find_unknown(list(value)):
                return KNOWN  # keys known, values only at apply
            return UNKNOWN
        return res.status

    def _resource(self, r: Resource, m: Module, scope: Scope, syms: dict[str, Sym], tr: Translator,
                  f: M.SourceFile, component: bool) -> list[M.Stmt]:
        sym = syms[r.address]
        address = _mod(m) + r.address
        comments = [f"{r.rng.file}:{r.rng.line} {r.address}"]
        comments = comments + self._carried_comments(m, r.rng)
        t = self.t.of(m, r)
        if self._instances_status(r.count, r.for_each, scope) == UNKNOWN:
            comments.append(f"{TODO_TAG}: {r.address}: count/for_each known only at apply")
            self.human("todo_resource", f"{address}: count/for_each known only at apply: not converted", r.rng,
                       address)
            return [M.Comment(comments + _commented(self.source_text(m, r.rng)))]
        if t.rung == "folded":
            return self._fold_stmt(r, m, scope, tr, f, t, comments, address)
        if t.rung == "native":
            return self._native_resource(r, m, scope, syms, tr, f, component, t, sym, comments, address)
        local = r.provider.name if r.provider else r.implied_provider
        kind = self.kind_of(local, m)
        source = m.provider_source(local)
        shape = self.shapes.resource(kind, source, r.type)
        if t.reason and self.t.native_ns(source) is not None:
            comments.append(f"plain type: {t.reason}")
        f.imports.add(("buldoz.providers", kind))
        ctx = self._instance_ctx(r, scope)
        kwargs, extra_comments = self._arguments(r.config, r.type, shape, ctx, tr, m, address, top=True)
        comments += extra_comments
        opts = self._options(r, m, ctx, syms, tr, f, component, comments, address, kind)
        call_kwargs = list(kwargs)
        mode = sym.mode
        if mode in ("count", "for_each"):
            call_kwargs.insert(0, ("key", self._key_expr(r.count, r.for_each, scope, tr, ctx)))
        if opts is not None:
            call_kwargs.append(("opts", opts))
        name = address_name(r.name if r.address not in self._collisions(m) else f"{r.name}-{_stem(r.type, '-')}")
        call = M.Call(M.Attr(M.Name(kind), r.type), [M.Lit(name)], call_kwargs)
        return [self._instances_stmt(sym.expr, call, r.count, r.for_each, scope, tr, comments)]

    # ---------------------------------------------------------------- native resources (C4)

    def _native_resource(self, r: Resource, m: Module, scope: Scope, syms: dict[str, Sym], tr: Translator,
                         f: M.SourceFile, component: bool, t: Target, sym: Sym, comments: list[str],
                         address: str) -> list[M.Stmt]:
        ns = t.kind
        assert t.type is not None
        shape = self._native_shape(t)
        service, cls = binding(t.type)
        f.imports.add(("buldoz.providers", ns))
        ctx = self._instance_ctx(r, scope)
        kwargs, extra = self._native_arguments(r.config, r, t, shape, ctx, tr, m, f, address)
        comments += extra
        folded: dict[str, list[M.Expr]] = {}
        for child, ct in self._ctor_children(m, r):
            key = _py_top(shape, ct.target["property"][0])
            folded.setdefault(key, []).append(self._ctor_value(child, ct, m, scope, tr, shape))
            comments.append(f"{child.rng.file}:{child.rng.line} {child.address} → {key}"
                            + (" (exclusive: see CONVERSION.md)" if ct.target.get("exclusive") else ""))
            comments += self._carried_comments(m, child.rng)
        for key, values in folded.items():
            kwargs.append((key, _concat_lists(values)))
        opts = self._options(r, m, ctx, syms, tr, f, component, comments, address, ns, t, shape)
        call_kwargs = _keyword_args(kwargs)
        if sym.mode in ("count", "for_each"):
            call_kwargs.insert(0, ("key", self._key_expr(r.count, r.for_each, scope, tr, ctx)))
        if opts is not None:
            call_kwargs.append(("opts", opts))
        name = address_name(r.name if r.address not in self._collisions(m) else f"{r.name}-{_stem(r.type, '-')}")
        cls_expr = M.Attr(M.Attr(M.Name(ns), service), cls) if service else M.Attr(M.Name(ns), cls)
        call = M.Call(cls_expr, [M.Lit(name)], call_kwargs)
        return [self._instances_stmt(sym.expr, call, r.count, r.for_each, scope, tr, comments)]

    def _native_arguments(self, body: A.Body, r: Resource, t: Target, shape: TypeShape | None, ctx: Ctx,
                          tr: Translator, m: Module, f: M.SourceFile, address: str, base: tuple[str, ...] = (),
                          skip: frozenset[str] = frozenset()) -> tuple[list[tuple[str, M.Expr]], list[str]]:
        """A resource body as the native type's arguments, by the tfmap
        entry's ``attrs`` (paths relative to ``base``: a folded item's
        property); the comments for what is dropped, left out or a TODO."""
        entry = t.entry or {}
        attrs: dict[str, Any] = entry.get("attrs") or {}
        ignore = set(entry.get("ignore") or [])
        drop = entry.get("drop") or {}
        state_only = set(entry.get("state_only") or [])
        tree = _Tree()
        comments: list[str] = []

        def text(a: A.Attribute) -> str:
            return _one_line(self.source_text(m, a.rng))

        def unmapped(tf_path: str, a: A.Attribute | A.Block) -> None:
            what = text(a) if isinstance(a, A.Attribute) else f"block {tf_path}"
            if tf_path in ignore:
                comments.append(f"{what}: computed by the provider, left out")
            elif tf_path in drop:  # the report lists these (classify)
                reason = drop[tf_path] if isinstance(drop, dict) else "Terraform behaviour only"
                comments.append(f"{what}: dropped ({reason})")
            elif tf_path in state_only:
                comments.append(f"{TODO_TAG}: {what}: cloud state {t.type} does not serve yet (state_only)")
            else:
                comments.append(f"{TODO_TAG}: {what}: not mapped to {t.type} by the tfmap")

        def value_of(tf_path: str, a: A.Attribute, spec: dict[str, Any], path: list[str], c: Ctx) -> M.Expr | None:
            uses = set(tr.uses)
            value = tr.expr(a.expr, c)
            if isinstance(value, M.Todo):
                comments.append(f"{TODO_TAG}: {tf_path}: {value.reason}")
                self.human("todo_expression", f"{tf_path}: {value.reason}", a.rng, address)
                return value
            if spec.get("codec") == "json_string":
                json_text = value
                value = self._json_value(value, a.expr, tr, c, f)
                if value is not json_text and isinstance(_unwrap(a.expr), A.ScopeTraversal):
                    tr.uses = uses  # a policy document's .json read as the document: no _tf.policy_json
                if isinstance(value, M.Todo):
                    comments.append(f"{TODO_TAG}: {tf_path}: {value.reason}")
                    self.human("todo_expression", f"{tf_path}: {value.reason}", a.rng, address)
                return value
            if "value" in spec:
                value = _value_map(value, spec["value"])
            if "unit" in spec:
                value = _unit(value, spec["unit"])
            want = shape.value_type(list(base) + path) if shape is not None else None
            return self._coerce(value, a.expr, want, tr, c)

        def attribute(tf_path: str, a: A.Attribute, into: _Tree, rel: int, c: Ctx) -> None:
            spec = attrs.get(tf_path)
            if tf_path in skip:
                return
            if spec is None:
                unmapped(tf_path, a)
                return
            if spec.get("autoname_prefix"):
                comments.append(f"{text(a)}: autonamed (Buldoz's prefix is the logical name, 12 § A5)")
                self.human("autoname", f"{tf_path}: the name is generated from the logical name; to keep the "
                           "existing object, set its name to the one in state", a.rng, address)
                return
            if spec.get("tags"):
                path = list(spec.get("path") or ["Tags"])
                value = tr.expr(a.expr, c)
                if isinstance(value, M.Todo):
                    comments.append(f"{TODO_TAG}: {tf_path}: {value.reason}")
                    self.human("todo_expression", f"{tf_path}: {value.reason}", a.rng, address)
                into.put(path[rel:], value)  # map form (12 § B6)
                return
            if "path" not in spec:
                kind = next(iter(set(spec) - {"path"}), "?")
                comments.append(f"{TODO_TAG}: {text(a)}: {kind} is not written yet")
                self.human("todo_attribute", f"{tf_path}: tfmap {kind} (not written yet)", a.rng, address)
                return
            path = list(spec["path"])
            value = value_of(tf_path, a, spec, path, c)
            if value is not None and not into.put(path[rel:], value):
                comments.append(f"{TODO_TAG}: {text(a)}: path {'/'.join(path)} does not fit its block")

        def block_item(b: A.Body, prefix: str, c: Ctx) -> tuple[list[str], _Tree] | None:
            """A nested block as an item of the list its attributes' paths name."""
            specs = {k: v for k, v in attrs.items() if k.startswith(prefix + ".") and "path" in v}
            if not specs:
                return None
            paths = [v["path"] for v in specs.values()]
            star = [p.index("*") if "*" in p else -1 for p in paths]
            if len(set(star)) != 1 or (star[0] >= 0 and len({tuple(p[:star[0]]) for p in paths}) != 1):
                return None
            container = paths[0][:star[0]] if star[0] >= 0 else []
            rel = star[0] + 1 if star[0] >= 0 else 0
            item = _Tree() if star[0] >= 0 else tree
            for name, a in b.attributes.items():
                attribute(f"{prefix}.{name}", a, item, rel, c)
            for inner in b.blocks:
                unmapped(f"{prefix}.{inner.type}", inner)
            return container, item

        for name, a in body.attributes.items():
            attribute(name, a, tree, 0, ctx)
        for b in body.blocks:
            if b.type == "timeouts" and not base:
                continue
            if b.type == "dynamic" and b.labels:
                bname = b.labels[0]
                content = b.body.blocks_of("content")
                fe = b.body.attributes.get("for_each")
                if not content or fe is None or tr.unknown(fe.expr, ctx):
                    comments.append(f"{TODO_TAG}: dynamic {bname}: not converted")
                    continue
                it = dynamic_iterator(b)
                it_name = next(iter(it))
                kname, vname = f"{identifier(it_name)}_key", f"{identifier(it_name)}_value"
                inner = ctx.bind({it_name: (IterRef(kname, vname), it[it_name])})
                one = block_item(content[0].body, bname, inner)
                if one is None or not one[0]:
                    unmapped(bname, b)
                    continue
                tr.uses.add("_tf")
                coll = tr.expr(fe.expr, ctx)
                tree.extend(one[0], M.Spread(M.Comp(one[1].model(shape, list(base) + one[0] + ["*"]),
                                                    [kname, vname], M.Call(M.Attr(M.Name("_tf"), "items"), [coll]))))
                continue
            got = block_item(b.body, b.type, ctx)
            if got is None:
                unmapped(b.type, b)
                continue
            container, item = got
            if container:
                tree.extend(container, item)
        return tree.kwargs(shape, list(base)), comments

    def _json_value(self, value: M.Expr, expr: A.Expr, tr: Translator, ctx: Ctx, f: M.SourceFile) -> M.Expr:
        """A JSON string (``json_string``) as the object the native type takes:
        ``jsonencode(x)`` → x, a policy document's ``.json`` → the document,
        a literal → its value, else ``json.loads`` at synth."""
        e = _unwrap(expr)
        if isinstance(e, A.FunctionCall) and e.name == "jsonencode" and len(e.args) == 1:
            return tr.expr(e.args[0], ctx)
        if isinstance(value, M.Call) and isinstance(value.func, M.Attr) and value.func.name == "policy_json" \
                and isinstance(value.func.obj, M.Name) and value.func.obj.id == "_tf" and value.args:
            return value.args[0]  # a policy document's .json: the document itself
        if isinstance(e, A.TemplateExpr) and e.is_string_literal():
            try:
                return value_to_model(json.loads(str(e.parts[0].value)))  # type: ignore[attr-defined]
            except ValueError:
                return M.Todo("…", "not valid JSON")
        if tr.unknown(expr, ctx):
            return M.Todo("…", "a JSON string known only at apply (the native type takes the object)")
        f.imports.add(("json", None))
        return M.Call(M.Attr(M.Name("json"), "loads"), [value])

    # ---------------------------------------------------------------- folds (relation property)

    def _ctor_candidate(self, m: Module, r: Resource, scope: Scope) -> bool:
        """A folded resource written as its parent's constructor argument:
        parent single, in the same module, the child unconditional with
        instances known at synth, an item of a top-level list property the
        parent does not set itself."""
        t = self.t.of(m, r)
        if t.rung != "folded" or not isinstance(t.parent, Local) or t.parent_module is not m:
            return False
        if "item" not in t.target or len(t.target["property"]) != 1:
            return False
        parent = m.resources.get(t.parent_address or "")
        if parent is None or parent.count is not None or parent.for_each is not None:
            return False
        if r.count is not None and _toggle_or_one(r.count):
            return False
        if (r.count is not None or r.for_each is not None) and \
                self._instances_status(r.count, r.for_each, scope) == UNKNOWN:
            return False
        prop = t.target["property"][0]
        pattrs = (self.t.of(m, parent).entry or {}).get("attrs") or {}
        return not any((pattrs.get(name) or {}).get("path", [None])[0] == prop for name in parent.config.attributes)

    def _ctor_children(self, m: Module, r: Resource) -> list[tuple[Resource, Target]]:
        return [(c, ct) for _, c, ct in self.t.folds_into(m, r.address) if self._ctor.get((id(m), c.address))]

    def _ctor_value(self, child: Resource, t: Target, m: Module, scope: Scope, tr: Translator,
                    shape: TypeShape | None) -> M.Expr:
        """A folded child's items, as the list its parent's argument takes."""
        known = self._known_items(child, t, scope)
        if known is not None:
            return M.ListE([value_to_model(_plain(v)) for v in known])
        ctx = self._instance_ctx(child, scope)
        item = self._fold_item(child, t, m, ctx, tr, shape)
        mode = _mode(child.count, child.for_each)
        if mode == "single":
            return M.ListE([item])
        if mode == "count":
            n = tr.expr(child.count, Ctx(scope.with_instance()))  # type: ignore[arg-type]
            return M.Comp(item, ["index"], M.Call(M.Name("range"), [n]))
        names, iterable = self._iterable(child.for_each, scope, tr, Ctx(scope))  # type: ignore[arg-type]
        return M.Comp(item, names, iterable)

    def _known_items(self, child: Resource, t: Target, scope: Scope) -> list[Any] | None:
        """The items of a counted or for_each child whose single-attribute
        item is known at convert time for every instance (a literal list)."""
        parts = _template_parts(str(t.target.get("item", "")))
        if child.count is None and child.for_each is None or len(parts) != 1 or parts[0][0] != "tf":
            return None
        a = child.config.attributes.get(parts[0][1])
        if a is None:
            return None
        coll = child.count if child.count is not None else child.for_each
        if self.ev.evaluate(coll, scope.with_instance()).status != KNOWN:  # type: ignore[arg-type]
            return None  # from variables: the program keeps the loop
        try:
            inst = self.ev.instances(child.count, child.for_each, scope.with_instance(), _Trace())
        except EvalError:
            return None
        pairs = [(i, None) for i in inst] if isinstance(inst, list) else \
            [(_missing(), kv) for kv in inst.items()] if isinstance(inst, dict) else None
        if pairs is None:
            return None
        out = []
        for index, each in pairs:
            res = self.ev.evaluate(a.expr, scope.with_instance(index, each, Unknown({"self"})))
            if res.status == UNKNOWN or find_unknown(res.value) or isinstance(res.value, (dict, list, Unknown)):
                return None
            out.append(res.value)
        return out

    def _fold_item(self, child: Resource, t: Target, m: Module, ctx: Ctx, tr: Translator,
                   shape: TypeShape | None) -> M.Expr:
        """The item a folded resource adds: the entry's ``item`` template over
        its attributes, or (no template) an object from its ``attrs``."""
        item = t.target.get("item")
        if item is None:
            kwargs, _ = self._native_arguments(child.config, child, t, shape, ctx, tr, m, M.SourceFile("", "", []),
                                               _mod(m) + child.address, tuple(t.target["property"]),
                                               frozenset(t.target.get("parent_by", {})))
            return M.DictE([(M.Lit(k), v) for k, v in kwargs])
        parts: list[str | M.Expr] = []
        for kind, value in _template_parts(str(item)):
            if kind == "text":
                parts.append(value)
                continue
            a = child.config.attributes.get(value) if kind == "tf" else None
            if a is None:
                return M.Todo(str(item), f"{child.address}: {value} is not set")
            parts.append(tr.expr(a.expr, ctx))
        return _fstr_parts(parts)

    def _fold_stmt(self, r: Resource, m: Module, scope: Scope, tr: Translator, f: M.SourceFile, t: Target,
                   comments: list[str], address: str) -> list[M.Stmt]:
        """A folded resource as an ``add_<item>``/``set_<prop>`` call on its
        parent (in a loop or a condition for a counted or toggled one)."""
        assert t.parent is not None and t.parent_module is not None
        ctx = self._instance_ctx(r, scope)
        pm = t.parent_module
        parent_t = self.t.of(pm, pm.resources[t.parent_address or ""])
        pshape = self._native_shape(parent_t)
        prop = list(t.target["property"])
        method = t.target.get("method") or _method_of(pshape, prop)
        obj, guard = self._parent_obj(t.parent, m, ctx, tr)
        item = self._fold_item(r, t, m, ctx, tr, pshape)
        if method is None or isinstance(obj, M.Todo):
            why = "no set_/add_ method for the property" if method is None else obj.reason  # type: ignore[union-attr]
            comments.append(f"{TODO_TAG}: folded into {t.parent_address} {'/'.join(prop)}: {why}")
            self.human("todo_resource", f"{address}: folded into its parent's {'/'.join(prop)}: {why}", r.rng,
                       address)
            return [M.Comment(comments + _commented(self.source_text(m, r.rng)))]
        if isinstance(item, M.Todo):
            comments.append(f"{TODO_TAG}: {item.reason}")
            self.human("todo_expression", f"{address}: {item.reason}", r.rng, address)
        comments.append(f"folded into {_parent_desc(t)} {'/'.join(prop)}"
                        + (" (exclusive: see CONVERSION.md)" if t.target.get("exclusive") else ""))
        body: list[M.Stmt] = [M.ExprStmt(M.Call(M.Attr(obj, method), [item]))]
        if guard is not None:
            body = [M.If(guard, body)]
        mode = _mode(r.count, r.for_each)
        if mode == "toggle":
            cond = _toggle_condition(r.count)  # type: ignore[arg-type]
            if cond is not None:
                test = tr.expr(cond[0], Ctx(scope))
                body = [M.If(M.Unary("not", test) if cond[1] else test, body)]
        elif mode == "count":
            n = tr.expr(r.count, Ctx(scope.with_instance()))  # type: ignore[arg-type]
            body = [M.For(["index"], M.Call(M.Name("range"), [n]), body)]
        elif mode == "for_each":
            names, iterable = self._iterable(r.for_each, scope, tr, Ctx(scope))  # type: ignore[arg-type]
            used = {x.id for e in (obj, item) for x in M.walk_expr(e) if isinstance(x, M.Name)}
            if names == ["key", "value"] and "value" not in used and isinstance(iterable, M.Call) \
                    and isinstance(iterable.func, M.Attr) and iterable.func.name == "items" and not iterable.args:
                names, iterable = ["key"], iterable.func.obj  # a mapping's keys (ruff PERF102)
            body = [M.For(names, iterable, body)]
        first = body[0]
        first.comments = comments + list(first.comments)  # type: ignore[attr-defined]
        return body

    def _parent_obj(self, parent: Local | Out | Var, m: Module, ctx: Ctx,
                    tr: Translator) -> tuple[M.Expr, M.Expr | None]:
        """The parent object of a fold, seen from module ``m``, and the guard
        it needs (a module call toggled off has no object)."""
        if isinstance(parent, Local):
            return tr.expr(parent.obj, ctx), None
        if isinstance(parent, Out):
            sym = tr.syms.get(f"module.{parent.call}")
            child = m.children.get(parent.call)
            if sym is None or sym.kind != COMPONENT or child is None:
                return M.Todo(f"module.{parent.call}", f"module.{parent.call} is not in the program"), None
            obj: M.Expr = sym.expr
            for attr in self._out_attrs(child, parent.inner):
                obj = M.Attr(obj, attr)
            guard = M.Op("is not", sym.expr, M.Lit(None)) if sym.mode == "toggle" else None
            return obj, guard
        info = self.modules.get(id(m))
        if info is None or parent.name not in info.parent_params:
            return M.Todo(f"var.{parent.name}", f"var.{parent.name}: no parent parameter"), None
        return M.Name(info.parent_params[parent.name]), None

    def _out_attrs(self, m: Module, inner: Local | Out) -> list[str]:
        """The attribute chain from a component to the resource an output names."""
        info = self.modules[id(m)]
        if isinstance(inner, Local):
            return [info.res_attrs[inner.address]]
        return [info.call_attrs[inner.call]] + self._out_attrs(m.children[inner.call], inner.inner)

    def _var_inner(self, child: Module, var: str, call: ModuleCall) -> Local | Out | Var | None:
        """How a call gives the parent behind a module variable."""
        for t in self.t._decided.values():
            stack = [t.parent]
            while stack:
                q = stack.pop()
                if isinstance(q, Var):
                    for _cm, c, inner in q.calls:
                        if c is call and q.name == var:
                            return inner
                        stack.append(inner)
        return None

    def _instance_ctx(self, block: Resource | ModuleCall, scope: Scope) -> Ctx:
        inst = self._call_scope(scope, block)
        ctx = Ctx(inst)
        if block.count is not None and not _toggle_or_one(block.count):
            ctx.count_index = M.Name("index")
        if block.for_each is not None:
            ctx.each_key = M.Name("key")
            ctx.each_value = M.Name("value")
            if self._for_each_is_set(block.for_each, scope):
                ctx.each_value = M.Name("key")
        return ctx

    def _for_each_is_set(self, for_each: A.Expr, scope: Scope) -> bool:
        try:
            coll = self.ev.eval(for_each, scope.with_instance(), {}, _Trace())
        except EvalError:
            return False
        return isinstance(coll, TfSet)

    def _iterable(self, for_each: A.Expr, scope: Scope, tr: Translator, ctx: Ctx) -> tuple[list[str], M.Expr]:
        """The loop variables and iterable of a for_each."""
        try:
            coll = self.ev.eval(for_each, scope.with_instance(), {}, _Trace())
        except EvalError:
            coll = None
        source = tr.expr(for_each, Ctx(scope.with_instance()))
        if isinstance(coll, TfSet):
            return ["key"], source
        if isinstance(coll, dict):
            return ["key", "value"], M.Call(M.Attr(source, "items"))
        tr.uses.add("_tf")
        return ["key", "value"], M.Call(M.Attr(M.Name("_tf"), "each"), [source])

    def _key_expr(self, count: A.Expr | None, for_each: A.Expr | None, scope: Scope, tr: Translator,
                  ctx: Ctx) -> M.Expr:
        """An instance's address key: the index, or the for_each key as is when
        every key is literal and fits 01's charset, else ``_tf.key`` (slug, and
        a digest when slugs collide: then it needs the whole collection)."""
        if count is not None:
            return M.Call(M.Name("str"), [M.Name("index")])
        assert for_each is not None
        res = self.ev.evaluate(for_each, scope.with_instance())
        keys = None
        try:
            inst = for_each_items(res.value)
            if isinstance(inst, dict):
                keys = list(inst)
        except EvalError:
            pass
        tr.uses.add("_tf")
        if res.status == KNOWN and keys is not None:
            if all(key_valid(k) for k in keys):
                return M.Name("key")
            slugs = slug_keys(keys)
            if all(s == k or s == _simple_slug(k) for k, s in slugs.items()):
                return M.Call(M.Attr(M.Name("_tf"), "key"), [M.Name("key")])
        return M.Call(M.Attr(M.Name("_tf"), "key"), [M.Name("key"), tr.expr(for_each, Ctx(scope.with_instance()))])

    def _instances_stmt(self, target: M.Expr, call: M.Expr, count: A.Expr | None, for_each: A.Expr | None,
                        scope: Scope, tr: Translator, comments: list[str]) -> M.Stmt:
        mode = _mode(count, for_each)
        if mode == "single":
            return M.Assign(target, call, comments)
        if mode == "toggle":
            assert count is not None
            cond = _toggle_condition(count)
            if cond is None:  # count = 1
                return M.Assign(target, call, comments)
            test = tr.expr(cond[0], Ctx(scope))
            if cond[1]:
                test = M.Unary("not", test)
            return M.Assign(target, M.Cond(test, call, M.Lit(None)), comments)
        if mode == "count":
            assert count is not None
            n = tr.expr(count, Ctx(scope.with_instance()))
            return M.Assign(target, M.Comp(call, ["index"], M.Call(M.Name("range"), [n])), comments)
        assert for_each is not None
        names, iterable = self._iterable(for_each, scope, tr, Ctx(scope))
        return M.Assign(target, M.Comp(call, names, iterable, None, M.Name("key")), comments)

    def _arguments(self, body: A.Body, tf_type: str, shape: TypeShape | None, ctx: Ctx, tr: Translator,
                   m: Module, address: str, top: bool, path: list[str] | None = None,
                   dict_keys: bool = False) -> tuple[list[tuple[str, M.Expr]], list[str]]:
        """A resource body (or a nested block's) as keyword arguments (or dict
        entries with ``dict_keys``), with the TODO comments it needs."""
        path = path or []
        kwargs: list[tuple[str, M.Expr]] = []
        comments: list[str] = []
        for name, a in body.attributes.items():
            p = path + [name]
            if shape is not None and not shape.has(p):
                text = _one_line(self.source_text(m, a.rng))
                comments.append(f"{TODO_TAG}: {text}: not an argument of {tf_type} ({shape.source})")
                self.human("todo_attribute", f"{'.'.join(p)}: not an argument of {tf_type} in {shape.source}: "
                           "left out", a.rng, address)
                continue
            if shape is not None and (name in shape.read_only) and not path:
                comments.append(f"{TODO_TAG}: {name} is computed only (read-only): left out")
                continue
            value = tr.expr(a.expr, ctx)
            if isinstance(value, M.Todo):
                comments.append(f"{TODO_TAG}: {'.'.join(p)}: {value.reason}")
                self.human("todo_expression", f"{'.'.join(p)}: {value.reason}", a.rng, address)
            else:
                value = self._coerce(value, a.expr, shape.value_type(p) if shape else None, tr, ctx)
            key = shape.py_name(p) if shape is not None and not path else name
            kwargs.append((key, value))
        groups: dict[str, list[M.Expr]] = {}
        order: list[str] = []
        for b in body.blocks:
            if top and b.type in ("timeouts",):
                continue
            if b.type == "dynamic" and b.labels:
                bname = b.labels[0]
                item = self._dynamic(b, tf_type, shape, ctx, tr, m, address, path + [bname], comments)
            else:
                bname = b.type
                if shape is not None and not shape.has(path + [bname]):
                    comments.append(f"{TODO_TAG}: block {bname}: not a block of {tf_type} ({shape.source})")
                    self.human("todo_attribute", f"{'.'.join(path + [bname])}: not a block of {tf_type}: left out",
                               b.rng, address)
                    continue
                inner, inner_comments = self._arguments(b.body, tf_type, shape, ctx, tr, m, address, False,
                                                        path + [bname], dict_keys=True)
                comments += inner_comments
                item = M.DictE([(M.Lit(k), v) for k, v in inner])
                if b.labels:
                    item = M.DictE([(M.Lit(b.labels[0]), item)])
            if bname not in groups:
                groups[bname] = []
                order.append(bname)
            groups[bname].append(item)
        for bname in order:
            items = groups[bname]
            is_list = shape.block_is_list(path + [bname]) if shape is not None else True
            if not is_list:
                if len(items) == 1 and not isinstance(items[0], M.Spread):
                    value: M.Expr = items[0]
                else:
                    value = M.Todo(bname, "a single block given several times")
                    comments.append(f"{TODO_TAG}: block {bname}: one block expected")
            elif len(items) == 1 and isinstance(items[0], M.Spread):
                value = items[0].value
            else:
                value = M.ListE(items)
            key = shape.py_name(path + [bname]) if shape is not None and not path else bname
            kwargs.append((key, value))
        if dict_keys:
            return kwargs, comments
        positional_ok = [(k, v) for k, v in kwargs if k.isidentifier() and k not in RESOURCE_PARAMS
                         and not _is_keyword(k)]
        others = [(k, v) for k, v in kwargs if (k, v) not in positional_ok]
        if others:
            positional_ok.insert(0, ("args", M.DictE([(M.Lit(k), v) for k, v in others])))
        return positional_ok, comments

    def _dynamic(self, b: A.Block, tf_type: str, shape: TypeShape | None, ctx: Ctx, tr: Translator, m: Module,
                 address: str, path: list[str], comments: list[str]) -> M.Expr:
        content = b.body.blocks_of("content")
        fe = b.body.attributes.get("for_each")
        if not content or fe is None:
            return M.Todo(path[-1], "dynamic block without for_each or content")
        it = dynamic_iterator(b)
        it_name = next(iter(it))
        if tr.unknown(fe.expr, ctx):
            comments.append(f"{TODO_TAG}: dynamic {path[-1]}: for_each known only at apply")
            return M.Spread(M.Todo(self.source_text(m, b.rng), "dynamic block over values known only at apply"))
        coll = tr.expr(fe.expr, ctx)
        kname, vname = f"{identifier(it_name)}_key", f"{identifier(it_name)}_value"
        inner = ctx.bind({it_name: (IterRef(kname, vname), it[it_name])})
        args, inner_comments = self._arguments(content[0].body, tf_type, shape, inner, tr, m, address, False, path,
                                               dict_keys=True)
        comments += inner_comments
        tr.uses.add("_tf")
        elt = M.DictE([(M.Lit(k), v) for k, v in args])
        return M.Spread(M.Comp(elt, [kname, vname], M.Call(M.Attr(M.Name("_tf"), "items"), [coll])))

    def _coerce(self, value: M.Expr, expr: A.Expr, target: str | None, tr: Translator, ctx: Ctx) -> M.Expr:
        """Terraform converts a value to the argument's type (a string "3600"
        into a number argument): literals are converted here, other values at
        synth by a ``_tf`` helper."""
        if target not in ("number", "integer", "boolean", "string"):
            return value
        source = tr.static_type(expr, ctx)
        want = {"number": "number", "integer": "number", "boolean": "bool", "string": "string"}[target]
        if source is None or source == want or tr.unknown(expr, ctx):
            return value
        if isinstance(value, M.Lit) and value.value is not None:
            try:
                from .values import to_bool, to_number, to_string

                conv = {"number": to_number, "bool": to_bool, "string": to_string}[want](value.value)
                return M.Lit(conv)
            except EvalError:
                return value
        tr.uses.add("_tf")
        helper = {"number": "tonumber", "bool": "tobool", "string": "tostring"}[want]
        return M.Call(M.Attr(M.Name("_tf"), helper), [value])

    def _options(self, r: Resource, m: Module, ctx: Ctx, syms: dict[str, Sym], tr: Translator, f: M.SourceFile,
                 component: bool, comments: list[str], address: str, kind: str, native: Target | None = None,
                 shape: TypeShape | None = None) -> M.Expr | None:
        opts: list[tuple[str, M.Expr]] = []
        if component:
            opts.append(("parent", M.Name("self")))
        if r.provider is not None:
            prov = self._provider_expr(str(r.provider), m, component, kind)
            if prov is None:
                comments.append(f"{TODO_TAG}: provider = {r.provider}: no such provider configuration")
            elif prov is not _DEFAULT:
                opts.append(("provider", prov))
        deps = self._depends_on(r.depends_on, syms, tr, ctx, comments)
        if deps is not None:
            opts.append(("depends_on", deps))
        if r.lifecycle is not None:
            opts += self._lifecycle(r, m, ctx, tr, comments, address, native, shape)
        for b in r.config.blocks:
            if b.type == "timeouts":
                values = []
                for k, a in b.body.attributes.items():
                    status, value = tr.status(a.expr, ctx)
                    if k in ("create", "update", "delete") and status == KNOWN and isinstance(value, str):
                        values.append((k, M.Lit(value)))
                    else:
                        comments.append(f"{TODO_TAG}: timeouts.{k} is not converted")
                if values:
                    f.imports.add(("buldoz", "CustomTimeouts"))
                    opts.append(("custom_timeouts", M.Call(M.Name("CustomTimeouts"), [], values)))
        imp = self._import_of(r, m, ctx, tr)
        if imp is not None and native is not None:
            imp = self._native_import(imp, native, shape, comments)
        if imp is not None:
            f.imports.add(("buldoz", "Adopt"))
            opts.append(("import_", M.Call(M.Name("Adopt"), [imp])))
        for p in r.provisioners:
            kind = p.labels[0] if p.labels else "?"
            comments.append(f"{TODO_TAG}: provisioner \"{kind}\" (bdz.Command, build step C9):")
            comments.extend("  " + line for line in self.source_text(m, p.rng).splitlines())
        if r.connection is not None:
            comments.append(f"{TODO_TAG}: connection block is not converted")
        if not opts:
            return None
        f.imports.add(("buldoz", "ResourceOptions"))
        return M.Call(M.Name("ResourceOptions"), [], opts)

    def _import_of(self, r: Resource, m: Module, ctx: Ctx, tr: Translator) -> M.Expr | None:
        for b in m.imports:
            to = b.body.attributes.get("to")
            ident = b.body.attributes.get("id")
            if to is None or ident is None or not isinstance(to.expr, A.ScopeTraversal):
                continue
            if to.expr.text() == r.address:
                return tr.expr(ident.expr, ctx)
        return None

    def _native_import(self, imp: M.Expr, t: Target, shape: TypeShape | None, comments: list[str]) -> M.Expr | None:
        """An ``import`` block's id as the native identifier (the tfmap's
        ``import`` rule: the id template parsed back into attributes)."""
        rule = (t.entry or {}).get("import") or {}
        identifier = rule.get("identifier") or {}
        template = rule.get("id", "$id")
        if not isinstance(imp, M.Lit) or not isinstance(imp.value, str) or not isinstance(template, str):
            comments.append(f"{TODO_TAG}: import id: only a literal id is parsed by the tfmap's import rule")
            return None
        values = _parse_template(template, imp.value)
        if values is None:
            comments.append(f"{TODO_TAG}: import id {imp.value!r} does not match {template!r}")
            return None
        out: list[tuple[M.Expr, M.Expr]] = []
        for prop, tmpl in identifier.items():
            parts = _template_parts(str(tmpl))
            if not all(k == "text" or (k == "tf" and v in values) for k, v in parts):
                comments.append(f"{TODO_TAG}: import: {prop} = {tmpl!r} needs the state (bdz import terraform)")
                return None
            out.append((M.Lit(prop), M.Lit("".join(v if k == "text" else values[v] for k, v in parts))))
        if len(out) == 1:
            return out[0][1]
        return M.DictE(out)  # type: ignore[arg-type]

    def _lifecycle(self, r: Resource, m: Module, ctx: Ctx, tr: Translator, comments: list[str],
                   address: str, native: Target | None = None, shape: TypeShape | None = None) -> list[tuple[str, M.Expr]]:
        assert r.lifecycle is not None
        out: list[tuple[str, M.Expr]] = []
        attrs = r.lifecycle.body.attributes
        pd = attrs.get("prevent_destroy")
        if pd is not None:
            status, value = tr.status(pd.expr, ctx)
            if value is True:
                out.append(("protect", M.Lit(True)))
        ic = attrs.get("ignore_changes")
        if ic is not None:
            if isinstance(ic.expr, A.ScopeTraversal) and ic.expr.root == "all" and not ic.expr.steps:
                comments.append(f"{TODO_TAG}: ignore_changes = all is not converted")
                self.human("todo_lifecycle", f"{address}: ignore_changes = all is not converted", ic.rng, address)
            else:
                paths = []
                for item in (ic.expr.items if isinstance(ic.expr, A.TupleCons) else [ic.expr]):
                    text = _path_text(item)
                    if text is not None and native is not None:
                        text = _native_path_text(text, native, shape)
                    if text is None:
                        comments.append(f"{TODO_TAG}: ignore_changes entry {self.source_text(m, item.rng)}")
                    else:
                        paths.append(M.Lit(text))
                if paths:
                    out.append(("ignore_changes", M.ListE(paths)))
        cbd = attrs.get("create_before_destroy")
        if cbd is not None:
            status, value = tr.status(cbd.expr, ctx)
            if value is False:
                out.append(("delete_before_replace", M.Lit(True)))
            elif value is True:
                self.difference("create_before_destroy", "create_before_destroy = true: Buldoz creates first by "
                                "default (12 § A6); dropped", address)
        rtb = attrs.get("replace_triggered_by")
        if rtb is not None:
            comments.append(f"{TODO_TAG}: replace_triggered_by = {_one_line(self.source_text(m, rtb.expr.rng))} "
                            "(replacement_trigger)")
            self.human("todo_lifecycle", f"{address}: replace_triggered_by is not converted", rtb.rng, address)
        for b in r.lifecycle.body.blocks:
            if b.type in ("precondition", "postcondition"):
                comments.append(f"{TODO_TAG}: lifecycle {b.type} is not converted")
        return out

    def _depends_on(self, items: list[A.Expr], syms: dict[str, Sym], tr: Translator, ctx: Ctx,
                    comments: list[str]) -> M.Expr | None:
        if not items:
            return None
        out: list[M.Expr] = []
        for item in items:
            text = _traversal_text(item) or ""
            parts = text.split(".")
            key = ".".join(parts[:2]) if not text.startswith("data.") else ".".join(parts[:3])
            sym = syms.get(key)
            if sym is None or sym.kind in (TODO, FACTS) or text.startswith("data."):
                if not text.startswith("data."):
                    comments.append(f"{TODO_TAG}: depends_on {text}: not in the program")
                continue
            if sym.mode == "count":
                out.append(M.Spread(sym.expr))
            elif sym.mode == "for_each":
                out.append(M.Spread(M.Call(M.Attr(sym.expr, "values"))))
            elif sym.mode == "toggle":
                out.append(M.Spread(M.Intr("list_of", [sym.expr])))
            elif sym.kind in (RESOURCE, COMPONENT):  # a component stands for its resources (12 § B5)
                out.append(sym.expr)
        if not out:
            return None
        return M.ListE(out)

    def _provider_expr(self, ref: str, m: Module, component: bool, kind: str | None = None) -> M.Expr | None:
        """The Provider object (of ``kind``) a provider reference stands for in this module."""
        if not component:
            info = self.by_kind.get((ref, kind)) if kind else None
            info = info or self.providers.get(ref)
            if info is None:
                return None
            if info.var is None:
                return _DEFAULT if "." not in ref else None
            return M.Name(info.var)
        info_m = self.modules[id(m)]
        if (ref, kind) in info_m.alias_params:
            return M.Name(info_m.alias_params[(ref, kind)])
        if ref in info_m.aliases:
            return M.Name(info_m.aliases[ref])
        if "." not in ref:
            return _DEFAULT  # the module's default provider: inherited from the parent
        return None

    # ---------------------------------------------------------------- data sources

    def _data_target(self, r: Resource, m: Module) -> tuple[str, dict[str, Any]]:
        local = r.provider.name if r.provider else r.implied_provider
        if r.type == "terraform_remote_state" and local == "terraform":
            return "remote_state", {}
        entry = self.c.registries.data_source(m.provider_source(local), r.type)
        if entry is None:
            return "lookup", {}
        t = entry["target"]
        if "backend" in t:
            return "backend", t
        if "by" in t:
            return "get", t
        if "mechanism" in t:
            return "mechanism", t
        return "lookup", t

    def _data_sym(self, r: Resource, m: Module, scope: Scope, names: Names, prev: Sym | None = None) -> Sym:
        rung, target = self._data_target(r, m)
        mode = _mode(r.count, r.for_each)
        if rung == "mechanism" and target.get("mechanism") == "policy_document":
            if prev is not None and prev.kind == POLICY:
                return prev
            if self._instances_status(r.count, r.for_each, scope) == UNKNOWN:
                return Sym(M.Lit(None), TODO, mode, todo=f"{r.address}: count/for_each known only at apply")
            local = r.provider.name if r.provider else r.implied_provider
            legacy = legacy_sid(self.config.lock_versions.get(m.provider_source(local)))
            return Sym(M.Name(names.add(r.name, "policy")), POLICY, mode,
                       json_kwargs=[("empty_sid", M.Lit(True))] if legacy else [])
        if rung == "backend":
            facts: dict[str, M.Expr] = {}
            account, region = self._provider_facts(r, m)
            for attr, fact in target["backend"].items():
                if fact == "account" and account is not None:
                    facts[attr] = account
                elif fact == "region" and region is not None:
                    facts[attr] = region
            return Sym(M.Lit(None), FACTS, mode, facts=facts)
        if rung == "remote_state":
            why = f"{r.address}: terraform_remote_state is converted with build step C9 (◆4)"
        elif rung == "get":
            why = f"{r.address}: Type.get reads are converted with build step C9"
        elif rung == "mechanism":
            why = f"{r.address}: the {target.get('mechanism')} mechanism comes with build step C9"
        else:
            why = f"{r.address}: provider lookups are not built yet (06 lookup; build step C9)"
        return Sym(M.Lit(None), TODO, mode, todo=why)

    def _provider_facts(self, r: Resource, m: Module) -> tuple[M.Expr | None, M.Expr | None]:
        """The account and region of a data source's backend, as expressions."""
        ref = str(r.provider) if r.provider else r.implied_provider

        def of(provider: M.Expr) -> tuple[M.Expr, M.Expr]:
            cfg = M.Attr(provider, "config")
            return M.Index(cfg, M.Lit("account")), M.Call(M.Attr(cfg, "get"), [M.Lit("region")])

        if m is self.config.root:
            info = self.providers.get(ref)
            if info is None:
                return None, None
            if info.var is None:
                return info.account, info.region
            account, region = of(M.Name(info.var))
            return info.account or account, info.region or region
        info_m = self.modules[id(m)]
        if ref in info_m.aliases:
            return of(M.Name(info_m.aliases[ref]))
        if "." in ref:
            return None, None
        return of(_inherited_provider(not info_m.conventions, self._kind_for(m, ref)))

    def _data(self, r: Resource, m: Module, scope: Scope, syms: dict[str, Sym], tr: Translator) -> list[M.Stmt]:
        sym = syms[r.address]
        head = f"{r.rng.file}:{r.rng.line} {r.address}"
        if sym.kind == FACTS:
            facts = ", ".join(sorted(sym.facts))
            return [M.Comment([f"{head}: the backend's facts ({facts or 'none referenced'}), read where used"])]
        address = _mod(m) + r.address
        if sym.kind == POLICY:
            writer = PolicyWriter(tr, legacy=bool(sym.json_kwargs))
            try:
                doc = writer.document(r.config, self._instance_ctx(r, scope))
            except NotConverted as exc:  # the whole document: references to it stay TODOs
                sym.kind, sym.todo = TODO, f"{r.address}: {exc.reason}"
                self.human("todo_data_source", f"{address}: policy document not converted: {exc.reason}", r.rng,
                           address)
                return [M.Comment([head, f"{TODO_TAG}: {sym.todo}"] + _commented(self.source_text(m, r.rng)))]
            comments = [head] + self._carried_comments(m, r.rng)
            return [self._instances_stmt(sym.expr, doc, r.count, r.for_each, scope, tr, comments)]
        if self._data_target(r, m)[0] in ("get", "mechanism"):  # lookups and remote state: listed by classify
            self.human("todo_data_source", f"{address}: {(sym.todo or '').split(': ', 1)[-1]}", r.rng, address)
        return [M.Comment([head, f"{TODO_TAG}: {sym.todo}"] + _commented(self.source_text(m, r.rng)))]

    # ---------------------------------------------------------------- module calls

    def _call_sym(self, call: ModuleCall, m: Module, ident: str, component: bool) -> Sym:
        expr: M.Expr = M.Attr(M.Name("self"), ident) if component else M.Name(ident)
        mode = _mode(call.count, call.for_each)
        child = m.children.get(call.name)
        if child is None:
            return Sym(expr, TODO, mode, todo=f"module.{call.name}: {call.kind} modules are converted with build "
                       "step C8")
        info = self.modules[id(child)]
        return Sym(expr, COMPONENT, mode, outputs=dict(info.outputs))

    def _module_call(self, call: ModuleCall, m: Module, scope: Scope, syms: dict[str, Sym], tr: Translator,
                     f: M.SourceFile, component: bool) -> list[M.Stmt]:
        sym = syms[f"module.{call.name}"]
        address = f"{_mod(m)}module.{call.name}"
        comments = [f"{call.rng.file}:{call.rng.line} module \"{call.name}\""] + self._carried_comments(m, call.rng)
        if sym.kind == TODO:
            comments.append(f"{TODO_TAG}: {sym.todo}")
            self.human("todo_module", f"{address}: {call.kind} module {call.source}: converted with build step C8; "
                       "its resources are not in the program", call.rng, address)
            return [M.Comment(comments + _commented(self.source_text(m, call.rng)))]
        child = m.children[call.name]
        info = self.modules[id(child)]
        f.imports.add((info.import_path, info.name))
        if info.conventions:
            f.imports.add((info.import_path, info.name))
        ctx = self._instance_ctx(call, scope)
        kwargs: list[tuple[str, M.Expr]] = []
        for vname, attr in call.inputs.items():
            if vname not in info.params:
                comments.append(f"{TODO_TAG}: {vname}: the module has no variable {vname!r}")
                continue
            value = tr.expr(attr.expr, ctx)
            if isinstance(value, M.Todo):
                comments.append(f"{TODO_TAG}: {vname}: {value.reason}")
                self.human("todo_expression", f"{address}: {vname}: {value.reason}", attr.rng, address)
            else:
                var = child.variables[vname]
                value = self._coerce(value, attr.expr, _json_kind(var.type), tr, ctx)
            kwargs.append((info.params[vname], value))
        for vname, var in child.variables.items():
            if vname not in call.inputs and var.default is None:
                comments.append(f"{TODO_TAG}: variable {vname} of the module has no value")
        for vname, param in info.parent_params.items():  # the parents of folds behind module variables
            inner = self._var_inner(child, vname, call)
            if inner is None:
                comments.append(f"{TODO_TAG}: {param}: the parent behind var.{vname} is not found")
                kwargs.append((param, M.Lit(None)))
                continue
            obj, _guard = self._parent_obj(inner, m, ctx, tr)
            kwargs.append((param, obj if not isinstance(obj, M.Todo) else M.Lit(None)))
        opts: list[tuple[str, M.Expr]] = []
        default_providers: list[M.Expr] = []
        child_kinds = self._ref_kinds(child)
        for key, value in call.providers.items():
            target = _traversal_text(value)
            kinds: list[str | None] = list(child_kinds.get(key) or [None])
            for kind in kinds:
                prov = self._provider_expr(target or "", m, component, kind) if target else None
                if prov is None:
                    comments.append(f"{TODO_TAG}: providers {key} = {target}: no such provider configuration")
                    break
                if prov is _DEFAULT:
                    if not component:
                        tr.uses.add("default_provider")
                    local = target.split(".")[0]  # type: ignore[union-attr]
                    prov = _inherited_provider(component, kind or self._kind_for(m, local))
                if key in info.aliases:
                    param = info.alias_params.get((key, kind)) or info.aliases[key]
                    kwargs.append((param, prov))
                elif "." not in key:
                    default_providers.append(prov)
                else:
                    comments.append(f"{TODO_TAG}: providers {key}: the module declares no configuration alias {key}")
                    break
        for (alias, _kind), param in info.alias_params.items():
            if alias not in call.providers:
                comments.append(f"{TODO_TAG}: provider {alias} of the module is not passed")
                kwargs.append((param, M.Lit(None)))
        if info.conventions:
            call_expr: M.Expr = M.Call(M.Name(info.name), [], kwargs)
            return [self._instances_stmt(sym.expr, call_expr, call.count, call.for_each, scope, tr, comments)]
        if component:
            opts.append(("parent", M.Name("self")))
        if default_providers:
            opts.append(("providers", M.ListE(default_providers)))
        deps = self._depends_on(call.depends_on, syms, tr, ctx, comments)
        if deps is not None:
            opts.append(("depends_on", deps))
        call_kwargs = list(kwargs)
        if sym.mode in ("count", "for_each"):
            call_kwargs.insert(0, ("key", self._key_expr(call.count, call.for_each, scope, tr, ctx)))
        if opts:
            f.imports.add(("buldoz", "ResourceOptions"))
            call_kwargs.append(("opts", M.Call(M.Name("ResourceOptions"), [], opts)))
        call_expr = M.Call(M.Name(info.name), [M.Lit(address_name(call.name))], call_kwargs)
        return [self._instances_stmt(sym.expr, call_expr, call.count, call.for_each, scope, tr, comments)]

    # ---------------------------------------------------------------- local module files

    def _module_file(self, info: ModuleInfo) -> M.SourceFile:
        m = info.module
        scope = self._generic_scope(m)
        f = M.SourceFile(info.file, f"Terraform module {m.rel}, converted by bdz convert.", [])
        names = Names(_reserved_root(self.modules.values()) | self._namespaces() | set(info.params.values()) |
                      set(info.aliases.values()) | {"self", "resource_name", "opts", "key"})
        syms: dict[str, Sym] = {}
        for vname, param in info.params.items():
            syms[f"var.{vname}"] = Sym(M.Name(param))
        tr = self._translator(m, syms, f, root=False)
        params: list[M.Param] = []
        mutable: list[M.Stmt] = []  # a list or map default: None in the signature, the value set in the body
        for vname, var in m.variables.items():
            default = None
            if var.default is not None:
                value = tr.ev._quiet(var.default, scope)
                if not isinstance(value, Unknown):
                    try:
                        default = value_to_model(_plain(value))
                    except ValueError:
                        default = None
                if isinstance(default, (M.ListE, M.DictE)):
                    name = M.Name(info.params[vname])
                    mutable.append(M.If(M.Op("is", name, M.Lit(None)), [M.Assign(name, default)]))
                    default = None
                if default is None:
                    default = M.Lit(None)
            params.append(M.Param(info.params[vname], default))
        for param in info.alias_params.values():
            params.append(M.Param(param))
        for param in info.parent_params.values():
            params.append(M.Param(param, M.Lit(None)))
        for p in m.provider_configs:
            self.human("todo_provider", f"{m.rel}: provider {p.name} configured inside a module is not converted "
                       "(configure it in the root and pass it)", p.rng)
        body: list[M.Stmt] = []
        validations: list[M.Stmt] = []
        for var in m.variables.values():
            validations += self._validations(var, tr, Ctx(scope))
        if info.conventions:
            decls = self._declarations(m, scope, names, syms, tr, f, component=False)
            ret_kwargs = []
            for oname, attr in info.outputs.items():
                out = m.outputs[oname]
                value = tr.expr(out.expr, Ctx(scope)) if out.expr is not None else M.Lit(None)
                if isinstance(value, M.Todo):
                    self.human("todo_expression", f"{m.rel}: output {oname}: {value.reason}", out.rng)
                ret_kwargs.append((attr, value))
            body = mutable + validations + _strip_leading_blank(decls)
            body += [M.Blank(), M.Return(M.Call(M.Name(info.result), [], ret_kwargs))]
            f.body = [M.DataclassDef(info.result, f"The outputs of Terraform module {m.rel}.",
                                     list(info.outputs.values())),
                      M.FuncDef(info.name, f"Terraform module {m.rel} (locals and outputs only): its outputs.",
                                params, body, info.result)]
            self._uses(tr, f)
            return f
        f.imports.add(("buldoz", "ComponentResource"))
        f.imports.add(("buldoz", "ResourceOptions"))
        if info.keyed:
            params.append(M.Param("key", M.Lit(None), "str | None"))
        params.append(M.Param("opts", M.Lit(None), "ResourceOptions | None"))
        component_type = f"modules:{info.name}"
        init = M.ExprStmt(M.Call(M.Attr(M.Call(M.Name("super")), "__init__"),
                                 [M.Lit(component_type), M.Name("resource_name"), M.Lit(None), M.Name("opts")],
                                 [("key", M.Name("key"))] if info.keyed else []))
        decls = self._declarations(m, scope, names, syms, tr, f, component=True)
        body = [init] + mutable + validations + decls
        outs: list[M.Stmt] = []
        for oname, attr in info.outputs.items():
            out = m.outputs[oname]
            if out.expr is None:
                continue
            value = tr.expr(out.expr, Ctx(scope))
            comments = [f"{out.rng.file}:{out.rng.line} output \"{oname}\""]
            if isinstance(value, M.Todo):
                comments.append(f"{TODO_TAG}: {value.reason}")
                self.human("todo_expression", f"{m.rel}: output {oname}: {value.reason}", out.rng)
            outs.append(M.Assign(M.Attr(M.Name("self"), attr), value, comments))
        if outs:
            body += [M.Blank()] + outs
        f.body = [M.ClassDef(info.name, M.Name("ComponentResource"),
                             f"Terraform module {m.rel}, converted by bdz convert.", params, body)]
        self._uses(tr, f)
        return f

    def _carried_comments(self, m: Module, rng: A.Range) -> list[str]:
        """The user's own comments inside a block (its range), carried above it."""
        f = m.files.get(rng.file)
        if f is None:
            return []
        out = []
        for c in f.comments:
            if rng.start_byte <= c.rng.start_byte < rng.end_byte:
                text = c.text.strip()
                for prefix in ("#", "//"):
                    if text.startswith(prefix):
                        text = text[len(prefix):].strip()
                if text.startswith("/*"):
                    text = text[2:].removesuffix("*/").strip()
                if text:
                    out.extend(line.strip() for line in text.splitlines())
        return out

    # ---------------------------------------------------------------- address map

    def _address_map(self) -> None:
        root = self.config.root
        env = {ref: ref for ref in self.providers}  # provider reference in a module → the root's
        self._map_module(root, self.ev.root_scope(), "", "", env, 0, {})

    @staticmethod
    def _backend(root_ref: str | None, kind: str) -> str:
        alias = root_ref.split(".", 1)[1] if root_ref and "." in root_ref else "default"
        return f"{kind}.{alias}"

    def _map_module(self, m: Module, scope: Scope, tf_prefix: str, addr_prefix: str, env: dict[str, str],
                    depth: int, var_parents: dict[str, str | None]) -> None:
        collisions = self._collisions(m)
        for r in m.resources.values():
            tf = tf_prefix + r.address
            if r.mode == "data":
                suffix = "" if r.count is None and r.for_each is None else \
                    ("[<i>]" if r.count is not None else "[<k>]")
                self.entries.append({"tf": tf + suffix, "skip": "data source"})
                continue
            local = r.provider.name if r.provider else r.implied_provider
            t = self.t.of(m, r)
            kind = t.kind if t.rung in ("native", "folded") else self.kinds.get(local, f"tf{local}")
            ref = str(r.provider) if r.provider else local
            backend = self._backend(env.get(ref), kind)
            name = address_name(r.name if r.address not in collisions else f"{r.name}-{_stem(r.type, '-')}")
            node = {"type": t.type if t.rung == "native" else f"{kind}:{r.type}", "backend": backend}
            for tf_inst, key, verbatim, count_index, each in self._expand(r.count, r.for_each, scope, depth):
                entry: dict[str, Any] = {"tf": tf + tf_inst}
                if t.rung == "folded":
                    assert t.parent is not None
                    parent = self._parent_address(t.parent, m, addr_prefix, var_parents, scope, depth,
                                                  count_index, each, key)
                    if parent is None:
                        entry["skip"] = (f"folded into its parent's {'/'.join(t.target['property'])}; the parent "
                                         "instance is not known at convert time")
                    else:
                        entry["property_of"] = {"address": parent, "path": list(t.target["property"])}
                        if "item" in t.target:
                            entry["property_of"]["item"] = t.target["item"]
                else:
                    entry["nodes"] = [{"address": addr_prefix + name + (f":{key}" if key else ""), **node}]
                if not verbatim and "skip" not in entry:
                    entry["key"] = "slug"
                self.entries.append(entry)
        for b in m.moved:
            src, dst = b.body.attributes.get("from"), b.body.attributes.get("to")
            if src is not None and dst is not None:
                s, d = _traversal_text(src.expr), _traversal_text(dst.expr)
                if s and d:
                    self.entries.append({"tf": tf_prefix + s, "moved_to": tf_prefix + d})
        for b in m.removed:
            src = b.body.attributes.get("from")
            text = _traversal_text(src.expr) if src is not None else None
            if text:
                self.entries.append({"tf": tf_prefix + text, "skip": "removed block"})
        for call in m.module_calls.values():
            child = m.children.get(call.name)
            if child is None:
                continue
            child_env = {k: v for k, v in env.items() if "." not in k}
            for key, value in call.providers.items():
                target = _traversal_text(value)
                if target and target in env:
                    child_env[key] = env[target]
            for tf_inst, key, _verbatim, count_index, each in self._call_instances(call, scope, depth):
                child_scope = self.ev.module_scope(scope, call, count_index, each)
                if child_scope is None:
                    continue
                seg = address_name(call.name) + (f":{key}" if key else "")
                parents: dict[str, str | None] = {}
                for vname in self.modules[id(child)].parent_params:
                    inner = self._var_inner(child, vname, call)
                    parents[vname] = None if inner is None else self._parent_address(
                        inner, m, addr_prefix, var_parents, scope, depth, count_index, each, key)
                self._map_module(child, child_scope, f"{tf_prefix}module.{call.name}{tf_inst}.",
                                 f"{addr_prefix}{seg}/", child_env, depth + 1, parents)

    def _parent_address(self, parent: Local | Out | Var, m: Module, addr_prefix: str,
                        var_parents: dict[str, str | None], scope: Scope, depth: int, count_index: Any, each: Any,
                        key: str) -> str | None:
        """The Buldoz address of a fold's parent instance."""
        if isinstance(parent, Var):
            return var_parents.get(parent.name)
        if isinstance(parent, Out):
            child = m.children[parent.call]
            inner = self._parent_address(parent.inner, child, "", {}, scope, depth, _missing(), None, "")
            return None if inner is None else f"{addr_prefix}{address_name(parent.call)}/{inner}"
        pr = m.resources[parent.address]
        name = address_name(pr.name if pr.address not in self._collisions(m) else f"{pr.name}-{_stem(pr.type, '-')}")
        if pr.count is None and pr.for_each is None or _toggle_or_one(pr.count):
            return addr_prefix + name
        index = parent.obj.key if isinstance(parent.obj, A.Index) else None
        steps = parent.obj.steps if isinstance(parent.obj, A.ScopeTraversal) else []
        if index is None and len(steps) == 2 and isinstance(steps[1], A.IndexStep):
            value: Any = steps[1].key
        elif index is not None:
            if _traversal_text(index) in ("each.key", "count.index") and key.startswith("<"):
                return f"{addr_prefix}{name}:{key}"  # the same pattern as the child's
            res = self.ev.evaluate(index, scope.with_instance(count_index, each, Unknown({"self"})))
            if res.status == UNKNOWN or isinstance(res.value, Unknown) or find_unknown(res.value):
                return None
            value = res.value
        else:
            return None
        want = f"[{_plain(value)}]" if pr.count is not None else f"[{_tf_key(str(value))}]"
        for tf_inst, pkey, _v, _c, _e in self._expand(pr.count, pr.for_each, scope, depth):
            if tf_inst == want:
                return f"{addr_prefix}{name}:{pkey}"
        return None

    def _instances(self, count: A.Expr | None, for_each: A.Expr | None, scope: Scope,
                   depth: int) -> list[tuple[str, str, bool]]:
        """(Terraform index suffix, address key, key verbatim) per instance."""
        return [(t, k, v) for t, k, v, _, _ in self._expand(count, for_each, scope, depth)]

    def _call_instances(self, call: ModuleCall, scope: Scope, depth: int) -> list[tuple[str, str, bool, Any, Any]]:
        return self._expand(call.count, call.for_each, scope, depth)

    def _expand(self, count: A.Expr | None, for_each: A.Expr | None, scope: Scope,
                depth: int) -> list[tuple[str, str, bool, Any, Any]]:
        if count is None and for_each is None:
            return [("", "", True, _missing(), None)]
        n = "" if depth == 0 else str(depth + 1)
        try:
            inst = self.ev.instances(count, for_each, scope.with_instance(), _Trace())
        except EvalError:
            inst = Unknown()
        if count is not None:
            toggle = _toggle_or_one(count)
            if isinstance(inst, list):
                if toggle:
                    return [(f"[{i}]", "", True, i, None) for i in inst]
                return [(f"[{i}]", str(i), True, i, None) for i in inst]
            if toggle:
                return [("[0]", "", True, 0, None)]
            return [(f"[<i{n}>]", f"<i{n}>", True, Unknown({"count.index"}, config=True), None)]
        if isinstance(inst, dict):
            slugs = slug_keys(list(inst))
            out = []
            for k, v in inst.items():
                out.append((f"[{_tf_key(k)}]", slugs[k], True, _missing(), (k, v)))
            return out
        return [(f"[<k{n}>]", f"<k{n}>", False, _missing(),
                 (Unknown({"each.key"}, config=True), Unknown({"each.value"}, config=True)))]

    def _map_doc(self) -> dict[str, Any]:
        seen: set[str] = set()
        entries = []
        for e in sorted(self.entries, key=lambda e: e["tf"]):
            if e["tf"] in seen:
                continue
            seen.add(e["tf"])
            entries.append(e)
        doc: dict[str, Any] = {"address_map_version": 1,
                               "source": {"root": self._map_root(), "sources_hash": self.config.sources_hash},
                               "stack": self.stack, "entries": entries}
        state = _state_location(self.config.root.backend)
        if state is not None:
            doc["state"] = state
        if self.map_accounts:
            doc["accounts"] = dict(sorted(self.map_accounts.items()))
        tfmaps = self.c.registries.tfmap_hashes()
        if tfmaps:
            doc["tfmaps"] = dict(sorted(tfmaps.items()))
        return doc

    def _map_root(self) -> str:
        return self.map_root

    # ---------------------------------------------------------------- buldoz.toml

    def _toml_rest(self) -> None:
        self.toml["project"] = {"name": self.project, "runtime": "python", "entry": "main.py", "stack": self.stack}
        providers = {}
        for kind, source in sorted(self.kinds_used.items()):
            if kind == "tfterraform":
                continue
            if kind in self.native_kinds and source == f"buldoz/{kind}":  # a Buldoz provider (13)
                providers[kind] = ({"source": source}, None)
                continue
            version = self.config.lock_versions.get(source)
            entry: dict[str, Any] = {"source": f"registry.opentofu.org/{source}"}
            if version:
                entry["version"] = version
            providers[kind] = (entry, None if version else
                               f"{TODO_TAG}: the exact version (no .terraform.lock.hcl entry for {source})")
            bundle = self.shapes.bundles.get(kind)
            if version and bundle is not None and bundle.version != version:
                found = self.c.registries.found.get(kind)
                via = f" ({found.via})" if found is not None else ""
                self.human("provider_version", f"[providers] {kind}: the lock file pins {source} {version}; the "
                           f"plain bundle used is {bundle.version}{via}")
        self.toml["providers"] = providers
        # [registries]: a bundle found installed is pinned by version, as the engine resolves it for
        # `bdz plan` (the package's bundle, else the cache); one given by --registries by its path
        registries: dict[str, str | dict[str, str] | None] = {}
        for kind in sorted(providers):
            path = self.plain_bundles.get(kind)
            found = self.c.registries.found.get(kind)
            if kind in self.native_kinds and self.kinds_used[kind] == f"buldoz/{kind}":
                registries[kind] = found.pin if found is not None and found.pin else \
                    {"path": str(found.path)} if found is not None else None
                continue
            if path is None:
                registries[kind] = None
                source = self.kinds_used[kind]
                version = self.config.lock_versions.get(source)
                cache = f"registries/{kind}/{version}" if version else f"registries/{kind}/<version>"
                effect = ("the engine needs it to plan (attribute shapes came from the recorded schema)"
                          if source in self.shapes.recordings else
                          "attribute types are unknown, so values stay as written (a string default for a "
                          "number attribute stays a string) and synth may refuse them")
                self.human("registry_bundle", f"[registries] {kind}: no registry bundle for {source} (not given "
                           f"with --registries, not shipped by an installed package buldoz_{kind}, not in the "
                           f"registry cache {cache}): {effect}; install the provider's bundle or pass "
                           f"--registries {kind}=<bundle>")
            elif found is not None and found.pin:
                registries[kind] = found.pin
            else:
                registries[kind] = {"path": str(path)}
        self.toml["registries"] = registries
        backend = self.config.root.backend
        if backend is not None:
            self.toml["backend"] = backend


# ---------------------------------------------------------------- helpers


# a backend instance name of the address map's accounts (tf-address-map.schema.json)
_MAP_BACKEND = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")


def _state_location(backend: A.Block | None) -> dict[str, str] | None:
    """The address map's ``state``: where bdz import terraform reads the Terraform
    state (tf-address-map.schema.json). Literal values only: a backend configured
    at `terraform init` (partial configuration), a cloud block or any backend other
    than s3 and local leaves the field out, and the user passes --state."""
    if backend is None:
        return {"backend": "local"}  # Terraform's default backend
    if backend.type != "backend" or not backend.labels or backend.labels[0] not in ("s3", "local"):
        return None
    kind = backend.labels[0]
    attrs = dict(backend.body.attributes)
    endpoints = attrs.pop("endpoints", None)  # s3: endpoints = { s3 = "…" } (the older endpoint argument too)
    if endpoints is not None and isinstance(endpoints.expr, A.ObjectCons):
        for k, v in endpoints.expr.items:
            if (k.literal_name() or _static_string_expr(k.wrapped)) == "s3":
                attrs["endpoint"] = A.Attribute("endpoint", v, endpoints.rng)
    names = ("path", "workspace_dir") if kind == "local" else ("bucket", "key", "region", "workspace_key_prefix",
                                                                 "endpoint")
    doc = {"backend": kind}
    for name in names:
        if name in attrs:
            value = _static_string(attrs[name])
            if not value:
                return None  # not a literal: read where Terraform reads it, through --state
            doc[name] = value
    if kind == "s3" and not ("bucket" in doc and "key" in doc):
        return None
    return doc


# ComponentResource's own attributes: an output or a resource never takes these names.
_COMPONENT_ATTRS = frozenset({"register_outputs", "address_prefix", "resources"})


class _Default(M.Expr):
    """The module's default provider: nothing to pass (inherited)."""


_DEFAULT = _Default()


def _inherited_provider(component: bool, kind: str) -> M.Expr:
    """The provider of ``kind`` a module's resources get when they name none
    (12 § B5): inside a component, the one passed down to it, else the
    program's default."""
    if component:
        return M.Call(M.Attr(M.Name("self"), "provider_for"), [M.Lit(kind)])
    return M.Call(M.Name("default_provider"), [M.Lit(kind)])


def _missing() -> Any:
    from .evaluate import _MISSING

    return _MISSING


def _mod(m: Module) -> str:
    return "" if m.rel == "." else f"[{m.rel}] "


def _pos(rng: A.Range) -> tuple[str, int]:
    return (rng.file, rng.line)


def _by_pos(items: Any) -> list[Any]:
    return sorted(items, key=lambda x: _pos(x.rng))


def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _commented(text: str) -> list[str]:
    lines = text.splitlines()
    if not lines:
        return []
    # dedent continuation lines by the block's own indentation
    indents = [len(line) - len(line.lstrip()) for line in lines[1:] if line.strip()]
    cut = min(indents) - 2 if indents and min(indents) >= 2 else 0
    out = ["  " + lines[0]]
    out += ["  " + (line[cut:] if len(line) >= cut else line.lstrip()) for line in lines[1:]]
    return out


def _strip_leading_blank(stmts: list[M.Stmt]) -> list[M.Stmt]:
    while stmts and isinstance(stmts[0], M.Blank):
        stmts = stmts[1:]
    return stmts


def _plain(v: Any) -> Any:
    """A convert-time value as plain Python (sets as lists, whole numbers as int)."""
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    from fractions import Fraction

    if isinstance(v, Fraction):
        return v.numerator if v.denominator == 1 else float(v)
    return v


def _integral(e: M.Expr | None) -> bool:
    if e is None:
        return True
    from fractions import Fraction

    v = getattr(e, "value", None)
    return isinstance(v, int) or (isinstance(v, Fraction) and v.denominator == 1)


def _var_kind(t: A.Expr | None) -> str:
    if t is None:
        return "any"
    if isinstance(t, A.ScopeTraversal) and not t.steps:
        return {"string": "string", "number": "number", "bool": "bool"}.get(t.root, "any")
    return "object"


def _json_kind(t: A.Expr | None) -> str | None:
    kind = _var_kind(t)
    return {"string": "string", "number": "number", "bool": "boolean"}.get(kind)


def _declares_resources(m: Module, seen: set[int] | None = None) -> bool:
    seen = seen or set()
    if id(m) in seen:
        return False
    seen.add(id(m))
    if any(r.mode == "managed" for r in m.resources.values()):
        return True
    if any(c.kind != "local" for c in m.module_calls.values()):
        return True
    return any(_declares_resources(child, seen) for child in m.children.values())


def _configuration_aliases(m: Module) -> list[str]:
    out: list[str] = []
    for f in m.files.values():
        for b in f.body.blocks_of("terraform"):
            for rp in b.body.blocks_of("required_providers"):
                for attr in rp.body.attributes.values():
                    if not isinstance(attr.expr, A.ObjectCons):
                        continue
                    for key, value in attr.expr.items:
                        if key.literal_name() == "configuration_aliases" and isinstance(value, A.TupleCons):
                            for item in value.items:
                                text = _traversal_text(item)
                                if text and text not in out:
                                    out.append(text)
    return out


def _explicit_default_refs(m: Module) -> set[str]:
    """Unaliased providers the root names explicitly (a resource's
    ``provider = aws``, a module call's ``providers``): they need a Python
    object."""
    out: set[str] = set()
    for r in m.resources.values():
        if r.provider is not None and r.provider.alias is None:
            out.add(r.provider.name)
    for call in m.module_calls.values():
        for value in call.providers.values():
            text = _traversal_text(value)
            if text and "." not in text:
                out.add(text)
    return out


def _role_arn(p: ProviderConfig) -> A.Attribute | None:
    for b in p.config.blocks:
        if b.type == "assume_role":
            return b.body.attributes.get("role_arn")
    return None


def _traversal_text(e: A.Expr) -> str | None:
    if isinstance(e, A.ScopeTraversal) and all(isinstance(s, A.Attr) for s in e.steps):
        return e.text()
    return None


def _path_text(e: A.Expr) -> str | None:
    """An ignore_changes entry as a dotted path (``tags``, ``tags["x"]`` → ``tags.x``)."""
    if isinstance(e, A.ScopeTraversal):
        parts = [e.root] + [s.name if isinstance(s, A.Attr) else str(s.key) for s in e.steps]
        return ".".join(parts)
    if isinstance(e, A.TemplateExpr) and e.is_string_literal():
        return str(e.parts[0].value)  # type: ignore[attr-defined]
    return None


def _refs_of(exprs: list[A.Expr]) -> set[str]:
    """The declarations an expression reads: var.x, local.x, module.m,
    data.t.n, t.n."""
    out: set[str] = set()
    for e in exprs:
        for node in A.walk(e):
            if not isinstance(node, A.ScopeTraversal):
                continue
            steps = [s.name for s in node.steps if isinstance(s, A.Attr)]
            if node.root in ("var", "local", "module") and steps:
                out.add(f"{node.root}.{steps[0]}")
            elif node.root == "data" and len(steps) >= 2:
                out.add(f"data.{steps[0]}.{steps[1]}")
            elif node.root not in ("count", "each", "path", "terraform", "self") and steps:
                out.add(f"{node.root}.{steps[0]}")
    return out


def _body_items(body: A.Body) -> list[tuple[A.Expr, None]]:
    out: list[tuple[A.Expr, None]] = [(a.expr, None) for a in body.attributes.values()]
    for b in body.blocks:
        out.extend(_body_items(b.body))
    return out


def _local_blocks(m: Module) -> dict[int, A.Range]:
    out: dict[int, A.Range] = {}
    for local in m.locals.values():
        f = m.files.get(local.rng.file)
        if f is None:
            continue
        for b in f.body.blocks_of("locals"):
            if b.rng.start_byte <= local.rng.start_byte < b.rng.end_byte:
                out[id(local)] = b.rng
    return out


def _name_collisions(m: Module, skip: set[str] | frozenset[str] = frozenset()) -> set[str]:
    """Resource names used by several managed resources of one module (those in ``skip`` aside)."""
    counts: dict[str, int] = {}
    for r in m.resources.values():
        if r.mode == "managed" and r.address not in skip:
            counts[r.name] = counts.get(r.name, 0) + 1
    return {n for n, c in counts.items() if c > 1}


def _stem(tf_type: str, sep: str = "_") -> str:
    """``aws_iam_role`` → ``iam_role`` (the type without its provider prefix)."""
    rest = tf_type.split("_", 1)[1] if "_" in tf_type else tf_type
    return rest.replace("_", sep)


def _mode(count: A.Expr | None, for_each: A.Expr | None) -> str:
    if count is not None:
        return "toggle" if _toggle_or_one(count) else "count"
    if for_each is not None:
        return "for_each"
    return "single"


def _toggle_or_one(count: A.Expr | None) -> bool:
    if count is None:
        return False
    e = count.expr if isinstance(count, A.Parens) else count
    if isinstance(e, A.Literal) and e.value == 1 and not isinstance(e.value, bool):
        return True
    return _is_toggle(count)


def _toggle_condition(count: A.Expr) -> tuple[A.Expr, bool] | None:
    """The condition of ``cond ? 1 : 0`` (negated for ``cond ? 0 : 1``); None for ``count = 1``."""
    e = count.expr if isinstance(count, A.Parens) else count
    if isinstance(e, A.Conditional):
        return e.cond, getattr(e.true, "value", None) == 0
    return None


def _tf_key(k: str) -> str:
    import json

    return json.dumps(k, ensure_ascii=False)


def _simple_slug(key: str) -> str:
    from .naming import slug

    return slug(key)


def _attribute(name: str, taken: set[str]) -> str:
    """An attribute name (only keywords and clashes are avoided: attributes do
    not shadow the code's own names)."""
    import keyword

    from .naming import _snake

    base = _snake(name).strip("_") or "output"
    if base[0].isdigit():
        base = "n" + base
    if keyword.iskeyword(base) or base in _COMPONENT_ATTRS:
        base += "_"
    out, n = base, 2
    while out in taken:
        out = f"{base}_{n}"
        n += 1
    taken.add(out)
    return out


def _is_keyword(name: str) -> bool:
    import keyword

    return keyword.iskeyword(name)


def _reserved_root(infos: Any) -> set[str]:
    from .naming import RESERVED

    out = set(RESERVED) | {"_tf", "buldoz"}
    for info in infos:
        out.add(info.name)
        if info.conventions:
            out.add(info.result)
    return out


def _toposort(nodes: dict[str, _Node]) -> list[_Node]:
    """Kahn's algorithm, the earliest source position first among the ready."""
    deps = {k: {d for d in n.deps if d in nodes and d != k} for k, n in nodes.items()}
    users: dict[str, set[str]] = {k: set() for k in nodes}
    for k, ds in deps.items():
        for d in ds:
            users[d].add(k)
    ready = [(nodes[k].pos, k) for k, ds in deps.items() if not ds]
    heapq.heapify(ready)
    out: list[_Node] = []
    while ready:
        _, k = heapq.heappop(ready)
        out.append(nodes[k])
        for u in sorted(users[k]):
            deps[u].discard(k)
            if not deps[u]:
                heapq.heappush(ready, (nodes[u].pos, u))
    if len(out) < len(nodes):  # a cycle: the rest in source order
        rest = sorted((n for k, n in nodes.items() if n not in out), key=lambda n: n.pos)
        out.extend(rest)
    return out


# ---------------------------------------------------------------- native helpers (C4)


class _Tree:
    """Native property values by path (``*``: a list's items), in the order
    they are first set."""

    def __init__(self) -> None:
        self.items: dict[str, Any] = {}

    def put(self, path: list[str], value: M.Expr) -> bool:
        if not path or path[0] == "*":
            return False
        head, rest = path[0], path[1:]
        if not rest:
            if isinstance(self.items.get(head), _Tree):
                return False
            self.items[head] = value
            return True
        if rest[0] == "*":
            if len(rest) == 1:  # a scalar on a list path: a one-element list (proposal)
                self._list(head).append(value)
                return True
            return False
        sub = self.items.setdefault(head, _Tree())
        return isinstance(sub, _Tree) and sub.put(rest, value)

    def _list(self, head: str) -> list[Any]:
        cur = self.items.get(head)
        if not isinstance(cur, list):
            cur = self.items[head] = []
        return cur

    def extend(self, container: list[str], item: Any) -> None:
        node = self
        for part in container[:-1]:
            sub = node.items.setdefault(part, _Tree())
            if not isinstance(sub, _Tree):
                return
            node = sub
        node._list(container[-1]).append(item)

    def model(self, shape: TypeShape | None, path: list[str]) -> M.DictE:
        return M.DictE([(M.Lit(_py_key(shape, path + [k])), _tree_value(v, shape, path + [k]))
                        for k, v in self.items.items()])

    def kwargs(self, shape: TypeShape | None, base: list[str]) -> list[tuple[str, M.Expr]]:
        return [(_py_top(shape, k) if not base else _py_key(shape, base + [k]), _tree_value(v, shape, base + [k]))
                for k, v in self.items.items()]


def _tree_value(v: Any, shape: TypeShape | None, path: list[str]) -> M.Expr:
    if isinstance(v, _Tree):
        return v.model(shape, path)
    if isinstance(v, list):
        elts = [x.model(shape, path + ["*"]) if isinstance(x, _Tree) else x for x in v]
        if len(elts) == 1 and isinstance(elts[0], M.Spread):
            return elts[0].value
        return M.ListE(elts)
    return v


def _py_top(shape: TypeShape | None, prop: str) -> str:
    """A top-level property's argument name (the bundle's ``names``, 12 § C2)."""
    from .naming import _snake

    name = shape.names.get("/" + prop) if shape is not None else None
    return property_name(name or _snake(prop))


def _py_key(shape: TypeShape | None, path: list[str]) -> str:
    """A nested property's key in the program's spelling."""
    from .naming import _snake

    name = shape.names.get("/" + "/".join(path)) if shape is not None else None
    return name or _snake(path[-1])


_TEMPLATE = re.compile(r"\$\$|\$\{([^}]*)\}|\$((?:self|tf)\.[A-Za-z_][A-Za-z0-9_]*|[A-Za-z_][A-Za-z0-9_]*)")


def _template_parts(template: str) -> list[tuple[str, str]]:
    """A tfmap template as (text | tf | self | item, value) parts (tfmap.schema templates)."""
    out: list[tuple[str, str]] = []

    def text(t: str) -> None:
        if not t:
            return
        if out and out[-1][0] == "text":
            out[-1] = ("text", out[-1][1] + t)
        else:
            out.append(("text", t))

    pos = 0
    for mt in _TEMPLATE.finditer(template):
        text(template[pos:mt.start()])
        pos = mt.end()
        if mt.group(0) == "$$":
            text("$")
            continue
        ref = (mt.group(1) or mt.group(2) or "").strip()
        if ref.startswith("self."):
            out.append(("self", ref[5:]))
        elif ref == "item":
            out.append(("item", ""))
        else:
            out.append(("tf", ref.removeprefix("tf.")))
    text(template[pos:])
    return out


def _fstr_parts(parts: list[str | M.Expr]) -> M.Expr:
    if len(parts) == 1 and not isinstance(parts[0], str):
        return parts[0]
    from .exprs import _fstr

    return _fstr(parts)


def _concat_lists(values: list[M.Expr]) -> M.Expr:
    if len(values) == 1:
        return values[0]
    items: list[M.Expr] = []
    for v in values:
        if isinstance(v, M.ListE):
            items.extend(v.items)
        else:
            items.append(M.Spread(v))
    return M.ListE(items)


def _keyword_args(kwargs: list[tuple[str, M.Expr]]) -> list[tuple[str, M.Expr]]:
    ok = [(k, v) for k, v in kwargs if k.isidentifier() and k not in RESOURCE_PARAMS and not _is_keyword(k)]
    others = [(k, v) for k, v in kwargs if (k, v) not in ok]
    if others:
        ok.insert(0, ("args", M.DictE([(M.Lit(k), v) for k, v in others])))
    return ok


def _value_map(value: M.Expr, spec: dict[str, Any]) -> M.Expr:
    """A ``value`` remap: literal values mapped here, others at synth."""
    if isinstance(value, M.Cond) and isinstance(value.then, M.Lit) and isinstance(value.orelse, M.Lit):
        return M.Cond(value.cond, _value_map(value.then, spec), _value_map(value.orelse, spec))
    if "case" in spec:
        if isinstance(value, M.Lit) and isinstance(value.value, str):
            return M.Lit(value.value.upper() if spec["case"] == "upper" else value.value.lower())
        return M.Call(M.Attr(value, spec["case"]))
    pairs = [(a, b) for a, b in spec.get("map", [])]
    if isinstance(value, M.Lit):
        for a, b in pairs:
            if a == value.value and type(a) is type(value.value):
                return M.Lit(b)
        return value
    return M.Index(M.DictE([(M.Lit(a), M.Lit(b)) for a, b in pairs]), value)


_UNITS = {"ms": ("t", 1), "s": ("t", 1000), "min": ("t", 60_000), "h": ("t", 3_600_000), "d": ("t", 86_400_000),
          "B": ("b", 1), "KB": ("b", 1000), "MB": ("b", 1000**2), "GB": ("b", 1000**3), "TB": ("b", 1000**4),
          "KiB": ("b", 1024), "MiB": ("b", 1024**2), "GiB": ("b", 1024**3), "TiB": ("b", 1024**4)}


def _unit(value: M.Expr, spec: dict[str, str]) -> M.Expr:
    """A ``unit`` conversion (one dimension): a literal converted here, else a product at synth."""
    (_, a), (_, b) = _UNITS[spec["tf"]], _UNITS[spec["native"]]
    if a == b:
        return value
    if isinstance(value, M.Lit) and isinstance(value.value, (int, float)) and not isinstance(value.value, bool):
        out = value.value * a / b
        return M.Lit(int(out) if float(out).is_integer() else out)
    return M.Op("*", value, M.Lit(a // b)) if a > b and a % b == 0 else M.Op("/", value, M.Lit(b // a if b % a == 0 else b / a))


def _method_of(shape: TypeShape | None, prop: list[str]) -> str | None:
    """The ``set_``/``add_`` method of a property (the bundle's ``methods``, 12 § A9)."""
    if shape is None:
        return None
    pointer = "/" + "/".join(prop)
    stem = shape.methods.get(pointer)
    if stem is None:
        return None
    node = shape.node(prop) or {}
    return f"{'set' if len(prop) == 1 and node.get('type') == 'object' else 'add'}_{stem}"


def _parent_desc(t: Target) -> str:
    p = t.parent
    if isinstance(p, Var):
        return f"the parent given by var.{p.name} ({t.parent_address})"
    chain = []
    while isinstance(p, Out):
        chain.append(f"module.{p.call}")
        p = p.inner
    return ".".join(chain + [t.parent_address or "?"])


def _parse_template(template: str, value: str) -> dict[str, str] | None:
    """An import id parsed back into attributes by its template (``$role:$name``)."""
    parts = _template_parts(template)
    pattern = ""
    names: list[str] = []
    for i, (kind, v) in enumerate(parts):
        if kind == "text":
            pattern += re.escape(v)
        else:
            names.append(v)
            pattern += "(.+)" if i == len(parts) - 1 else "(.+?)"
    mt = re.fullmatch(pattern, value)
    if mt is None:
        return None
    return dict(zip(names, mt.groups(), strict=True))


def _native_path_text(text: str, t: Target, shape: TypeShape | None) -> str | None:
    """An ``ignore_changes`` path in the native type's program spelling."""
    head, _, rest = text.partition(".")
    spec = ((t.entry or {}).get("attrs") or {}).get(head) or {}
    if spec.get("tags"):
        path = list(spec.get("path") or ["Tags"])
    elif "path" in spec and "*" not in spec["path"]:
        path = list(spec["path"])
    else:
        return None
    out = [_py_top(shape, path[0])] + [_py_key(shape, path[:i + 1]) for i in range(1, len(path))]
    return ".".join(out + ([rest] if rest else []))


def _reaches(nodes: dict[str, _Node], start: set[str], target: str) -> bool:
    """A dependency path from ``start`` to ``target`` among the module's nodes."""
    seen: set[str] = set()
    stack = [d for d in start if d in nodes]
    while stack:
        k = stack.pop()
        if k == target:
            return True
        if k in seen:
            continue
        seen.add(k)
        stack.extend(d for d in nodes[k].deps if d in nodes and d not in seen)
    return False


def lower(config: Config, classifier: Classifier, shapes: Shapes, kinds: dict[str, str], *, stack: str,
          project: str, root_label: str, plain_bundles: dict[str, Path], map_root: str = ".") -> Lowered:
    lowering = _Lowering(config, classifier, shapes, kinds, stack, project, root_label, plain_bundles)
    lowering.map_root = map_root
    return lowering.run()


__all__ += ["ERROR"]
