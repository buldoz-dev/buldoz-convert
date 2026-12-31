"""Expressions (tf-convert § Expressions): an HCL expression → the program
model, following the function ladder.

The partial evaluator gives each sub-expression its status. What is known
at synth (literals, variables, loop variables, module outputs computed from
them) is written in the language: operators, comprehensions, methods and
the ``_tf`` helpers. What depends on a resource attribute stays lazy: an
f-string (an ``interp``), a built-in catalog function (``buldoz.fn.*``,
evaluated by the engine), or ``cel(…)`` for conditionals, comparisons and
the string functions CEL has. Anything else is a ``TODO`` (rung 7): the
original expression is kept and the value is ``None`` at run time.

Variables are never folded away; a function call over literals only (no
variable, no resource) whose Python spelling is not written here is
folded to its value.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import model as M
from . import num
from .evaluate import CONFIG, ERROR, KNOWN, UNKNOWN, Evaluator, Scope
from .hcl import ast as A
from .registries import builtin_catalog
from .values import TfSet, Unknown, find_unknown

__all__ = ["POLICY", "Ctx", "IterRef", "Sym", "Translator", "value_to_model"]

# Symbol kinds: how a reference's next attribute step is spelled.
RESOURCE, COMPONENT, VALUE, TODO, FACTS = "resource", "component", "value", "todo", "facts"
POLICY = "policy"  # an aws_iam_policy_document: the document; .json and .minified_json spell it


@dataclass
class Sym:
    """What a Terraform name stands for in the program."""

    expr: M.Expr
    kind: str = VALUE  # resource | component | value | todo | facts | policy
    mode: str = "single"  # single | count | for_each | toggle
    todo: str | None = None  # why it is a TODO
    facts: dict[str, M.Expr] = field(default_factory=dict)  # backend facts: attribute → expression
    attr_name: Callable[[str], str] | None = None  # resource attribute → Python name
    # a native resource's attribute (the tfmap's refs): the object's expression, the Terraform attribute → the
    # expression reading it (raises _Todo when the tfmap maps none)
    attr_expr: Callable[[M.Expr, str], M.Expr] | None = None
    outputs: dict[str, str] = field(default_factory=dict)  # component output → attribute name
    json_kwargs: list[tuple[str, M.Expr]] = field(default_factory=list)  # policy: _tf.policy_json's options


@dataclass
class Ctx:
    """Where an expression stands: the evaluator scope and env (statuses),
    the module's symbols, and the names bound by loops and comprehensions."""

    scope: Scope
    env: dict[str, Any] = field(default_factory=dict)  # evaluator env (for-expression variables…)
    locals: dict[str, Any] = field(default_factory=dict)  # HCL name → model or _Ref (for/dynamic variables)
    count_index: M.Expr | None = None
    each_key: M.Expr | None = None
    each_value: M.Expr | None = None

    def bind(self, names: dict[str, tuple[Any, Any]]) -> Ctx:
        """A child context with comprehension or iterator variables bound."""
        return Ctx(self.scope, {**self.env, **{k: v for k, (_, v) in names.items()}},
                   {**self.locals, **{k: e for k, (e, _) in names.items()}}, self.count_index, self.each_key,
                   self.each_value)


class IterRef(M.Expr):
    """A dynamic block's iterator (``<label>.key``, ``<label>.value``): the
    loop variables of the comprehension that builds the block list."""

    def __init__(self, key: str, value: str):
        self.key, self.value = key, value


@dataclass
class _Ref:
    """A reference being walked: its expression, what its next attribute step
    reads (resource, component, value), and its symbol while the
    count/for_each collection is not indexed yet."""

    expr: M.Expr
    kind: str = VALUE
    sym: Sym | None = None
    collection: bool = False


# Calls over literals kept as written (their intent reads better than their value).
KEEP_CALLS = frozenset({
    "jsonencode", "yamlencode", "base64encode", "base64gzip", "textencodebase64", "file", "filebase64", "fileset",
    "templatefile", "filemd5", "filesha1", "filesha256", "filesha512", "filebase64sha256", "filebase64sha512",
    "cidrsubnet", "cidrsubnets", "cidrhost", "cidrnetmask", "md5", "sha1", "sha256", "sha512", "base64sha256",
    "base64sha512", "uuidv5", "toset", "tolist", "tomap", "sensitive", "nonsensitive",
})

_FMT = re.compile(r"%(%|[-+# 0]*\d*(?:\.\d+)?[svdq])")


class _Todo(Exception):
    def __init__(self, reason: str):
        self.reason = reason


class Translator:
    """HCL → model for one module: ``syms`` maps ``var.x``, ``local.x``,
    ``aws_x.y``, ``data.t.n``, ``module.m`` to their ``Sym``."""

    def __init__(self, ev: Evaluator, syms: dict[str, Sym], source: Callable[[A.Range], str],
                 note: Callable[[str, str], None], module_dir: M.Expr | None = None,
                 kinds: dict[str, str] | None = None):
        self.ev = ev
        self.syms = syms
        self.source = source
        self.note = note  # (kind, message): behaviour differences and other report notes
        self.module_dir = module_dir
        self.kinds = kinds or {}
        self.uses: set[str] = set()  # imports the expressions need: buldoz, cel, Output, _tf, json

    # ---------------------------------------------------------------- entry points

    def expr(self, e: A.Expr, ctx: Ctx) -> M.Expr:
        """``e`` as a model expression; a ``Todo`` when it cannot be written."""
        try:
            return self._t(e, ctx)
        except _Todo as todo:
            return M.Todo(self.source(e.rng), todo.reason)

    def status(self, e: A.Expr, ctx: Ctx) -> tuple[str, Any]:
        res = self.ev.evaluate(e, ctx.scope, ctx.env)
        return res.status, res.value

    def unknown(self, e: A.Expr, ctx: Ctx) -> bool:
        """Does ``e`` depend on a value known only at apply?"""
        return self.status(e, ctx)[0] == UNKNOWN

    def static_type(self, e: A.Expr, ctx: Ctx) -> str | None:
        """string | number | bool | None (not a primitive, or not known)."""
        status, value = self.status(e, ctx)
        if status != ERROR and not isinstance(value, Unknown):
            if isinstance(value, bool):
                return "bool"
            if isinstance(value, str):
                return "string"
            if num.is_number(value):
                return "number"
            return None
        if isinstance(e, A.ScopeTraversal) and e.root == "var" and len(e.steps) == 1:
            var = ctx.scope.module.variables.get(e.steps[0].name)  # type: ignore[union-attr]
            if var is not None and isinstance(var.type, A.ScopeTraversal) and not var.type.steps:
                return var.type.root if var.type.root in ("string", "number", "bool") else None
        if isinstance(e, A.TemplateExpr) and not (len(e.parts) == 1 and not isinstance(e.parts[0], A.Literal)):
            return "string"
        return None

    # ---------------------------------------------------------------- the walk

    def _t(self, e: A.Expr, ctx: Ctx) -> M.Expr:
        if isinstance(e, (A.TemplateExpr, A.TemplateJoin, A.Conditional, A.BinaryOp)) and _literal_only(e):
            status, value = self.status(e, ctx)  # over literals only: the value
            if status == KNOWN and not find_unknown(value):
                return value_to_model(value)
        match e:
            case A.Literal(value=v):
                return M.Lit(v)
            case A.TemplateExpr(parts=parts):
                return self._template(parts, ctx)
            case A.TemplateWrap(wrapped=w) | A.Parens(expr=w):
                return self._t(w, ctx)
            case A.TemplateJoin(tuple=f):
                return M.Intr("join", [self._t(f, ctx), M.Lit("")])
            case A.ScopeTraversal() | A.RelativeTraversal() | A.Index():
                return self._traversal(e, ctx).expr
            case A.Splat():
                return self._splat(e, ctx)
            case A.FunctionCall():
                return self._call(e, ctx)
            case A.Conditional(cond=c, true=t, false=f):
                if self.unknown(c, ctx):
                    return self._cel(e, ctx)
                then, orelse = self._t(t, ctx), self._t(f, ctx)
                if isinstance(then, M.Lit) and isinstance(orelse, M.Lit) and then.value == orelse.value \
                        and type(then.value) is type(orelse.value):
                    return then
                return M.Cond(self._t(c, ctx), then, orelse)
            case A.BinaryOp(op=op, lhs=lhs, rhs=rhs):
                if self.unknown(lhs, ctx) or self.unknown(rhs, ctx):
                    return self._cel(e, ctx)
                py = {"&&": "and", "||": "or"}.get(op, op)
                if op in ("==", "!=") and (_is_null(lhs) or _is_null(rhs)):
                    py = "is" if op == "==" else "is not"  # x == null
                return M.Op(py, self._t(lhs, ctx), self._t(rhs, ctx))
            case A.UnaryOp(op=op, operand=x):
                if self.unknown(x, ctx):
                    return self._cel(e, ctx)
                operand = self._t(x, ctx)
                if isinstance(operand, M.Lit) and op == "-" and num.is_number(operand.value) \
                        and not isinstance(operand.value, bool):
                    return M.Lit(num.neg(operand.value))  # type: ignore[arg-type]
                if isinstance(operand, M.Lit) and op == "!" and isinstance(operand.value, bool):
                    return M.Lit(not operand.value)
                return M.Unary("not" if op == "!" else "-", operand)
            case A.TupleCons(items=items):
                return M.ListE([self._t(i, ctx) for i in items])
            case A.ObjectCons(items=items):
                out: list[tuple[M.Expr, M.Expr] | M.Spread] = []
                for key, value in items:
                    name = key.literal_name()
                    k = M.Lit(name) if name is not None else self._t(key.wrapped, ctx)
                    out.append((k, self._t(value, ctx)))
                return M.DictE(out)
            case A.ForExpr():
                return self._for(e, ctx)
            case A.AnonSymbol():
                bound = ctx.locals["\0item"]
                return bound.expr if isinstance(bound, _Ref) else bound
        raise _Todo(f"{type(e).__name__} is not converted")

    def _template(self, parts: list[A.Expr], ctx: Ctx) -> M.Expr:
        out: list[str | M.Expr] = []
        for p in parts:
            if isinstance(p, A.Literal) and isinstance(p.value, str):
                out.append(p.value)
                continue
            if isinstance(p, A.Conditional) and not self.unknown(p.cond, ctx):  # %{ if } directive
                out.append(self._t(p, ctx))
                continue
            value = self._t(p, ctx)
            if self.static_type(p, ctx) in ("bool", "number") and not self.unknown(p, ctx):
                self.uses.add("_tf")
                value = M.Call(M.Attr(M.Name("_tf"), "tostring"), [value])
            out.append(value)
        return _fstr(out)

    # ---------------------------------------------------------------- references

    def _traversal(self, e: A.Expr, ctx: Ctx) -> _Ref:
        """A reference with its steps applied."""
        match e:
            case A.ScopeTraversal(root=root, steps=steps):
                ref, rest = self._root(root, steps, ctx)
            case A.RelativeTraversal(source=s, steps=steps):
                if isinstance(s, (A.ScopeTraversal, A.RelativeTraversal, A.Index)):
                    ref = self._traversal(s, ctx)
                else:
                    ref = _Ref(self._t(s, ctx))
                rest = list(steps)
            case A.Index(collection=c, key=k):
                if isinstance(c, (A.ScopeTraversal, A.RelativeTraversal, A.Index)):
                    ref = self._traversal(c, ctx)
                else:
                    ref = _Ref(self._t(c, ctx))
                if self.unknown(k, ctx):
                    raise _Todo("an index known only at apply")
                return self._index(ref, self._t(k, ctx))
            case _:
                return _Ref(self._t(e, ctx))
        for step in rest:
            ref = self._attr(ref, step.name) if isinstance(step, A.Attr) else self._index(ref, M.Lit(step.key))
        return ref

    def _index(self, ref: _Ref, key: M.Expr) -> _Ref:
        sym = ref.sym
        if sym is not None and ref.collection:
            if sym.mode == "toggle":
                return _Ref(ref.expr, ref.kind, sym, False)  # `x[0]` of an on/off toggle: the object itself
            return _Ref(M.Index(ref.expr, key), ref.kind, sym, False)
        return _Ref(M.Index(ref.expr, key))

    def _attr(self, ref: _Ref, name: str) -> _Ref:
        sym = ref.sym
        if sym is not None and ref.collection and sym.mode in ("count", "for_each"):
            raise _Todo("an attribute of a whole count/for_each collection")
        if ref.kind == RESOURCE and sym is not None and sym.attr_expr is not None:
            return _Ref(sym.attr_expr(ref.expr, name))
        if ref.kind == RESOURCE:
            py = sym.attr_name(name) if sym is not None and sym.attr_name else name
            return _Ref(M.Attr(ref.expr, py))
        if ref.kind == POLICY:
            if name not in ("json", "minified_json"):
                raise _Todo(f"attribute {name!r} of a policy document (json and minified_json are converted)")
            self.uses.add("_tf")
            kwargs = list(sym.json_kwargs) if sym is not None else []
            if name == "minified_json":
                kwargs.insert(0, ("minified", M.Lit(True)))
            return _Ref(M.Call(M.Attr(M.Name("_tf"), "policy_json"), [ref.expr], kwargs))
        if ref.kind == COMPONENT:
            out = sym.outputs.get(name) if sym is not None else None
            if sym is not None and sym.outputs and out is None:
                raise _Todo(f"the module has no output {name!r}")
            return _Ref(M.Attr(ref.expr, out or name))
        return _Ref(M.Index(ref.expr, M.Lit(name)))

    def _root(self, root: str, steps: list[A.Step], ctx: Ctx) -> tuple[_Ref, list[A.Step]]:
        first = steps[0].name if steps and isinstance(steps[0], A.Attr) else None
        if root in ctx.locals:
            bound = ctx.locals[root]
            if isinstance(bound, IterRef):  # a dynamic block's iterator: .key / .value
                if first in ("key", "value"):
                    return _Ref(M.Name(bound.key if first == "key" else bound.value)), steps[1:]
                raise _Todo(f"{root}.{first}: a dynamic iterator has key and value only")
            if isinstance(bound, _Ref):  # an element of a resource or module collection
                return _Ref(bound.expr, bound.kind, bound.sym, False), list(steps)
            return _Ref(bound), list(steps)
        if root in ("var", "local") and first is not None:
            sym = self.syms.get(f"{root}.{first}")
            if sym is None:
                raise _Todo(f"{root}.{first} is not declared")
            return _Ref(sym.expr), steps[1:]
        if root == "count" and first == "index":
            if ctx.count_index is None:
                raise _Todo("count.index outside a counted block")
            return _Ref(ctx.count_index), steps[1:]
        if root == "each" and first in ("key", "value"):
            value = ctx.each_key if first == "key" else ctx.each_value
            if value is None:
                raise _Todo("each outside a for_each block")
            return _Ref(value), steps[1:]
        if root == "path" and first in ("module", "root"):
            if self.module_dir is None:
                raise _Todo(f"path.{first}")
            self.note("path", f"path.{first}: files the configuration reads there are not copied next to "
                      "the program")
            return _Ref(self.module_dir), steps[1:]
        if root == "path" and first == "cwd":
            self.note("path", "path.cwd: the program reads the current directory at synth")
            return _Ref(M.Intr("cwd", [])), steps[1:]
        if root == "terraform" and first == "workspace":
            return _Ref(M.Call(M.Attr(M.Name("config"), "get"), [M.Lit("workspace"), M.Lit("default")])), steps[1:]
        if root == "module" and first is not None:
            return self._sym(self.syms.get(f"module.{first}"), f"module.{first}"), steps[1:]
        if root == "data" and first is not None and len(steps) > 1 and isinstance(steps[1], A.Attr):
            address = f"data.{first}.{steps[1].name}"
            sym = self.syms.get(address)
            if sym is not None and sym.kind == FACTS:
                rest = steps[2:]
                if sym.mode != "single":
                    raise _Todo(f"{address}: backend facts of a counted data source")
                if not rest or not isinstance(rest[0], A.Attr) or rest[0].name not in sym.facts:
                    attr = rest[0].name if rest and isinstance(rest[0], A.Attr) else "?"
                    raise _Todo(f"{address}.{attr}: no backend fact")
                fact = sym.facts[rest[0].name]
                # a fact read from buldoz.default_provider(...) needs its import
                self.uses.update(x.id for x in M.walk_expr(fact) if isinstance(x, M.Name) and x.id == "default_provider")
                return _Ref(fact), rest[1:]
            return self._sym(sym, address), steps[2:]
        if root == "self":
            raise _Todo("self (provisioner and connection blocks)")
        if first is not None:
            return self._sym(self.syms.get(f"{root}.{first}"), f"{root}.{first}"), steps[1:]
        raise _Todo(f"unknown name {root!r}")

    def _sym(self, sym: Sym | None, address: str) -> _Ref:
        if sym is None:
            raise _Todo(f"{address} is not in the program")
        if sym.kind == TODO:
            raise _Todo(sym.todo or f"{address} is not converted")
        return _Ref(sym.expr, sym.kind, sym, sym.mode != "single")

    def _splat(self, e: A.Splat, ctx: Ctx) -> M.Expr:
        status, value = self.status(e.source, ctx)
        if isinstance(e.source, (A.ScopeTraversal, A.RelativeTraversal, A.Index)):
            ref = self._traversal(e.source, ctx)
        else:
            if isinstance(value, Unknown) and not value.config:
                raise _Todo("a splat over a collection known only at apply")
            ref = _Ref(self._t(e.source, ctx))
        item = M.Name("s")
        sym = ref.sym
        if sym is not None and ref.collection:
            item_ref = _Ref(item, ref.kind, sym, False)
            if sym.mode == "for_each":
                raise _Todo("a splat over a for_each collection (use values())")
            if sym.mode == "toggle":
                each = self._apply_steps(item_ref, e.each)
                return M.Intr("list_of", [ref.expr]) if each is item else M.Comp(each, ["s"], M.Intr("list_of", [ref.expr]))
            each = self._apply_steps(item_ref, e.each)
            return ref.expr if each is item else M.Comp(each, ["s"], ref.expr)
        if isinstance(value, Unknown) and not value.config:
            raise _Todo("a splat over a value known only at apply")
        source = ref.expr
        if isinstance(value, Unknown):  # the shape is known at synth only: a list, a single value or null
            self.uses.add("_tf")
            source = M.Call(M.Attr(M.Name("_tf"), "splat"), [ref.expr])
        elif not isinstance(value, list):  # a single value: [x], or [] when null
            return M.Intr("list_of", [self._apply_steps(ref, e.each)])
        each = self._apply_steps(_Ref(item), e.each)
        return source if each is item else M.Comp(each, ["s"], source)

    def _apply_steps(self, ref: _Ref, each: A.Expr) -> M.Expr:
        """A splat's per-element expression: the relative steps over the item."""
        steps: list[A.Step] = []
        node = each
        while not isinstance(node, A.AnonSymbol):
            if not isinstance(node, A.RelativeTraversal):
                raise _Todo("a splat over a computed expression")
            steps = list(node.steps) + steps
            node = node.source
        for step in steps:
            ref = self._attr(ref, step.name) if isinstance(step, A.Attr) else self._index(ref, M.Lit(step.key))
        return ref.expr

    # ---------------------------------------------------------------- for expressions

    def _for(self, e: A.ForExpr, ctx: Ctx) -> M.Expr:
        status, coll = self.status(e.coll, ctx)
        if e.group:
            raise _Todo("grouping (...) in a for expression")
        if isinstance(coll, Unknown) and not coll.config:
            raise _Todo("a for expression over a collection known only at apply")
        ref = self._traversal(e.coll, ctx) if isinstance(e.coll, (A.ScopeTraversal, A.RelativeTraversal,
                                                                   A.Index)) else _Ref(self._t(e.coll, ctx))
        source = ref.expr
        unknown_items = status == UNKNOWN
        item_value = Unknown({e.val_var}, config=not unknown_items)
        key_value = Unknown({e.key_var or "k"}, config=True)
        vscope = M.Name(_ident(e.val_var))
        vbound: M.Expr | _Ref = vscope
        if ref.sym is not None and ref.collection:  # elements of a resource or module collection
            vbound = _Ref(vscope, ref.kind, ref.sym, False)
        if e.key_var is not None:
            kscope = M.Name(_ident(e.key_var))
            names = {e.key_var: (kscope, key_value), e.val_var: (vbound, item_value)}
            if isinstance(coll, dict):
                iterable: M.Expr = M.Call(M.Name("sorted"), [M.Call(M.Attr(source, "items"))])
            elif isinstance(coll, list) and not isinstance(coll, TfSet):
                iterable = M.Call(M.Name("enumerate"), [source])
            else:
                self.uses.add("_tf")
                iterable = M.Call(M.Attr(M.Name("_tf"), "items"), [source])
            vars_ = [kscope.id, vscope.id]
        else:
            names = {e.val_var: (vbound, item_value)}
            if isinstance(coll, dict):
                iterable = M.Call(M.Attr(M.Call(M.Name("dict"), [M.Call(M.Name("sorted"),
                                                                            [M.Call(M.Attr(source, "items"))])]),
                                         "values"))
            else:
                iterable = source
            vars_ = [vscope.id]
        inner = ctx.bind(names)
        value = self._t(e.val_expr, inner)
        cond = self._t(e.cond, inner) if e.cond is not None else None
        if e.cond is not None and self.unknown(e.cond, inner):
            raise _Todo("a for expression filtered by a value known only at apply")
        key = None
        if e.key_expr is not None:
            if self.unknown(e.key_expr, inner):
                raise _Todo("a for expression keyed by a value known only at apply")
            key = self._t(e.key_expr, inner)
        return M.Comp(value, vars_, iterable, cond, key)

    # ---------------------------------------------------------------- functions

    def _call(self, e: A.FunctionCall, ctx: Ctx) -> M.Expr:
        name = e.name
        if e.expand_final:
            raise _Todo(f"{name}(…) with an expanded final argument")
        if "::" in name:
            parts = name.split("::")
            if len(parts) == 3 and parts[0] == "provider":
                kind = self.kinds.get(parts[1], f"tf{parts[1]}")
                self.uses.add(f"provider:{kind}")
                return M.Call(M.Attr(M.Attr(M.Name(kind), "fn"), parts[2]), [self._t(a, ctx) for a in e.args])
            raise _Todo(f"function {name}")
        statuses = [self.status(a, ctx) for a in e.args]
        unknown = [s == UNKNOWN for s, _ in statuses]
        if any(unknown):
            return self._call_unknown(e, ctx, statuses)
        if name not in KEEP_CALLS and e.args:  # over literals only: the value reads better
            status, value = self.status(e, ctx)
            if status == KNOWN and not find_unknown(value):
                return value_to_model(value)
        out = self._call_known(e, ctx, statuses)
        if out is not None:
            return out
        if name in builtin_catalog():
            return self._catalog(e, ctx)
        status, value = self.status(e, ctx)
        if status == KNOWN and not find_unknown(value):
            return value_to_model(value)
        raise _Todo(f"function {name}() has no Python spelling yet")

    def _catalog(self, e: A.FunctionCall, ctx: Ctx) -> M.Expr:
        self.uses.add("buldoz")
        if e.name == "templatefile":
            args = [self._t(a, ctx) for a in e.args]
            if self.module_dir is not None and len(args) >= 1:
                self.note("path", "templatefile: the template file is not copied next to the program")
            return M.Call(M.Attr(M.Attr(M.Name("buldoz"), "fn"), "templatefile"), args)
        return M.Call(M.Attr(M.Attr(M.Name("buldoz"), "fn"), e.name), [self._t(a, ctx) for a in e.args])

    def _call_unknown(self, e: A.FunctionCall, ctx: Ctx, statuses: list[tuple[str, Any]]) -> M.Expr:
        name, args = e.name, e.args
        # rung 2: string building over unknowns
        if name == "format" and args:
            fstr = self._format(args, ctx)
            if fstr is not None:
                return fstr
        if name == "join" and len(args) == 2 and isinstance(args[1], A.TupleCons) \
                and not self.unknown(args[0], ctx):
            sep = self._t(args[0], ctx)
            parts: list[str | M.Expr] = []
            for i, item in enumerate(args[1].items):
                if i:
                    if not isinstance(sep, M.Lit):
                        raise _Todo("join with a computed separator over values known only at apply")
                    parts.append(str(sep.value))
                parts.append(self._t(item, ctx))
            return M.FStr(parts)
        # shape functions over containers whose shape is known
        whole = [isinstance(v, Unknown) and not v.config for _, v in statuses]
        if not any(whole):
            out = self._call_known(e, ctx, statuses, shape_only=True)
            if out is not None:
                return out
        # rung 3: the built-in catalog
        if name in builtin_catalog():
            if name == "jsonencode":
                self.note("jsonencode", "jsonencode over values known only at apply → buldoz.fn.jsonencode "
                          "(JCS: a one-time diff where no normalizer binds the property)")
            return self._catalog(e, ctx)
        if name in ("sensitive", "nonsensitive"):
            self.uses.add("Output")
            method = "secret" if name == "sensitive" else "unsecret"
            return M.Call(M.Attr(M.Name("Output"), method), [self._t(a, ctx) for a in args])
        if name in ("tostring", "tolist", "toset", "tomap") and len(args) == 1 and name != "toset":
            return self._t(args[0], ctx)
        # rung 5: CEL
        return self._cel(e, ctx)

    def _format(self, args: list[A.Expr], ctx: Ctx) -> M.Expr | None:
        fmt = args[0]
        if not (isinstance(fmt, A.TemplateExpr) and fmt.is_string_literal()):
            return None
        text: str = fmt.parts[0].value  # type: ignore[assignment,attr-defined]
        out: list[str | M.Expr] = []
        pos = 0
        rest = list(args[1:])
        for m in _FMT.finditer(text):
            out.append(text[pos:m.start()])
            pos = m.end()
            verb = m.group(1)
            if verb == "%":
                out.append("%")
                continue
            if verb not in ("s", "d", "v") or not rest:
                return None
            arg = rest.pop(0)
            value = self._t(arg, ctx)
            if verb != "s" and self.static_type(arg, ctx) == "bool" and not self.unknown(arg, ctx):
                self.uses.add("_tf")
                value = M.Call(M.Attr(M.Name("_tf"), "tostring"), [value])
            out.append(value)
        out.append(text[pos:])
        if rest:
            return None
        return _fstr(out)

    def _call_known(self, e: A.FunctionCall, ctx: Ctx, statuses: list[tuple[str, Any]],
                    shape_only: bool = False) -> M.Expr | None:
        """Rung 1, the language: the function's Python spelling, or None.
        ``shape_only``: only functions that rearrange values (some arguments
        hold values known only at apply, inside collections of known shape)."""
        name = e.name
        n = len(e.args)

        def a(i: int) -> M.Expr:
            return self._t(e.args[i], ctx)

        def helper(fn: str, *args: M.Expr) -> M.Expr:
            self.uses.add("_tf")
            return M.Call(M.Attr(M.Name("_tf"), fn), list(args))

        shape = {
            "length": lambda: M.Intr("len", [a(0)]) if n == 1 else None,
            "concat": lambda: M.ListE([M.Spread(a(i)) if not isinstance(e.args[i], A.TupleCons)
                                       else M.Spread(a(i)) for i in range(n)]) if n else None,
            "merge": lambda: self._merge(e, ctx),
            "keys": lambda: M.Intr("keys", [a(0)]) if n == 1 else None,
            "values": lambda: helper("values", a(0)) if n == 1 else None,
            "lookup": lambda: (M.Index(a(0), a(1)) if n == 2 else M.Intr("get", [a(0), a(1), a(2)])) if n in (2, 3)
            else None,
            "element": lambda: helper("element", a(0), a(1)) if n == 2 else None,
            "flatten": lambda: helper("flatten", a(0)) if n == 1 else None,
            "tolist": lambda: a(0) if n == 1 else None,
            "tomap": lambda: a(0) if n == 1 else None,
            "zipmap": lambda: M.Intr("zipmap", [a(0), a(1)]) if n == 2 else None,
            "slice": lambda: M.Intr("slice", [a(0), a(1), a(2)]) if n == 3 else None,
            "reverse": lambda: M.Intr("reverse", [a(0)]) if n == 1 else None,
            "coalesce": lambda: helper("coalesce", *[a(i) for i in range(n)]) if n else None,
            "one": lambda: helper("one", a(0)) if n == 1 else None,
        }
        if name in shape:
            if name == "concat" and n:
                return self._concat(e, ctx)
            return shape[name]()
        if shape_only:
            return None
        known: dict[str, Callable[[], M.Expr | None]] = {
            "lower": lambda: M.Intr("lower", [a(0)]),
            "upper": lambda: M.Intr("upper", [a(0)]),
            "trimspace": lambda: M.Intr("strip", [a(0)]),
            "join": lambda: M.Intr("join", [a(1), a(0)]) if n == 2 else None,
            "split": lambda: M.Intr("split", [a(1), a(0)]),
            "replace": lambda: self._replace(e, ctx),
            "startswith": lambda: M.Intr("startswith", [a(0), a(1)]),
            "endswith": lambda: M.Intr("endswith", [a(0), a(1)]),
            "trimprefix": lambda: M.Intr("removeprefix", [a(0), a(1)]),
            "trimsuffix": lambda: M.Intr("removesuffix", [a(0), a(1)]),
            "chomp": lambda: M.Call(M.Attr(a(0), "rstrip"), [M.Lit("\r\n")]),
            "format": lambda: self._format(e.args, ctx),
            "contains": lambda: M.Intr("contains", [a(0), a(1)]),
            "strcontains": lambda: M.Intr("contains", [a(0), a(1)]),
            "distinct": lambda: helper("distinct", a(0)),
            "compact": lambda: helper("compact", a(0)),
            "toset": lambda: self._toset(e, ctx),
            "tostring": lambda: helper("tostring", a(0)),
            "tonumber": lambda: helper("tonumber", a(0)),
            "tobool": lambda: helper("tobool", a(0)),
            "range": lambda: M.Intr("range", [a(i) for i in range(n)]),
            "sort": lambda: M.Intr("sorted", [a(0)]),
            "index": lambda: M.Call(M.Attr(a(0), "index"), [a(1)]),
            "sum": lambda: M.Intr("sum", [a(0)]),
            "min": lambda: M.Intr("min", [a(i) for i in range(n)]),
            "max": lambda: M.Intr("max", [a(i) for i in range(n)]),
            "abs": lambda: M.Intr("abs", [a(0)]),
            "ceil": lambda: M.Intr("ceil", [a(0)]),
            "floor": lambda: M.Intr("floor", [a(0)]),
            "alltrue": lambda: M.Intr("all", [a(0)]),
            "anytrue": lambda: M.Intr("any", [a(0)]),
            "setunion": lambda: helper("setunion", *[a(i) for i in range(n)]),
            "setintersection": lambda: helper("setintersection", *[a(i) for i in range(n)]),
            "setsubtract": lambda: helper("setsubtract", a(0), a(1)),
            "jsonencode": lambda: helper("jsonencode", a(0)),
            "jsondecode": lambda: M.Intr("json_loads", [a(0)]),
            "basename": lambda: M.Intr("basename", [a(0)]),
            "dirname": lambda: M.Intr("dirname", [a(0)]),
            "file": lambda: self._file(e, ctx),
            "substr": lambda: helper("substr", a(0), a(1), a(2)),
            "title": lambda: helper("title", a(0)),
            "sensitive": lambda: self._secret(e, ctx, "secret"),
            "nonsensitive": lambda: self._secret(e, ctx, "unsecret"),
        }
        fn = known.get(name)
        if fn is None:
            return None
        return fn()

    def _merge(self, e: A.FunctionCall, ctx: Ctx) -> M.Expr:
        items: list[tuple[M.Expr, M.Expr] | M.Spread] = []
        for arg in e.args:
            value = self._t(arg, ctx)
            if isinstance(value, M.DictE):
                items.extend(value.items)  # a literal object: its entries, in place
            else:
                items.append(M.Spread(value))
        return M.DictE(items)

    def _concat(self, e: A.FunctionCall, ctx: Ctx) -> M.Expr:
        items: list[M.Expr] = []
        for arg in e.args:
            value = self._t(arg, ctx)
            if isinstance(value, M.ListE):
                items.extend(value.items)
            else:
                items.append(M.Spread(value))
        return M.ListE(items)

    def _toset(self, e: A.FunctionCall, ctx: Ctx) -> M.Expr:
        status, value = self.status(e, ctx)
        if status == KNOWN and isinstance(value, TfSet) and not find_unknown(value):
            return value_to_model(list(value))  # a set of literals: sorted, without duplicates
        self.uses.add("_tf")
        return M.Call(M.Attr(M.Name("_tf"), "toset"), [self._t(e.args[0], ctx)])

    def _replace(self, e: A.FunctionCall, ctx: Ctx) -> M.Expr | None:
        if len(e.args) != 3:
            return None
        search = e.args[1]
        if isinstance(search, A.TemplateExpr) and search.is_string_literal():
            text = search.parts[0].value  # type: ignore[attr-defined]
            if isinstance(text, str) and len(text) > 1 and text.startswith("/") and text.endswith("/"):
                self.uses.add("_tf")
                return M.Call(M.Attr(M.Name("_tf"), "replace"), [self._t(a, ctx) for a in e.args])
            return M.Intr("replace", [self._t(a, ctx) for a in e.args])
        self.uses.add("_tf")
        return M.Call(M.Attr(M.Name("_tf"), "replace"), [self._t(a, ctx) for a in e.args])

    def _file(self, e: A.FunctionCall, ctx: Ctx) -> M.Expr:
        self.note("path", "file(): the file is read at synth, relative to the program; it is not copied")
        return M.Intr("read_text", [self._t(e.args[0], ctx)])

    def _secret(self, e: A.FunctionCall, ctx: Ctx, method: str) -> M.Expr:
        self.uses.add("Output")
        return M.Call(M.Attr(M.Name("Output"), method), [self._t(a, ctx) for a in e.args])

    # ---------------------------------------------------------------- CEL (rung 5)

    def _cel(self, e: A.Expr, ctx: Ctx) -> M.Expr:
        env: dict[str, M.Expr] = {}
        writer = _CelWriter(self, ctx, env)
        writer.top = e
        src = writer.write(e)
        self.uses.add("cel")
        return M.Call(M.Name("cel"), [M.Lit(src)], list(env.items()))


class _CelWriter:
    """An HCL expression over values known only at apply as CEL source (12 §
    B3): operators, conditionals, literals and the string functions CEL's
    extensions have; each reference becomes an ``env`` binding."""

    def __init__(self, tr: Translator, ctx: Ctx, env: dict[str, M.Expr]):
        self.tr, self.ctx, self.env = tr, ctx, env
        self.top: A.Expr | None = None  # never bound whole (it is what is being written)

    def bind(self, e: A.Expr) -> str:
        value = self.tr._t(e, self.ctx)
        for name, bound in self.env.items():
            if bound is value:
                return name
        base = "v"
        if isinstance(e, (A.ScopeTraversal, A.RelativeTraversal)) and e.steps:
            last = e.steps[-1]
            if isinstance(last, A.Attr):
                base = _ident(last.name) or "v"
        elif isinstance(e, A.ScopeTraversal):
            base = _ident(e.root) or "v"
        name = base
        n = 2
        while name in self.env or name in ("in", "true", "false", "null"):
            name = f"{base}{n}"
            n += 1
        self.env[name] = value
        return name

    def write(self, e: A.Expr) -> str:
        match e:
            case A.Literal(value=v):
                return _cel_literal(v)
            case A.TemplateExpr(parts=parts):
                pieces = []
                for p in parts:
                    if isinstance(p, A.Literal) and isinstance(p.value, str):
                        pieces.append(_cel_literal(p.value))
                    else:
                        inner = self.write(p)
                        pieces.append(inner if self.tr.static_type(p, self.ctx) == "string" else f"string({inner})")
                return " + ".join(pieces) if pieces else '""'
            case A.TemplateWrap(wrapped=w) | A.Parens(expr=w):
                return f"({self.write(w)})" if isinstance(e, A.Parens) else self.write(w)
            case A.ScopeTraversal() | A.RelativeTraversal() | A.Splat():
                return self.bind(e)
            case A.Index(collection=c, key=k):
                if self.tr.unknown(k, self.ctx):
                    return f"{self.write(c)}[{self.write(k)}]"
                return self.bind(e)
            case A.Conditional(cond=c, true=t, false=f):
                return f"{self.write(c)} ? {self.write(t)} : {self.write(f)}"
            case A.BinaryOp(op=op, lhs=lhs, rhs=rhs):
                return f"{self.write(lhs)} {op} {self.write(rhs)}"
            case A.UnaryOp(op=op, operand=x):
                return f"{op}{self.write(x)}"
            case A.TupleCons(items=items):
                return "[" + ", ".join(self.write(i) for i in items) + "]"
            case A.ObjectCons(items=items):
                parts = []
                for key, value in items:
                    name = key.literal_name()
                    k = _cel_literal(name) if name is not None else self.write(key.wrapped)
                    parts.append(f"{k}: {self.write(value)}")
                return "{" + ", ".join(parts) + "}"
            case A.FunctionCall(name=name, args=args):
                if not self.tr.unknown(e, self.ctx) and e is not self.top:
                    return self.bind(e)
                w = [self.write(x) for x in args]
                spelled = {
                    "length": lambda: f"size({w[0]})",
                    "lower": lambda: f"{w[0]}.lowerAscii()",
                    "upper": lambda: f"{w[0]}.upperAscii()",
                    "join": lambda: f"{w[1]}.join({w[0]})",
                    "split": lambda: f"{w[1]}.split({w[0]})",
                    "replace": lambda: f"{w[0]}.replace({w[1]}, {w[2]})",
                    "startswith": lambda: f"{w[0]}.startsWith({w[1]})",
                    "endswith": lambda: f"{w[0]}.endsWith({w[1]})",
                    "contains": lambda: f"{w[1]} in {w[0]}",
                    "strcontains": lambda: f"{w[0]}.contains({w[1]})",
                    "tostring": lambda: f"string({w[0]})",
                    "trimspace": lambda: f"{w[0]}.trim()",
                    "element": lambda: f"{w[0]}[{w[1]}]",
                    "lookup": lambda: f"({w[1]} in {w[0]} ? {w[0]}[{w[1]}] : {w[2]})" if len(w) == 3 else None,
                }
                fn = spelled.get(name)
                text = fn() if fn else None
                if text is None:
                    raise _Todo(f"{name}() over values known only at apply")
                return text
        raise _Todo(f"{type(e).__name__} over values known only at apply")


def _is_null(e: A.Expr) -> bool:
    return isinstance(e, A.Literal) and e.value is None


def _fstr(parts: list[str | M.Expr]) -> M.Expr:
    """An f-string from its parts: literal strings and whole numbers merged
    into the text; a plain string when nothing is left to interpolate."""
    merged: list[str | M.Expr] = []
    for p in parts:
        if isinstance(p, M.Lit) and (isinstance(p.value, str) or (isinstance(p.value, int)
                                                                   and not isinstance(p.value, bool))):
            p = str(p.value)
        if isinstance(p, str):
            if not p:
                continue
            if merged and isinstance(merged[-1], str):
                merged[-1] += p
                continue
        merged.append(p)
    if all(isinstance(p, str) for p in merged):
        return M.Lit("".join(merged))  # type: ignore[arg-type]
    return M.FStr(merged)


def _literal_only(e: A.Expr) -> bool:
    """No reference and no function call: an expression over literals."""
    return not any(isinstance(n, (A.ScopeTraversal, A.FunctionCall, A.Splat, A.ForExpr)) for n in A.walk(e))


def _cel_literal(v: Any) -> str:
    import json

    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    return num.format_number(v)


def _ident(name: str) -> str:
    from .naming import identifier

    return identifier(name) or "x"


def value_to_model(v: Any) -> M.Expr:
    """A value known at convert time as a literal."""
    if isinstance(v, dict):
        return M.DictE([(M.Lit(k), value_to_model(x)) for k, x in v.items()])
    if isinstance(v, list):
        return M.ListE([value_to_model(x) for x in v])
    if isinstance(v, Unknown):
        raise ValueError("unknown value")
    return M.Lit(v)


# statuses re-exported for the lowering
__all__ += ["CONFIG", "ERROR", "KNOWN", "UNKNOWN"]
