"""Classification (tf-convert § Types: the mapping and the fallback ladder):
each resource and data source → its target through the provider's tfmap,
each attribute it sets → a native path, a drop, or a ``TODO``; each function
call → its rung on the function ladder.

The result is the dry-run report's content (``report``); C2 decides and
reports, it writes no program.

Resource rungs:

- ``native``: the tfmap targets a native type (the provider picks the native
  or the Cloud Control tier per resource; same code either way);
- ``folded``: a ``property`` target whose parent the same module declares;
- ``mechanism``: a group-3 mechanism that is built (``adopt_default``,
  ``command``);
- ``fallback``: the plain path of a provider that has native types
  (``tfaws:`` for AWS): no entry, a ``plain`` entry, a parent not in the
  program, a mechanism not built, an entry unusable;
- ``plain``: the plain path of a provider no bundle maps (``tf<name>:``);
- ``todo``: nothing above applies.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from . import num
from .config import Config, Module, ModuleCall, Resource
from .evaluate import ERROR, UNKNOWN, Evaluator, Scope, _Trace, for_each_items, result_of
from .functions import FUNCTIONS, NONDETERMINISTIC
from .hcl import ast as A
from .registries import ProviderSchema, Registries, builtin_catalog
from .values import EvalError, Unknown, json_encode

__all__ = ["BUILT_MECHANISMS", "Classifier", "function_rung"]

BUILT_MECHANISMS = frozenset({"adopt_default", "command"})  # tf-convert § Group 3: built today

# Function ladder (tf-convert § Expressions, Functions)
BY_DESIGN = frozenset({"timestamp", "plantimestamp", "uuid", "bcrypt", "file", "fileset", "filebase64",
                       "base64gzip", "sensitive", "nonsensitive"})
INTERP = frozenset({"format", "join", "formatlist"})
LANGUAGE = frozenset({
    # strings
    "chomp", "endswith", "format", "formatlist", "indent", "join", "lower", "regex", "regexall", "replace",
    "split", "startswith", "strcontains", "strrev", "substr", "title", "trim", "trimprefix", "trimspace",
    "trimsuffix", "upper",
    # collections
    "alltrue", "anytrue", "chunklist", "coalesce", "coalescelist", "compact", "concat", "contains", "distinct",
    "element", "flatten", "index", "keys", "length", "lookup", "matchkeys", "merge", "one", "range", "reverse",
    "setintersection", "setproduct", "setsubtract", "setunion", "slice", "sort", "sum", "transpose", "values",
    "zipmap",
    # numbers
    "abs", "ceil", "floor", "log", "max", "min", "parseint", "pow", "signum",
    # types
    "can", "tobool", "tolist", "tomap", "tonumber", "toset", "tostring", "try",
})
META_BLOCKS_IN_CONFIG = {"timeouts"}  # provider-defined, but converted as custom_timeouts (C3)
_TEMPLATE_REF = re.compile(r"\$\{?(?:tf\.)?([A-Za-z_][A-Za-z0-9_-]*)")


def function_rung(name: str, statuses: set[str]) -> str:
    """A call's rung: language, interp, catalog, provider, cel, by_design or todo."""
    if "::" in name:
        return "provider"
    if name in BY_DESIGN:
        return "by_design"
    if name in builtin_catalog():
        return "catalog"
    if name not in FUNCTIONS and name not in ("try", "can") and name not in NONDETERMINISTIC:
        return "todo"
    if UNKNOWN not in statuses and ERROR not in statuses:
        return "language"
    if name in INTERP:
        return "interp"
    if name in LANGUAGE:
        return "cel"
    return "todo"


def _origin(rng: A.Range) -> str:
    return f"{rng.file}:{rng.line}"


@dataclass
class _Human:
    kind: str
    message: str
    origin: str | None = None
    address: str | None = None

    def to_json(self) -> dict[str, Any]:
        out = {"kind": self.kind, "message": self.message}
        if self.origin:
            out["origin"] = self.origin
        if self.address:
            out["address"] = self.address
        return out


@dataclass
class Classifier:
    config: Config
    registries: Registries
    schemas: dict[str, ProviderSchema] = field(default_factory=dict)  # provider source → schema
    kinds: dict[str, str] = field(default_factory=dict)  # provider local name → plain kind (--kind)

    def __post_init__(self) -> None:
        self.ev = Evaluator(self.config)
        self.resources: list[dict[str, Any]] = []
        self.data_sources: list[dict[str, Any]] = []
        self.modules: list[dict[str, Any]] = []
        self.variables: list[dict[str, Any]] = []
        self.providers: list[dict[str, Any]] = []
        self.blocks: dict[str, int] = {"moved": 0, "import": 0, "removed": 0, "check": 0}
        self.human: list[_Human] = []
        self.differences: dict[tuple[str, str], list[str]] = {}
        self.diagnostics: list[dict[str, Any]] = [
            {"severity": d.severity, "message": d.message, **({"origin": _origin(d.rng)} if d.rng else {})}
            for d in self.config.diagnostics]
        self.calls: list[dict[str, Any]] = []

    # ---------------------------------------------------------------- walk

    def run(self) -> None:
        root = self.ev.root_scope()
        self._variables(root)
        self._module(root, "")

    def _module(self, scope: Scope, prefix: str) -> None:
        m = scope.module
        for r in m.resources.values():
            if r.mode == "managed":
                self.resources.append(self._resource(r, scope, prefix))
            else:
                self.data_sources.append(self._data_source(r, scope, prefix))
        for p in m.provider_configs:
            self._provider(p, scope, prefix)
        for kind, blocks in (("moved", m.moved), ("import", m.imports), ("removed", m.removed),
                             ("check", m.checks)):
            self.blocks[kind] += len(blocks)
        for b in m.checks:
            self.human.append(_Human("check", f"check block {' '.join(b.labels)!r}: report only, not converted",
                                     _origin(b.rng)))
        self._functions(scope, prefix)
        for call in m.module_calls.values():
            self._module_call(call, scope, prefix)

    def _instances(self, count: A.Expr | None, for_each: A.Expr | None, scope: Scope) -> dict[str, Any]:
        """How many instances, with the status of that knowledge."""
        if count is None and for_each is None:
            return {"kind": "single"}
        trace = _Trace()
        kind = "count" if count is not None else "for_each"
        try:
            inst = self.ev.instances(count, for_each, scope.with_instance(), trace)
        except EvalError as exc:
            return {"kind": kind, "status": ERROR, "error": str(exc)}
        res = result_of(inst if not isinstance(inst, Unknown) else inst, trace.reads)
        out: dict[str, Any] = {"kind": kind, "status": res.status}
        if count is not None and _is_toggle(count):
            out["kind"] = "toggle"
        if isinstance(inst, Unknown):
            out["depends_on"] = sorted(inst.refs)
        elif isinstance(inst, list):
            out["count"] = len(inst)
        else:
            out["keys"] = list(inst)
        if trace.reads:
            out["reads"] = sorted(trace.reads)
        return out

    def _instance_scope(self, scope: Scope, r: Resource | ModuleCall) -> Scope:
        """The scope a resource's arguments are evaluated in: its loop variables
        stand for every instance (known at synth, not at convert time)."""
        count_index: Any = Unknown({"count.index"}, config=True) if r.count is not None else _missing()
        each = None
        if r.for_each is not None:
            each = (Unknown({"each.key"}, config=True), Unknown({"each.value"}, config=True))
        self_value = Unknown({"self"}) if isinstance(r, Resource) else _missing()
        return scope.with_instance(count_index, each, self_value)

    # ---------------------------------------------------------------- variables, providers

    def _variables(self, root: Scope) -> None:
        for name, var in self.config.root.variables.items():
            if name in self.config.tfvars:
                source = "tfvars"
            elif var.default is not None:
                source = "default"
            else:
                source = "none"
            entry = {"name": name, "origin": _origin(var.rng), "value": source}
            if var.sensitive:
                entry["sensitive"] = True
                self.human.append(_Human("sensitive_variable", f"variable {name!r} is sensitive: create its secret "
                                         "ref (never copied from tfvars)", _origin(var.rng)))
            elif source == "none":
                self.human.append(_Human("config_value", f"variable {name!r} has no value: set config key {name!r}",
                                         _origin(var.rng)))
            envs = sorted(env for env, values in self.config.envs.items() if name in values)
            if envs:
                entry["envs"] = envs
            self.variables.append(entry)

    def _provider(self, p: Any, scope: Scope, prefix: str) -> None:
        attrs = p.config.attributes
        entry: dict[str, Any] = {"name": p.name, "origin": _origin(p.rng)}
        if p.alias:
            entry["alias"] = p.alias
        if prefix:
            entry["module"] = prefix.rstrip(".")
        credentials = sorted({b.type for b in p.config.blocks if b.type in ("assume_role", "assume_role_with_web_identity")}
                             | ({"profile"} if "profile" in attrs else set()))
        if credentials:
            entry["credentials"] = credentials
            self.human.append(_Human("credentials", f"provider {p.name}{'.' + p.alias if p.alias else ''}: "
                                     f"{', '.join(credentials)} → a [credentials] block in buldoz.toml",
                                     _origin(p.rng)))
        static = sorted(k for k in attrs if k in ("access_key", "secret_key", "token"))
        if static:
            entry["static_credentials"] = static
            self.human.append(_Human("static_credentials", f"provider {p.name}: static keys "
                                     f"({', '.join(static)}) are refused, never copied", _origin(p.rng)))
        self.providers.append(entry)

    # ---------------------------------------------------------------- module calls

    def _module_call(self, call: ModuleCall, scope: Scope, prefix: str) -> None:
        address = f"{prefix}module.{call.name}"
        entry: dict[str, Any] = {"address": address, "origin": _origin(call.rng), "source": call.source,
                                 "kind": call.kind, "instances": self._instances(call.count, call.for_each, scope)}
        if call.version:
            entry["version"] = call.version
        self.modules.append(entry)
        if call.kind != "local":
            entry["status"] = "not converted yet (registry and git modules: build step C8)"
            return
        child = scope.module.children.get(call.name)
        entry["path"] = child.rel if child else None
        inst = entry["instances"]
        count_index: Any = _missing()
        each = None
        if call.count is not None:
            count_index = 0 if inst.get("count") else Unknown({"count.index"}, config=True)
        if call.for_each is not None:
            keys = inst.get("keys")
            if keys:
                try:
                    coll = for_each_items(self.ev.eval(call.for_each, scope.with_instance(), {}, _Trace()))
                    each = (keys[0], coll[keys[0]])
                except (EvalError, KeyError, TypeError):
                    each = None
            if each is None:
                each = (Unknown({"each.key"}, config=True), Unknown({"each.value"}, config=True))
        child_scope = self.ev.module_scope(scope, call, count_index, each)
        if child_scope is not None:
            self._module(child_scope, f"{address}.")

    # ---------------------------------------------------------------- resources

    def _provider_of(self, r: Resource, m: Module) -> tuple[str, str]:
        local = r.provider.name if r.provider else r.implied_provider
        return local, m.provider_source(local)

    def _resource(self, r: Resource, scope: Scope, prefix: str) -> dict[str, Any]:
        m = scope.module
        local, source = self._provider_of(r, m)
        address = prefix + r.address
        out: dict[str, Any] = {"address": address, "origin": _origin(r.rng), "provider": source,
                               "instances": self._instances(r.count, r.for_each, scope)}
        if r.provider and r.provider.alias:
            out["provider_alias"] = str(r.provider)
        kind = self.kinds.get(local, f"tf{local}")
        plain_target = {"type": f"{kind}:{r.type}"}
        self._schema_check(r, source, address)
        self._resource_notes(r, address)
        found = self.registries.tfmaps.get(source)
        if found is None:
            out.update(rung="plain", target=plain_target, reason=f"no registry bundle maps {source}")
            return out
        ns, tfmap = found
        entry = tfmap.types.get(r.type)
        if entry is None:
            why = tfmap.unusable.get(f"types.{r.type}")
            reason = f"tfmap entry unusable: {why}" if why else "no tfmap entry (no native equivalent known)"
            out.update(rung="fallback", target=plain_target, reason=reason)
            return out
        out["tfmap"] = entry.get("origin", "generated")
        target = entry["target"]
        inst_scope = self._instance_scope(scope, r)
        if "type" in target and "mechanism" not in target:
            out.update(rung="native", target={"type": target["type"]})
            extra = [e for e in target.get("extra", []) if _attr_set(r.config, e.get("when"))]
            if extra:
                out["target"]["extra"] = [{"suffix": e["suffix"], "type": e["type"]} for e in extra]
            out["attributes"] = self._attributes(r, entry, inst_scope, address, skip=set())
        elif "property" in target:
            parent = self._parent(r, target, m)
            if parent is None or parent.startswith("module."):
                reason = ("parent reached through a module output (followed in build step C6)" if parent
                          else "parent not in the program")
                out.update(rung="fallback", target=plain_target, reason=reason)
                return out
            folded: dict[str, Any] = {"parent": prefix + parent, "property": target["property"]}
            for key in ("method", "item", "exclusive"):
                if key in target:
                    folded[key] = target[key]
            out.update(rung="folded", target=folded)
            if target.get("exclusive"):
                self._difference("exclusive_list", f"{prefix + parent}: {'/'.join(target['property'])} becomes an "
                                 "exclusive list (items attached outside the program are detached)", address)
            skip = set(target["parent_by"]) | {ref for ref in _template_refs(target.get("item", ""))}
            out["attributes"] = self._attributes(r, entry, inst_scope, address, skip=skip)
        elif "mechanism" in target:
            mech = target["mechanism"]
            if mech in BUILT_MECHANISMS:
                out.update(rung="mechanism", target={k: v for k, v in target.items()})
            else:
                out.update(rung="fallback", target=plain_target, reason=f"mechanism {mech!r} not built yet")
        else:
            out.update(rung="fallback", target=plain_target, reason=target.get("plain", "plain"))
        return out

    def _parent(self, r: Resource, target: dict[str, Any], m: Module) -> str | None:
        """The parent's address, found through the reference ``parent_by`` names
        (``role = aws_iam_role.worker.name``); ``module.…`` when it comes through
        a module output; None when no reference names it."""
        for attr, parent_attr in target["parent_by"].items():
            a = r.config.attributes.get(attr)
            if a is None:
                continue
            for node in A.walk(a.expr):
                if not isinstance(node, A.ScopeTraversal):
                    continue
                if node.root == target["parent"] and node.steps and isinstance(node.steps[0], A.Attr):
                    rest = [s for s in node.steps[1:] if isinstance(s, A.Attr)]
                    if rest and rest[0].name == parent_attr and f"{node.root}.{node.steps[0].name}" in m.resources:
                        return f"{node.root}.{node.steps[0].name}"
                if node.root == "module" and node.steps:
                    return f"module.{node.steps[0].name}"  # type: ignore[union-attr]
        return None

    def _attributes(self, r: Resource, entry: dict[str, Any], scope: Scope, address: str,
                    skip: set[str]) -> dict[str, Any]:
        attrs = entry.get("attrs", {})
        ignore = set(entry.get("ignore", []))
        drop = entry.get("drop", {})
        state_only = set(entry.get("state_only", []))
        keys = set(attrs) | ignore | set(drop) | state_only
        out: dict[str, list[Any]] = {"mapped": [], "dropped": [], "ignored": [], "todo": []}

        def cover(path: str) -> str | None:
            parts = path.split(".")
            for i in range(len(parts), 0, -1):
                p = ".".join(parts[:i])
                if p in keys:
                    return p
            return None

        def record(key: str, path: str, expr: A.Expr | None, rng: A.Range, env: dict[str, Any]) -> None:
            if key in attrs:
                spec = attrs[key]
                item: dict[str, Any] = {"attr": path}
                if "path" in spec:
                    item["path"] = spec["path"]
                for t in ("codec", "value", "unit"):
                    if t in spec:
                        item["transform"] = t
                if spec.get("tags"):
                    item["tags"] = True
                if spec.get("autoname_prefix"):
                    item["autoname_prefix"] = True
                if "split" in spec:
                    item["split"] = spec["split"].get("tf") or spec["split"].get("type")
                if "value" in spec and "map" in spec["value"] and expr is not None:
                    res = self.ev.evaluate(expr, scope, env)
                    if res.known_value and not any(_same(res.value, pair[0]) for pair in spec["value"]["map"]):
                        self._todo(out, path, f"value {json_encode(res.value)} has no native spelling", rng, address)
                        return
                out["mapped"].append(item)
            elif key in ignore:
                out["ignored"].append(path)
            elif key in drop:
                out["dropped"].append({"attr": path, "reason": drop[key]})
                self._difference("dropped", f"{path}: {drop[key]}", address)
            else:
                if expr is not None:
                    res = self.ev.evaluate(expr, scope, env)
                    if res.status != ERROR and res.value is None:
                        return
                self._todo(out, path, "state_only: the native type does not serve it yet", rng, address)

        def visit(path: str, expr: A.Expr, rng: A.Range, env: dict[str, Any]) -> None:
            if path in skip:
                return
            key = cover(path)
            if key is not None:
                record(key, path, expr, rng, env)
            elif isinstance(expr, A.ObjectCons) and any(k.startswith(path + ".") for k in keys):
                for k, v in expr.items:
                    name = k.literal_name() or _static_str(k.wrapped)
                    if name is None:
                        self._todo(out, path, "computed key under a partly mapped attribute", rng, address)
                        continue
                    visit(f"{path}.{name}", v, v.rng, env)
            else:
                self._todo(out, path, "no native target property yet", rng, address)

        def visit_body(body: A.Body, prefix: str, env: dict[str, Any]) -> None:
            for name, a in body.attributes.items():
                visit(prefix + name, a.expr, a.rng, env)
            for b in body.blocks:
                if not prefix and b.type in META_BLOCKS_IN_CONFIG:
                    continue
                inner_env = env
                if b.type == "dynamic" and b.labels:
                    path = prefix + b.labels[0]
                    content = b.body.blocks_of("content")
                    inner = content[0].body if content else A.Body({}, [])
                    inner_env = {**env, **dynamic_iterator(b)}
                else:
                    path, inner = prefix + b.type, b.body
                if path in skip:
                    continue
                key = cover(path)
                if key is not None:
                    record(key, path, None, b.rng, inner_env)
                elif any(k.startswith(path + ".") for k in keys):
                    visit_body(inner, path + ".", inner_env)
                else:
                    self._todo(out, path, "no native target property yet", b.rng, address)

        visit_body(r.config, "", {})
        return {k: v for k, v in out.items() if v}

    def _todo(self, out: dict[str, list[Any]], path: str, why: str, rng: A.Range, address: str) -> None:
        out["todo"].append({"attr": path, "why": why, "origin": _origin(rng)})
        self.human.append(_Human("todo_attribute", f"{path}: {why} (TODO; input to the property track)",
                                 _origin(rng), address))

    def _difference(self, kind: str, message: str, address: str) -> None:
        self.differences.setdefault((kind, message), []).append(address)

    def _resource_notes(self, r: Resource, address: str) -> None:
        for p in r.provisioners:
            kind = p.labels[0] if p.labels else "?"
            if kind == "local-exec":
                msg = "provisioner local-exec → bdz.Command (build step C9)"
            else:
                msg = f"provisioner {kind} → TODO with its commands (bdz.Command over ssh, or a project provider)"
            self.human.append(_Human("provisioner", msg, _origin(p.rng), address))
        if r.lifecycle is not None:
            for b in r.lifecycle.body.blocks:
                if b.type in ("precondition", "postcondition"):
                    self.human.append(_Human("condition", f"lifecycle {b.type}: a synth-time check when its operands "
                                             "are known at synth, else a TODO", _origin(b.rng), address))
            cbd = r.lifecycle.body.attributes.get("create_before_destroy")
            if cbd is not None and isinstance(cbd.expr, A.Literal) and cbd.expr.value is False:
                self._difference("replacement_order", "create_before_destroy = false → delete_before_replace "
                                 "(Buldoz creates first by default)", address)

    def _schema_check(self, r: Resource, source: str, address: str) -> None:
        schema = self.schemas.get(source)
        if schema is None:
            return
        table = schema.resources if r.mode == "managed" else schema.data_sources
        block = table.get(r.type)
        what = "resource type" if r.mode == "managed" else "data source"
        if block is None:
            self.diagnostics.append({"severity": "warning", "origin": _origin(r.rng),
                                     "message": f"{address}: {r.type} is not a {what} of {source} {schema.version}"})
            return
        attrs, blocks = ProviderSchema.names(block)
        for name, a in r.config.attributes.items():
            if name not in attrs:
                self.diagnostics.append({"severity": "warning", "origin": _origin(a.rng),
                                         "message": f"{address}: {source} {schema.version} has no argument {name!r}"})
            elif attrs[name].get("computed") and not (attrs[name].get("optional") or attrs[name].get("required")):
                self.diagnostics.append({"severity": "warning", "origin": _origin(a.rng),
                                         "message": f"{address}: {name!r} is computed only, not an argument"})
        for b in r.config.blocks:
            name = b.labels[0] if b.type == "dynamic" and b.labels else b.type
            if name not in blocks and name not in META_BLOCKS_IN_CONFIG:
                self.diagnostics.append({"severity": "warning", "origin": _origin(b.rng),
                                         "message": f"{address}: {source} {schema.version} has no block {name!r}"})

    # ---------------------------------------------------------------- data sources

    def _data_source(self, r: Resource, scope: Scope, prefix: str) -> dict[str, Any]:
        local, source = self._provider_of(r, scope.module)
        address = prefix + r.address
        out: dict[str, Any] = {"address": address, "origin": _origin(r.rng), "provider": source,
                               "instances": self._instances(r.count, r.for_each, scope)}
        self._schema_check(r, source, address)
        lookup_note = "provider lookups are not built yet: a TODO until they land (06 lookup)"
        if r.type == "terraform_remote_state" and local == "terraform":
            out.update(rung="remote_state", target={"mechanism": "remote_state"})
            self.human.append(_Human("remote_state", "terraform_remote_state → StackReference when converted in the "
                                     "same run, else a generated data source reading the tfstate (◆4)",
                                     _origin(r.rng), address))
            return out
        found = self.registries.tfmaps.get(source)
        entry = found[1].data_sources.get(r.type) if found else None
        if entry is None:
            reason = f"no registry bundle maps {source}" if found is None else "no tfmap entry"
            out.update(rung="lookup", target={"type": f"{self.kinds.get(local, f'tf{local}')}:{r.type}"},
                       reason=reason)
            self.human.append(_Human("lookup", f"{address}: {lookup_note}", _origin(r.rng), address))
            return out
        out["tfmap"] = entry.get("origin", "generated")
        target = entry["target"]
        if "backend" in target:
            out.update(rung="backend", target={"backend": target["backend"]})
            unmapped = sorted(set(_referenced_attrs(self.config, scope.module, r)) - set(target["backend"]))
            if unmapped:
                out["unmapped_refs"] = unmapped
                for attr in unmapped:
                    self.human.append(_Human("todo_reference", f"{address}.{attr}: no backend fact (TODO)",
                                             _origin(r.rng), address))
        elif "by" in target:
            out.update(rung="get", target={"type": target["type"], "by": target["by"]})
        elif "mechanism" in target:
            out.update(rung="mechanism", target={"mechanism": target["mechanism"]})
        else:
            out.update(rung="lookup", target={"type": f"{self.kinds.get(local, f'tf{local}')}:{r.type}"},
                       reason=target.get("plain", "plain"))
            self.human.append(_Human("lookup", f"{address}: {lookup_note}", _origin(r.rng), address))
        return out

    # ---------------------------------------------------------------- functions

    def _functions(self, scope: Scope, prefix: str) -> None:
        m = scope.module
        contexts: list[tuple[A.Expr, Scope, dict[str, Any]]] = []
        for local in m.locals.values():
            contexts.append((local.expr, scope, {}))
        for out in m.outputs.values():
            if out.expr is not None:
                contexts.append((out.expr, scope, {}))
        for r in m.resources.values():
            inst = self._instance_scope(scope, r)
            for e in (r.count, r.for_each):
                if e is not None:
                    contexts.append((e, scope.with_instance(), {}))
            contexts.extend((e, inst, env) for e, env in _body_items(r.config, {}))
        for call in m.module_calls.values():
            inst = self._instance_scope(scope, call)
            for e in (call.count, call.for_each):
                if e is not None:
                    contexts.append((e, scope.with_instance(), {}))
            contexts.extend((a.expr, inst, {}) for a in call.inputs.values())
        for p in m.provider_configs:
            contexts.extend((e, scope, env) for e, env in _body_items(p.config, {}))
        for expr, sc, env in contexts:
            self._calls_in(expr, sc, env)

    def _calls_in(self, expr: A.Expr, scope: Scope, env: dict[str, Any]) -> None:
        """Every call under ``expr``, its arguments evaluated where they stand
        (loop variables known at synth)."""
        match expr:
            case A.ForExpr():
                self._calls_in(expr.coll, scope, env)
                inner = dict(env)
                if expr.key_var:
                    inner[expr.key_var] = Unknown({expr.key_var}, config=True)
                inner[expr.val_var] = Unknown({expr.val_var}, config=True)
                for e in (expr.key_expr, expr.val_expr, expr.cond):
                    if e is not None:
                        self._calls_in(e, scope, inner)
                return
            case A.Splat():
                self._calls_in(expr.source, scope, env)
                self._calls_in(expr.each, scope, {**env, "\0item": Unknown({"item"}, config=True)})
                return
            case A.FunctionCall():
                statuses = set()
                for a in expr.args:
                    res = self.ev.evaluate(a, scope, env)
                    statuses.add(res.status)
                self.calls.append({"name": expr.name, "rung": function_rung(expr.name, statuses),
                                   "origin": _origin(expr.rng)})
        for child in _children(expr):
            self._calls_in(child, scope, env)


def _missing() -> Any:
    from .evaluate import _MISSING

    return _MISSING


def _is_toggle(count: A.Expr) -> bool:
    """``count = cond ? 1 : 0`` (or ``0 : 1``): an on/off toggle (no key, tf-convert § Blocks)."""
    e = count.expr if isinstance(count, A.Parens) else count
    if isinstance(e, A.Conditional):
        vals = {getattr(e.true, "value", None), getattr(e.false, "value", None)}
        return vals == {0, 1}
    return False


def _attr_set(body: A.Body, path: str | None) -> bool:
    if path is None:
        return True
    a = body.attributes.get(path.split(".")[0])
    return a is not None and not (isinstance(a.expr, A.Literal) and a.expr.value is None)


def _template_refs(template: str) -> list[str]:
    return [m for m in _TEMPLATE_REF.findall(template) if m not in ("self", "item")]


def _same(a: Any, b: Any) -> bool:
    if num.is_number(a) and num.is_number(b):
        return a == b
    return type(a) is type(b) and a == b


def _static_str(e: A.Expr) -> str | None:
    if isinstance(e, A.TemplateExpr) and e.is_string_literal():
        return e.parts[0].value  # type: ignore[return-value]
    return None


def _referenced_attrs(config: Config, m: Module, r: Resource) -> list[str]:
    """The attributes of ``data.<type>.<name>`` the module references."""
    found: set[str] = set()
    exprs: list[A.Expr] = []
    for f in m.files.values():
        exprs.extend(_body_exprs(f.body))
    for e in exprs:
        for node in A.walk(e):
            if (isinstance(node, A.ScopeTraversal) and node.root == "data" and len(node.steps) >= 3
                    and isinstance(node.steps[0], A.Attr) and node.steps[0].name == r.type
                    and isinstance(node.steps[1], A.Attr) and node.steps[1].name == r.name):
                rest = [s for s in node.steps[2:] if isinstance(s, A.Attr)]
                if rest:
                    found.add(rest[0].name)
    return sorted(found)


def _body_exprs(body: A.Body) -> list[A.Expr]:
    return [e for e, _ in _body_items(body, {})]


def _body_items(body: A.Body, env: dict[str, Any]) -> list[tuple[A.Expr, dict[str, Any]]]:
    """Every expression of a body with the names in scope there: a
    ``dynamic`` block's iterator (``<label>.key``/``.value``) in its content."""
    out = [(a.expr, env) for a in body.attributes.values()]
    for b in body.blocks:
        inner = env
        if b.type == "dynamic" and b.labels:
            inner = {**env, **dynamic_iterator(b)}
            for name in ("for_each", "labels"):
                if name in b.body.attributes:
                    out.append((b.body.attributes[name].expr, env))
            for c in b.body.blocks:
                out.extend(_body_items(c.body, inner))
            continue
        out.extend(_body_items(b.body, inner))
    return out


def dynamic_iterator(b: A.Block) -> dict[str, Any]:
    """A ``dynamic`` block's iterator: its label, or ``iterator = name``; an
    object of ``key`` and ``value``, known at synth."""
    name = b.labels[0] if b.labels else "each"
    it = b.body.attributes.get("iterator")
    if it is not None and isinstance(it.expr, A.ScopeTraversal):
        name = it.expr.root
    return {name: {"key": Unknown({f"{name}.key"}, config=True), "value": Unknown({f"{name}.value"}, config=True)}}


def _children(e: A.Expr) -> list[A.Expr]:
    """The direct sub-expressions of ``e``."""
    match e:
        case A.TemplateExpr(parts=parts):
            return list(parts)
        case A.TemplateWrap(wrapped=w) | A.Parens(expr=w) | A.UnaryOp(operand=w) | A.ObjectKey(wrapped=w):
            return [w]
        case A.TemplateJoin(tuple=t):
            return [t]
        case A.RelativeTraversal(source=s):
            return [s]
        case A.Index(collection=c, key=k):
            return [c, k]
        case A.FunctionCall(args=args) | A.TupleCons(items=args):
            return list(args)
        case A.Conditional(cond=c, true=t, false=f):
            return [c, t, f]
        case A.BinaryOp(lhs=lhs, rhs=rhs):
            return [lhs, rhs]
        case A.ObjectCons(items=items):
            return [x for kv in items for x in kv]
    return []

