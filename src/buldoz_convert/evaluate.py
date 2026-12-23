"""Partial evaluation (tf-convert § Partial evaluation).

Every expression gets one of three statuses:

- **known**: a value computed at convert time (``"jobs-${"x"}"``);
- **config**: known at synth through ``Config``: it reads a variable (or
  ``terraform.workspace``, or a loop variable: ``count.index``, ``each``).
  When the variable has a value at convert time (``terraform.tfvars``, its
  default) the value is computed too, so classification can use it, and the
  status still says the program will read configuration;
- **unknown**: it depends on a resource attribute, a data source, or
  ``timestamp()``-like functions: not known before apply.

The evaluator follows HCL's rules (traversals, splats, for expressions,
templates, conditionals) and cty's conversions; functions are
``functions.FUNCTIONS``. Unknowns propagate the way cty's do: an unknown
element leaves a list's length known, an unknown condition makes the whole
conditional unknown.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

from . import num
from .config import Config, Module, ModuleCall, Resource
from .functions import FUNCTIONS, NONDETERMINISTIC, FnContext
from .hcl import ast as A
from .values import (
    EvalError,
    TfSet,
    Unknown,
    _UnknownSet,
    find_unknown,
    to_bool,
    to_list,
    to_map,
    to_number,
    to_set,
    to_string,
    type_name,
)

__all__ = ["CONFIG", "ERROR", "KNOWN", "UNKNOWN", "Evaluator", "Result", "Scope", "convert_type",
           "for_each_items", "render_template_text", "result_of"]

KNOWN, CONFIG, UNKNOWN, ERROR = "known", "config", "unknown", "error"
_MISSING = object()

# Functions valid in Terraform that this evaluator leaves unevaluated (not
# implemented at convert time: the expression stays as written).
NOT_EVALUATED = frozenset({"yamlencode", "yamldecode", "base64gzip", "textencodebase64", "textdecodebase64",
                           "templatestring", "abspath", "pathexpand", "ephemeralasnull", "issensitive", "type",
                           "filebase64gzip"})


@dataclass
class Result:
    value: Any
    status: str
    reads: frozenset[str] = frozenset()  # var.x, terraform.workspace, count.index, each
    refs: frozenset[str] = frozenset()  # what the unknown parts depend on
    error: str | None = None

    @property
    def known_value(self) -> bool:
        """The value is wholly computed (status known or config)."""
        return self.status in (KNOWN, CONFIG) and not find_unknown(self.value)


@dataclass
class _Trace:
    reads: set[str] = field(default_factory=set)


@dataclass(eq=False)
class Scope:
    """What names mean in one module instance."""

    module: Module
    variables: dict[str, tuple[Any, frozenset[str]]]  # value, and the reads it came from
    path_module: str = "."
    count_index: Any = _MISSING
    each: tuple[Any, Any] | None = None
    self_value: Any = _MISSING
    locals_cache: dict[str, tuple[Any, frozenset[str]]] = field(default_factory=dict)
    locals_busy: set[str] = field(default_factory=set)
    modules_cache: dict[str, Any] = field(default_factory=dict)
    parent: Scope | None = None

    def with_instance(self, count_index: Any = _MISSING, each: tuple[Any, Any] | None = None,
                      self_value: Any = _MISSING) -> Scope:
        """The same module instance, with a resource's ``count.index``/``each``/``self``."""
        s = Scope(self.module, self.variables, self.path_module, count_index, each, self_value,
                  self.locals_cache, self.locals_busy, self.modules_cache, self.parent)
        return s


class Evaluator:
    def __init__(self, config: Config, base_dir: Path | None = None, workspace: str = "default"):
        self.config = config
        self.fn_ctx = FnContext(base_dir or config.root.path)
        self.workspace = workspace

    # ---------------------------------------------------------------- scopes

    def root_scope(self) -> Scope:
        m = self.config.root
        root = Scope(m, {}, ".")
        for name, var in m.variables.items():
            reads = frozenset({f"var.{name}"})
            if name in self.config.tfvars:
                value = self._quiet(self.config.tfvars[name].expr, root)
            elif var.default is not None:
                value = self._quiet(var.default, root)
            else:
                value = Unknown({f"var.{name}"}, config=True)
            root.variables[name] = (self._typed(value, var.type, root), reads)
        return root

    def module_scope(self, parent: Scope, call: ModuleCall, count_index: Any = _MISSING,
                     each: tuple[Any, Any] | None = None) -> Scope | None:
        """The scope of a local module call's instance, its variables from the call's inputs."""
        child = parent.module.children.get(call.name)
        if child is None:
            return None
        inst = parent.with_instance(count_index, each)
        rel = child.rel
        scope = Scope(child, {}, rel, parent=parent)
        for name, var in child.variables.items():
            if name in call.inputs:
                trace = _Trace()
                value = self._safe(call.inputs[name].expr, inst, trace)
                reads = frozenset(trace.reads)
            elif var.default is not None:
                value, reads = self._quiet(var.default, scope), frozenset()
            else:
                value, reads = Unknown({f"module.{call.name}.var.{name}"}, config=True), frozenset()
            scope.variables[name] = (self._typed(value, var.type, scope), reads)
        return scope

    def _quiet(self, expr: A.Expr, scope: Scope) -> Any:
        return self._safe(expr, scope, _Trace())

    def _safe(self, expr: A.Expr, scope: Scope, trace: _Trace) -> Any:
        try:
            return self.eval(expr, scope, {}, trace)
        except EvalError as exc:
            return Unknown({f"error:{exc}"}, config=True)

    # ---------------------------------------------------------------- results

    def evaluate(self, expr: A.Expr, scope: Scope, env: dict[str, Any] | None = None) -> Result:
        """Evaluate ``expr`` with its status."""
        trace = _Trace()
        try:
            value = self.eval(expr, scope, dict(env or {}), trace)
        except EvalError as exc:
            return Result(None, ERROR, frozenset(trace.reads), error=str(exc))
        return result_of(value, trace.reads)

    # ---------------------------------------------------------------- expressions

    def eval(self, e: A.Expr, scope: Scope, env: dict[str, Any], trace: _Trace) -> Any:
        match e:
            case A.Literal(value=v):
                return v
            case A.TemplateWrap(wrapped=w):
                return self.eval(w, scope, env, trace)
            case A.TemplateExpr(parts=parts):
                return self._template(parts, scope, env, trace)
            case A.TemplateJoin(tuple=f):
                items = self.eval(f, scope, env, trace)
                if isinstance(items, Unknown):
                    return items
                return self._template([_Value(i) for i in items], scope, env, trace)
            case A.Parens(expr=inner):
                return self.eval(inner, scope, env, trace)
            case A.ScopeTraversal(root=root, steps=steps):
                return self._scope_traversal(root, steps, scope, env, trace, e)
            case A.RelativeTraversal(source=s, steps=steps):
                value = self.eval(s, scope, env, trace)
                for step in steps:
                    value = _step(value, step)
                return value
            case A.Index(collection=c, key=k):
                return _index(self.eval(c, scope, env, trace), self.eval(k, scope, env, trace))
            case A.AnonSymbol():
                return env[_ANON]
            case A.Splat():
                return self._splat(e, scope, env, trace)
            case A.FunctionCall():
                return self._call(e, scope, env, trace)
            case A.Conditional(cond=c, true=t, false=f):
                return self._conditional(c, t, f, scope, env, trace)
            case A.BinaryOp(op=op, lhs=lhs, rhs=rhs):
                return self._binary(op, lhs, rhs, scope, env, trace)
            case A.UnaryOp(op=op, operand=x):
                v = self.eval(x, scope, env, trace)
                if isinstance(v, Unknown):
                    return v
                if v is None:
                    raise EvalError("Invalid operand: a null value cannot be used as the operand of "
                                    f"{'negation' if op == '-' else 'logical not'}.")
                return num.neg(to_number(v)) if op == "-" else not to_bool(v)  # type: ignore[arg-type]
            case A.TupleCons(items=items):
                return [self.eval(i, scope, env, trace) for i in items]
            case A.ObjectCons(items=items):
                return self._object(items, scope, env, trace)
            case A.ForExpr():
                return self._for(e, scope, env, trace)
            case _Value(value=v):
                return v
        raise EvalError(f"cannot evaluate {type(e).__name__}")

    def _template(self, parts: list[A.Expr], scope: Scope, env: dict[str, Any], trace: _Trace) -> Any:
        out: list[str] = []
        unknowns: list[Unknown] = []
        for p in parts:
            v = self.eval(p, scope, env, trace)
            if isinstance(v, Unknown):
                unknowns.append(v)
                continue
            if v is None:
                raise EvalError("Invalid template interpolation value: the expression result is null. Cannot "
                                "include a null value in a string template.")
            if isinstance(v, list | dict):
                if find_unknown(v):
                    unknowns.extend(find_unknown(v))
                    continue
                raise EvalError(f"Invalid template interpolation value: cannot include a {type_name(v)} value "
                                "in a string template.")
            out.append(to_string(v))  # type: ignore[arg-type]
        if unknowns:
            return Unknown.merge(unknowns)
        return "".join(out)

    def _object(self, items: list[tuple[A.ObjectKey, A.Expr]], scope: Scope, env: dict[str, Any],
                trace: _Trace) -> Any:
        out: dict[str, Any] = {}
        for key, value in items:
            name = key.literal_name()
            k = name if name is not None else self.eval(key.wrapped, scope, env, trace)
            if isinstance(k, Unknown):
                return k
            if k is None:
                raise EvalError("Invalid object key: a null value cannot be used as an object key.")
            out[to_string(k, "object key")] = self.eval(value, scope, env, trace)  # type: ignore[index]
        return out

    def _scope_traversal(self, root: str, steps: list[A.Step], scope: Scope, env: dict[str, Any],
                         trace: _Trace, e: A.Expr) -> Any:
        if root in env:
            value = env[root]
            rest = steps
        else:
            value, rest = self._reference(root, steps, scope, trace, e)
        for step in rest:
            value = _step(value, step)
        return value

    def _reference(self, root: str, steps: list[A.Step], scope: Scope, trace: _Trace,
                   e: A.Expr) -> tuple[Any, list[A.Step]]:
        """The value a reference names, and the steps left to apply."""
        first = steps[0].name if steps and isinstance(steps[0], A.Attr) else None
        m = scope.module
        if root == "var" and first is not None:
            if first not in scope.variables:
                raise EvalError(f'Reference to undeclared input variable: no variable "{first}" has been declared.')
            value, reads = scope.variables[first]
            trace.reads |= reads
            return value, steps[1:]
        if root == "local" and first is not None:
            return self._local(first, scope, trace), steps[1:]
        if root == "count" and first == "index":
            if scope.count_index is _MISSING:
                raise EvalError('Reference to "count" in non-counted context.')
            trace.reads.add("count.index")
            return scope.count_index, steps[1:]
        if root == "each" and first in ("key", "value"):
            if scope.each is None:
                raise EvalError('Reference to "each" in context without for_each.')
            trace.reads.add("each")
            return (scope.each[0] if first == "key" else scope.each[1]), steps[1:]
        if root == "self":
            if scope.self_value is _MISSING:
                raise EvalError('Invalid "self" reference: only in provisioner and connection blocks.')
            return scope.self_value, steps
        if root == "path" and first in ("module", "root", "cwd"):
            return ({"module": scope.path_module, "root": ".", "cwd": "."}[first]), steps[1:]
        if root == "terraform" and first == "workspace":
            trace.reads.add("terraform.workspace")
            return self.workspace, steps[1:]
        if root == "module" and first is not None:
            return self._module_ref(first, scope, trace), steps[1:]
        if root == "data" and first is not None and len(steps) > 1 and isinstance(steps[1], A.Attr):
            address = f"data.{first}.{steps[1].name}"
            if address not in m.resources:
                raise EvalError(f'Reference to undeclared resource: a data resource "{first}" '
                                f'"{steps[1].name}" has not been declared.')
            return self._resource_value(m.resources[address], scope, trace), steps[2:]
        if first is not None:
            address = f"{root}.{first}"
            if address in m.resources:
                return self._resource_value(m.resources[address], scope, trace), steps[1:]
            raise EvalError(f'Reference to undeclared resource: a managed resource "{root}" "{first}" has not '
                            "been declared.")
        raise EvalError(f'Unknown variable: there is no variable named "{root}".')

    def _local(self, name: str, scope: Scope, trace: _Trace) -> Any:
        if name in scope.locals_cache:
            value, reads = scope.locals_cache[name]
            trace.reads |= reads
            return value
        local = scope.module.locals.get(name)
        if local is None:
            raise EvalError(f'Reference to undeclared local value: a local value "{name}" has not been declared.')
        if name in scope.locals_busy:
            raise EvalError(f"Cycle in local values: local.{name} refers to itself.")
        scope.locals_busy.add(name)
        sub = _Trace()
        base = Scope(scope.module, scope.variables, scope.path_module, locals_cache=scope.locals_cache,
                     locals_busy=scope.locals_busy, modules_cache=scope.modules_cache, parent=scope.parent)
        try:
            value = self.eval(local.expr, base, {}, sub)
        finally:
            scope.locals_busy.discard(name)
        scope.locals_cache[name] = (value, frozenset(sub.reads))
        trace.reads |= sub.reads
        return value

    def instances(self, count: A.Expr | None, for_each: A.Expr | None, scope: Scope,
                  trace: _Trace) -> Any:
        """The instance keys of a resource or module call: None (single), a
        list of indexes, a dict key → each.value, or an Unknown."""
        if count is not None:
            n = self.eval(count, scope, {}, trace)
            if isinstance(n, Unknown):
                return n
            if n is None:
                raise EvalError('Invalid count argument: the given "count" argument value is null.')
            n = to_number(n, "count argument")
            if Fraction(n).denominator != 1 or n < 0:  # type: ignore[arg-type]
                raise EvalError("Invalid count argument: the count value must be a whole number, not negative.")
            return list(range(int(n)))  # type: ignore[arg-type]
        if for_each is not None:
            coll = self.eval(for_each, scope, {}, trace)
            return for_each_items(coll)
        return None

    def _resource_value(self, r: Resource, scope: Scope, trace: _Trace) -> Any:
        """A resource reference: an unknown object per instance (attributes are
        known only after apply), in a list (count) or a map (for_each)."""
        inst = self.instances(r.count, r.for_each, scope.with_instance(), _Trace())
        if isinstance(inst, Unknown):
            return Unknown({r.address}) if inst.config else Unknown(inst.refs | {r.address})
        if inst is None:
            return Unknown({r.address})
        if isinstance(inst, list):
            return [Unknown({f"{r.address}[{i}]"}) for i in inst]
        return {k: Unknown({f'{r.address}["{k}"]'}) for k in inst}

    def _module_ref(self, name: str, scope: Scope, trace: _Trace) -> Any:
        call = scope.module.module_calls.get(name)
        if call is None:
            raise EvalError(f'Reference to undeclared module: no module call named "{name}" is declared.')
        if call.kind != "local" or call.name not in scope.module.children:
            return Unknown({f"module.{name}"})
        if name in scope.modules_cache:
            value, reads = scope.modules_cache[name]
            trace.reads |= reads
            return value
        sub = _Trace()
        scope.modules_cache[name] = (Unknown({f"module.{name}"}), frozenset())  # a cycle reads as unknown
        inst = self.instances(call.count, call.for_each, scope.with_instance(), sub)

        def outputs(count_index: Any = _MISSING, each: tuple[Any, Any] | None = None) -> Any:
            child = self.module_scope(scope, call, count_index, each)
            assert child is not None
            out: dict[str, Any] = {}
            for oname, output in child.module.outputs.items():
                if output.expr is None:
                    continue
                out[oname] = self._safe(output.expr, child, sub)
            return out

        if isinstance(inst, Unknown):
            value: Any = Unknown({f"module.{name}"}, config=inst.config)
        elif inst is None:
            value = outputs()
        elif isinstance(inst, list):
            value = [outputs(count_index=i) for i in inst]
        else:
            value = {k: outputs(each=(k, v)) for k, v in inst.items()}
        scope.modules_cache[name] = (value, frozenset(sub.reads))
        trace.reads |= sub.reads
        return value

    def _splat(self, e: A.Splat, scope: Scope, env: dict[str, Any], trace: _Trace) -> Any:
        source = self.eval(e.source, scope, env, trace)
        if isinstance(source, Unknown):
            return source
        if source is None:
            return []
        items = list(source) if isinstance(source, list) else [source]
        out = []
        for item in items:
            sub_env = dict(env)
            sub_env[_ANON] = item
            out.append(self.eval(e.each, scope, sub_env, trace))
        return out

    def _conditional(self, c: A.Expr, t: A.Expr, f: A.Expr, scope: Scope, env: dict[str, Any],
                     trace: _Trace) -> Any:
        cond = self.eval(c, scope, env, trace)
        if isinstance(cond, Unknown):
            # both branches still read what they read
            for branch in (t, f):
                try:
                    self.eval(branch, scope, env, trace)
                except EvalError:
                    pass
            return cond
        if cond is None:
            raise EvalError("Null condition: the condition value is null. Conditions must either be true or "
                            "false.")
        chosen = self.eval(t if to_bool(cond, "condition") else f, scope, env, trace)
        try:
            other = self.eval(f if cond else t, scope, env, _Trace())
        except EvalError:
            return chosen
        # cty unifies the result types: a number and a string give a string
        if _primitive_kind(chosen) and _primitive_kind(other) and _primitive_kind(chosen) != _primitive_kind(other):
            return to_string(chosen)
        return chosen

    def _binary(self, op: str, lhs: A.Expr, rhs: A.Expr, scope: Scope, env: dict[str, Any], trace: _Trace) -> Any:
        a = self.eval(lhs, scope, env, trace)
        if op in ("&&", "||") and not isinstance(a, Unknown) and a is not None:
            av = to_bool(a, "operand")
            if (op == "&&" and av is False) or (op == "||" and av is True):
                self.eval(rhs, scope, env, trace)
                return av
        b = self.eval(rhs, scope, env, trace)
        if op in ("==", "!="):
            if isinstance(a, Unknown) or isinstance(b, Unknown) or find_unknown(a) or find_unknown(b):
                return Unknown.merge(find_unknown(a) + find_unknown(b))
            eq = _tf_equal(a, b)
            return eq if op == "==" else not eq
        if isinstance(a, Unknown) or isinstance(b, Unknown):
            return Unknown.merge([x for x in (a, b) if isinstance(x, Unknown)])
        if a is None or b is None:
            raise EvalError(f"Invalid operand: unsuitable value for {'left' if a is None else 'right'} operand: "
                            "a null value cannot be used in an operator expression.")
        if op in ("&&", "||"):
            av, bv = to_bool(a, "operand"), to_bool(b, "operand")
            return (av and bv) if op == "&&" else (av or bv)
        x, y = to_number(a, "operand"), to_number(b, "operand")
        try:
            match op:
                case "+":
                    return num.add(x, y)  # type: ignore[arg-type]
                case "-":
                    return num.sub(x, y)  # type: ignore[arg-type]
                case "*":
                    return num.mul(x, y)  # type: ignore[arg-type]
                case "/":
                    return num.div(x, y)  # type: ignore[arg-type]
                case "%":
                    return num.mod(x, y)  # type: ignore[arg-type]
                case "<":
                    return Fraction(x) < Fraction(y)  # type: ignore[arg-type]
                case "<=":
                    return Fraction(x) <= Fraction(y)  # type: ignore[arg-type]
                case ">":
                    return Fraction(x) > Fraction(y)  # type: ignore[arg-type]
                case ">=":
                    return Fraction(x) >= Fraction(y)  # type: ignore[arg-type]
        except ZeroDivisionError as exc:
            raise EvalError(f"Operation failed: error while calculating: {exc}.") from None
        raise EvalError(f"unknown operator {op}")

    def _for(self, e: A.ForExpr, scope: Scope, env: dict[str, Any], trace: _Trace) -> Any:
        coll = self.eval(e.coll, scope, env, trace)
        if isinstance(coll, Unknown):
            return coll
        if coll is None:
            raise EvalError("Iteration over null value: a null value cannot be used as the collection in a 'for' "
                            "expression.")
        if isinstance(coll, dict):
            pairs = [(k, coll[k]) for k in sorted(coll, key=lambda s: s.encode("utf-8"))]
        elif isinstance(coll, TfSet):
            pairs = [(v, v) for v in coll]
        elif isinstance(coll, list):
            pairs = list(enumerate(coll))
        else:
            raise EvalError(f"Iteration over non-iterable value: a value of type {type_name(coll)} cannot be used "
                            "as the collection in a 'for' expression.")
        results_list: list[Any] = []
        results_map: dict[str, Any] = {}
        unknowns: list[Unknown] = []
        for k, v in pairs:
            sub = dict(env)
            if e.key_var is not None:
                sub[e.key_var] = k
            sub[e.val_var] = v
            if e.cond is not None:
                keep = self.eval(e.cond, scope, sub, trace)
                if isinstance(keep, Unknown):
                    unknowns.append(keep)
                    continue
                if keep is None:
                    raise EvalError("Condition is null: the value of the 'if' clause must not be null.")
                if not to_bool(keep, "condition"):
                    continue
            value = self.eval(e.val_expr, scope, sub, trace)
            if e.key_expr is None:
                results_list.append(value)
                continue
            key = self.eval(e.key_expr, scope, sub, trace)
            if isinstance(key, Unknown):
                unknowns.append(key)
                continue
            if key is None:
                raise EvalError("Invalid object key: key expression result must not be null.")
            key = to_string(key, "object key")
            if e.group:
                results_map.setdefault(key, []).append(value)
            elif key in results_map:
                raise EvalError(f"Duplicate object key: two different items produced the key {key!r} in this "
                                "'for' expression. If duplicates are expected, use the ellipsis (...) after the "
                                "value expression to enable grouping by key.")
            else:
                results_map[key] = value
        if unknowns:
            return Unknown.merge(unknowns)
        return results_list if e.key_expr is None else results_map

    # ---------------------------------------------------------------- functions

    def _call(self, e: A.FunctionCall, scope: Scope, env: dict[str, Any], trace: _Trace) -> Any:
        name = e.name
        if name in ("try", "can"):
            return self._try_can(e, scope, env, trace)
        args = [self.eval(a, scope, env, trace) for a in e.args]
        if e.expand_final and args:
            last = args.pop()
            if isinstance(last, Unknown):
                return last
            if not isinstance(last, list):
                raise EvalError("Invalid expanding argument value: the expanding argument (indicated by ...) "
                                "must be of a tuple, list, or set type.")
            args.extend(last)
        if "::" in name:
            return Unknown({f"fn:{name}"})
        if name in NONDETERMINISTIC:
            return Unknown({f"fn:{name}"})
        if name in NOT_EVALUATED:
            return Unknown({f"fn:{name}"} | {r for u in find_unknown(args) for r in u.refs},
                           config=all(u.config for u in find_unknown(args)))
        fn = FUNCTIONS.get(name)
        if fn is None:
            raise EvalError(f'Call to unknown function: there is no function named "{name}".')
        if not fn.shape:
            unknowns = [u for a in args for u in find_unknown(a)]
            if unknowns:
                return Unknown.merge(unknowns)
        try:
            return fn.impl(self.fn_ctx, *args) if fn.context else fn.impl(*args)
        except _UnknownSet as exc:
            return exc.unknown
        except TypeError as exc:
            if "positional argument" in str(exc) or "arguments" in str(exc):
                raise EvalError(f'Invalid number of arguments for function "{name}".') from None
            raise
        except (ValueError, ArithmeticError) as exc:
            raise EvalError(f'Call to function "{name}" failed: {exc}.') from None

    def _try_can(self, e: A.FunctionCall, scope: Scope, env: dict[str, Any], trace: _Trace) -> Any:
        if e.name == "can":
            if len(e.args) != 1:
                raise EvalError('Invalid number of arguments for function "can".')
            try:
                v = self.eval(e.args[0], scope, env, trace)
            except EvalError:
                return False
            return Unknown.merge(find_unknown(v)) if find_unknown(v) else True
        if not e.args:
            raise EvalError('Invalid number of arguments for function "try": at least one argument is required.')
        errors = []
        for a in e.args:
            try:
                v = self.eval(a, scope, env, trace)
            except EvalError as exc:
                errors.append(str(exc))
                continue
            if find_unknown(v):
                return Unknown.merge(find_unknown(v))
            return v
        raise EvalError("Error in function call: Call to function \"try\" failed: no expression succeeded: "
                        + "; ".join(errors))

    # ---------------------------------------------------------------- types

    def _typed(self, value: Any, type_expr: A.Expr | None, scope: Scope) -> Any:
        if type_expr is None or isinstance(value, Unknown):
            return value
        try:
            return convert_type(value, type_expr)
        except EvalError:
            return value


_ANON = "\0item"


@dataclass(eq=False)
class _Value(A.Expr):
    """An already-evaluated value in an expression position (a template join's items)."""

    value: Any = None


def result_of(value: Any, reads: set[str] | frozenset[str]) -> Result:
    unknowns = find_unknown(value)
    refs = frozenset(r for u in unknowns for r in u.refs)
    if any(not u.config for u in unknowns):
        status = UNKNOWN
    elif unknowns or reads:
        status = CONFIG
    else:
        status = KNOWN
    return Result(value, status, frozenset(reads), refs)


def for_each_items(coll: Any) -> Any:
    """``for_each``'s instances: a dict key → each.value, or an Unknown."""
    if isinstance(coll, Unknown):
        return coll
    if coll is None:
        raise EvalError('Invalid for_each argument: the given "for_each" argument value is null.')
    if isinstance(coll, dict):
        if find_unknown(list(coll)):
            return Unknown.merge(find_unknown(list(coll)))
        return dict(coll)
    if isinstance(coll, TfSet):
        if find_unknown(list(coll)):
            return Unknown.merge(find_unknown(list(coll)))
        if not all(isinstance(i, str) for i in coll):
            raise EvalError("Invalid for_each set argument: the given \"for_each\" argument value is "
                            "unsuitable: \"for_each\" supports sets of strings only.")
        return {k: k for k in coll}
    if isinstance(coll, list):
        raise EvalError('Invalid for_each argument: the "for_each" argument must be a map, or set of strings, '
                        "and you have provided a value of type tuple.")
    raise EvalError(f'Invalid for_each argument: the "for_each" argument must be a map, or set of strings, '
                    f"and you have provided a value of type {type_name(coll)}.")


def _primitive_kind(v: Any) -> str | None:
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, str):
        return "string"
    if num.is_number(v):
        return "number"
    return None


def _tf_equal(a: Any, b: Any) -> bool:
    from .functions import _equal

    if a is None or b is None:
        return a is None and b is None
    return _equal(a, b)


def _step(value: Any, step: A.Step) -> Any:
    if isinstance(step, A.Attr):
        if isinstance(value, Unknown):
            return Unknown({f"{r}.{step.name}" for r in value.refs} or value.refs, value.config)
        if value is None:
            raise EvalError(f'Attempt to get attribute from null value: this value is null, so it does not have '
                            f'any attributes ("{step.name}").')
        if isinstance(value, dict):
            if step.name not in value:
                raise EvalError(f'Unsupported attribute: this object does not have an attribute named '
                                f'"{step.name}".')
            return value[step.name]
        raise EvalError(f"Unsupported attribute: can't access attributes on a value of type {type_name(value)}.")
    return _index(value, step.key)


def _index(coll: Any, key: Any) -> Any:
    if isinstance(coll, Unknown):
        return coll
    if isinstance(key, Unknown):
        return key
    if coll is None:
        raise EvalError("Attempt to index null value: this value is null, so it does not have any indices.")
    if key is None:
        raise EvalError("Invalid index: can't use a null value as an indexing key.")
    if isinstance(coll, TfSet):
        raise EvalError("Invalid index: elements of a set are identified only by their value and don't have "
                        "any separate index or key to select with, so it's only possible to perform operations "
                        "across all elements of the set.")
    if isinstance(coll, list):
        try:
            k = to_number(key, "index")
        except EvalError:
            raise EvalError("Invalid index: the given key does not identify an element in this collection "
                            "value: a number is required.") from None
        if Fraction(k).denominator != 1 or not 0 <= k < len(coll):  # type: ignore[arg-type]
            raise EvalError("Invalid index: the given key does not identify an element in this collection "
                            "value: the given index is greater than or equal to the length of the collection."
                            if k >= 0 else "Invalid index: the given key does not identify an element in this "
                            "collection value: a negative number is not a valid index for a sequence.")
        return coll[int(k)]  # type: ignore[arg-type]
    if isinstance(coll, dict):
        k = to_string(key, "key")
        if k not in coll:
            raise EvalError(f'Invalid index: the given key does not identify an element in this collection '
                            f'value ("{k}").')
        return coll[k]
    raise EvalError(f"Invalid index: this value does not have any indices (a {type_name(coll)}).")


# ---------------------------------------------------------------- type constraints


def convert_type(value: Any, t: A.Expr) -> Any:
    """Convert a value to a variable's type constraint (string, number, bool,
    list(T), set(T), map(T), object({…}) with optional(T, default),
    tuple([…]), any)."""
    if value is None or isinstance(value, Unknown):
        return value
    match t:
        case A.ScopeTraversal(root=name, steps=[]):
            if name == "string":
                return to_string(value)
            if name == "number":
                return to_number(value)
            if name == "bool":
                return to_bool(value)
            return value
        case A.FunctionCall(name="list", args=[elem]):
            items = to_list(value)
            return [convert_type(i, elem) for i in items or []]
        case A.FunctionCall(name="set", args=[elem]):
            items = to_list(value) or []
            return to_set([convert_type(i, elem) for i in items])
        case A.FunctionCall(name="map", args=[elem]):
            m = to_map(value) or {}
            return {k: convert_type(v, elem) for k, v in m.items()}
        case A.FunctionCall(name="tuple", args=[A.TupleCons(items=elems)]):
            items = to_list(value) or []
            if len(items) != len(elems):
                raise EvalError("tuple length mismatch")
            return [convert_type(i, et) for i, et in zip(items, elems, strict=True)]
        case A.FunctionCall(name="object", args=[A.ObjectCons(items=attrs)]):
            if not isinstance(value, dict):
                raise EvalError("object required")
            out: dict[str, Any] = {}
            for key, at in attrs:
                name = key.literal_name() or ""
                if isinstance(at, A.FunctionCall) and at.name == "optional":
                    inner = at.args[0]
                    if name in value and value[name] is not None:
                        out[name] = convert_type(value[name], inner)
                    elif len(at.args) > 1:
                        out[name] = convert_type(_static_value(at.args[1]), inner)
                    else:
                        out[name] = None
                else:
                    if name not in value:
                        raise EvalError(f'attribute "{name}" is required')
                    out[name] = convert_type(value[name], at)
            return out
    return value


def _static_value(e: A.Expr) -> Any:
    """Literal-only evaluation (``optional()`` defaults)."""
    match e:
        case A.Literal(value=v):
            return v
        case A.TemplateExpr() if e.is_string_literal():
            return e.parts[0].value  # type: ignore[attr-defined]
        case A.TemplateExpr(parts=[]):
            return ""
        case A.TupleCons(items=items):
            return [_static_value(i) for i in items]
        case A.ObjectCons(items=items):
            return {(k.literal_name() or _static_value(k.wrapped)): _static_value(v) for k, v in items}
        case A.UnaryOp(op="-", operand=x):
            return num.neg(_static_value(x))
    return None


# ---------------------------------------------------------------- templatefile


def render_template_text(text: str, name: str, variables: dict[str, Any], ctx: FnContext) -> Any:
    """``templatefile``'s rendering: the file is a bare template whose names are ``variables``."""
    from .hcl.parser import HclSyntaxError, parse_template

    try:
        tmpl = parse_template(text, name)
    except HclSyntaxError as exc:
        raise EvalError(f'Invalid template: {exc}') from None
    for node in A.walk(tmpl):
        if isinstance(node, A.FunctionCall) and node.name == "templatefile":
            raise EvalError("Error in function call: cannot recursively call templatefile from inside "
                            "templatefile call.")
    ev = Evaluator.__new__(Evaluator)
    ev.fn_ctx = ctx
    ev.workspace = "default"
    empty = Scope(Module(Path("."), "."), {})
    value = ev.eval(tmpl, empty, dict(variables), _Trace())
    if isinstance(tmpl, A.TemplateWrap) and not isinstance(value, Unknown):
        return to_string(value)
    return value

