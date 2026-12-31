"""Targets (tf-convert § Types: the mapping and the fallback ladder, build
step C4): what each managed resource of the configuration becomes, decided
once per module (a local module is written once, whatever calls it):

- ``native``: a node of the native type the provider's tfmap names (rungs
  1–2: the provider picks the native or the Cloud Control tier; the code is
  the same), or a built group-3 mechanism on a native type
  (``adopt_default``);
- ``folded``: a ``property`` target whose parent the program declares
  (rung 3): no node of its own, an item of the parent's property;
- ``plain``: the plain ``tf<name>:`` type (rung 5): no tfmap for the
  provider, no entry, a ``plain`` entry, a parent not in the program, a
  mechanism not built, an unusable entry.

The parent of a folded resource is found through the reference its
``parent_by`` attribute holds (``role = aws_iam_role.worker.name``), in the
same module (``Local``), through a module output that names a resource of
the child module (``Out``, ``role = module.access.name``), or through a
variable of the module whose every call passes such a reference (``Var``:
the module then takes the parent as a parameter). The referenced
attribute is the one ``parent_by`` names, or one the parent's ``refs``
spell the same way (``aws_iam_role.x.id`` and ``.name`` both give
``RoleName``). The parent must itself be a native node.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .config import Config, Module, ModuleCall, Resource
from .hcl import ast as A
from .registries import Registries

__all__ = ["BUILT_MECHANISMS", "Local", "Out", "Target", "Targets", "Var", "plain_kind"]

BUILT_MECHANISMS = frozenset({"adopt_default", "command"})  # tf-convert § Group 3: built today


@dataclass
class Local:
    """The parent in the same module: its address, the traversal naming the
    object (``aws_iam_role.worker[each.key]``) and the attribute read."""

    address: str
    obj: A.Expr
    attr: str


@dataclass
class Out:
    """The parent in the module a call loads, named by one of its outputs."""

    call: str
    inner: Local | Out


@dataclass
class Var:
    """The parent given by the module's caller: each call's own resolution."""

    name: str
    calls: list[tuple[Module, ModuleCall, Local | Out | Var]] = field(default_factory=list)


Parent = Local | Out | Var


@dataclass
class Target:
    rung: str  # native | folded | plain
    kind: str  # the node's namespace (native ns or plain kind); the parent's for a folded resource
    entry: dict[str, Any] | None = None  # the tfmap entry
    type: str | None = None  # the node's type (native: the tfmap's; plain: <kind>:<tf type>)
    reason: str | None = None  # why plain
    parent: Parent | None = None  # folded: how the parent is reached
    parent_module: Module | None = None  # folded: the module declaring the parent
    parent_address: str | None = None  # folded: the parent's Terraform address in that module

    @property
    def target(self) -> dict[str, Any]:
        return (self.entry or {}).get("target", {})


def plain_kind(kinds: dict[str, str], local: str) -> str:
    return kinds.get(local, f"tf{local}")


class Targets:
    """The decisions, by (module, resource address)."""

    def __init__(self, config: Config, registries: Registries, kinds: dict[str, str],
                 plain: set[str] | None = None):
        self.config = config
        self.registries = registries
        self.kinds = kinds
        self.plain = plain or set()  # provider sources kept on the plain path (--plain)
        self._decided: dict[tuple[int, str], Target] = {}
        self._callers: dict[int, list[tuple[Module, ModuleCall]]] = {}
        for m in config.modules():
            for call in m.module_calls.values():
                child = m.children.get(call.name)
                if child is not None:
                    self._callers.setdefault(id(child), []).append((m, call))
        for m in config.modules():  # nodes first: a fold needs its parent's decision
            for r in m.resources.values():
                if r.mode == "managed":
                    self.of(m, r)

    # ---------------------------------------------------------------- the provider

    def local(self, r: Resource) -> str:
        return r.provider.name if r.provider else r.implied_provider

    def native_ns(self, source: str) -> str | None:
        """The namespace whose tfmap maps ``source`` (None: the plain path)."""
        if source in self.plain:
            return None
        found = self.registries.tfmaps.get(source)
        return found[0] if found else None

    def entry(self, source: str, tf_type: str) -> dict[str, Any] | None:
        if source in self.plain:
            return None
        found = self.registries.tfmaps.get(source)
        return found[1].types.get(tf_type) if found else None

    # ---------------------------------------------------------------- decisions

    def of(self, m: Module, r: Resource) -> Target:
        key = (id(m), r.address)
        if key not in self._decided:
            self._decided[key] = Target("plain", "")  # a cycle of folds resolves to plain
            self._decided[key] = self._decide(m, r)
        return self._decided[key]

    def _decide(self, m: Module, r: Resource) -> Target:
        local = self.local(r)
        source = m.provider_source(local)
        kind = plain_kind(self.kinds, local)
        plain = Target("plain", kind, type=f"{kind}:{r.type}")
        ns = self.native_ns(source)
        if ns is None:
            plain.reason = f"no registry bundle maps {source}" if source not in self.plain else \
                f"{source} kept on the plain path (--plain)"
            return plain
        tfmap = self.registries.tfmaps[source][1]
        entry = tfmap.types.get(r.type)
        if entry is None:
            why = tfmap.unusable.get(f"types.{r.type}")
            plain.reason = f"tfmap entry unusable: {why}" if why else "no tfmap entry (no native equivalent known)"
            return plain
        plain.entry = entry
        target = entry["target"]
        if "type" in target and "mechanism" not in target:
            return Target("native", ns, entry, target["type"])
        if "mechanism" in target:
            if target["mechanism"] == "adopt_default" and "type" in target:
                return Target("native", ns, entry, target["type"])
            plain.reason = f"mechanism {target['mechanism']!r} not built yet" + (
                " (bdz.Command is written with build step C9)" if target["mechanism"] == "command" else "")
            return plain
        if "property" in target:
            found = self._parent(m, r, target)
            if found is None:
                plain.reason = "parent not in the program"
                return plain
            parent, pm, paddr = found
            return Target("folded", ns, entry, None, parent=parent, parent_module=pm, parent_address=paddr)
        plain.reason = target.get("plain", "plain")
        return plain

    # ---------------------------------------------------------------- parents

    def _parent(self, m: Module, r: Resource, target: dict[str, Any]) -> tuple[Parent, Module, str] | None:
        source = m.provider_source(self.local(r))
        parent_entry = self.entry(source, target["parent"]) or {}
        refs = parent_entry.get("refs") or {}
        for attr, parent_attr in target["parent_by"].items():
            a = r.config.attributes.get(attr)
            if a is None:
                continue
            want = {parent_attr} | {k for k, v in refs.items() if parent_attr in refs and v == refs[parent_attr]}
            found = self.resolve(a.expr, m, target["parent"], want, set())
            if found is not None:
                return found
        return None

    def resolve(self, expr: A.Expr, m: Module, tf_type: str, attrs: set[str],
                seen: set[int]) -> tuple[Parent, Module, str] | None:
        """How ``expr`` (in module ``m``) reaches a native ``tf_type``
        resource's attribute in ``attrs``: (the way, the module declaring the
        parent, its address there), or None."""
        e = _unwrap(expr)
        if isinstance(e, A.ScopeTraversal) and e.steps and all(isinstance(s, A.Attr) for s in e.steps[:1]):
            first = e.steps[0].name  # type: ignore[union-attr]
            if e.root == "var" and len(e.steps) == 1:
                return self._var(m, first, tf_type, attrs, seen)
            if e.root == "module" and len(e.steps) == 2 and isinstance(e.steps[1], A.Attr):
                call = m.module_calls.get(first)
                child = m.children.get(first)
                if call is None or child is None or not _single(call.count, call.for_each):
                    return None
                out = child.outputs.get(e.steps[1].name)
                if out is None or out.expr is None:
                    return None
                inner = self.resolve(out.expr, child, tf_type, attrs, seen)
                if inner is None or isinstance(inner[0], Var):
                    return None
                return Out(call.name, inner[0]), inner[1], inner[2]  # type: ignore[arg-type]
            if e.root == tf_type:
                steps = e.steps
                if len(steps) == 2 and isinstance(steps[1], A.Attr):
                    return self._local(m, tf_type, first, A.ScopeTraversal(e.root, steps[:1], rng=e.rng),
                                       steps[1].name, attrs, indexed=False)
                if len(steps) == 3 and isinstance(steps[1], A.IndexStep) and isinstance(steps[2], A.Attr):
                    return self._local(m, tf_type, first, A.ScopeTraversal(e.root, steps[:2], rng=e.rng),
                                       steps[2].name, attrs, indexed=True)
            return None
        if isinstance(e, A.RelativeTraversal) and len(e.steps) == 1 and isinstance(e.steps[0], A.Attr) \
                and isinstance(e.source, A.Index) and isinstance(e.source.collection, A.ScopeTraversal):
            coll = e.source.collection
            if coll.root == tf_type and len(coll.steps) == 1 and isinstance(coll.steps[0], A.Attr):
                return self._local(m, tf_type, coll.steps[0].name, e.source, e.steps[0].name, attrs, indexed=True)
        return None

    def _local(self, m: Module, tf_type: str, name: str, obj: A.Expr, attr: str, attrs: set[str],
               indexed: bool) -> tuple[Parent, Module, str] | None:
        address = f"{tf_type}.{name}"
        parent = m.resources.get(address)
        if parent is None or parent.mode != "managed" or attr not in attrs:
            return None
        single = parent.count is None and parent.for_each is None
        if (single and indexed) or (not single and not _toggle(parent.count) and not indexed):
            return None  # a collection needs its index, a single resource has none
        decided = self.of(m, parent)
        if decided.rung != "native":
            return None
        return Local(address, obj, attr), m, address

    def _var(self, m: Module, name: str, tf_type: str, attrs: set[str],
             seen: set[int]) -> tuple[Parent, Module, str] | None:
        if m is self.config.root or id(m) in seen or name not in m.variables:
            return None
        callers = self._callers.get(id(m), [])
        if not callers:
            return None
        var = Var(name)
        first: tuple[Module, str] | None = None
        for cm, call in callers:
            if not _single(call.count, call.for_each) or name not in call.inputs:
                return None
            found = self.resolve(call.inputs[name].expr, cm, tf_type, attrs, seen | {id(m)})
            if found is None:
                return None
            var.calls.append((cm, call, found[0]))
            first = first or (found[1], found[2])
        assert first is not None
        return var, first[0], first[1]

    # ---------------------------------------------------------------- queries

    def folds_into(self, m: Module, address: str) -> list[tuple[Module, Resource, Target]]:
        """The resources folded into the parent ``address`` of module ``m`` from
        the same module (constructor arguments are only possible there)."""
        out = []
        for r in m.resources.values():
            if r.mode != "managed":
                continue
            t = self.of(m, r)
            if t.rung == "folded" and isinstance(t.parent, Local) and t.parent_module is m \
                    and t.parent_address == address:
                out.append((m, r, t))
        return out

    def parent_params(self, m: Module) -> list[str]:
        """The variables of ``m`` through which a parent comes (each becomes a
        parameter holding the parent object), in declaration order."""
        names: list[str] = []

        def add(p: Parent | None) -> None:
            if isinstance(p, Var) and p.name not in names:
                names.append(p.name)

        for r in m.resources.values():
            if r.mode == "managed":
                add(self.of(m, r).parent)
        # a variable forwarded to a nested module's parent variable
        for mod in self.config.modules():
            for r in mod.resources.values():
                if r.mode != "managed":
                    continue
                p = self.of(mod, r).parent
                stack = [p]
                while stack:
                    q = stack.pop()
                    if isinstance(q, Var):
                        for cm, _call, inner in q.calls:
                            if cm is m:
                                add(inner)
                            stack.append(inner)
        return [n for n in m.variables if n in names]


def _unwrap(e: A.Expr) -> A.Expr:
    while True:
        if isinstance(e, (A.Parens,)):
            e = e.expr
        elif isinstance(e, A.TemplateWrap):
            e = e.wrapped
        elif isinstance(e, A.TemplateExpr) and len(e.parts) == 1 and not isinstance(e.parts[0], A.Literal):
            e = e.parts[0]
        else:
            return e


def _toggle(count: A.Expr | None) -> bool:
    from .classify import _is_toggle

    if count is None:
        return False
    e = count.expr if isinstance(count, A.Parens) else count
    if isinstance(e, A.Literal) and e.value == 1 and not isinstance(e.value, bool):
        return True
    return _is_toggle(count)


def _single(count: A.Expr | None, for_each: A.Expr | None) -> bool:
    """One instance at most: no count/for_each, or an on/off toggle (no key)."""
    if for_each is not None:
        return False
    return count is None or _toggle(count)
