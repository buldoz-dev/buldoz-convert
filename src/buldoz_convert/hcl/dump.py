"""The normalized syntax tree the parser fidelity oracle compares.

``oracle/main.go`` writes the same form from hashicorp/hcl/v2's parse; CI
runs both over the parser corpus and compares them file by file
(``tests/test_oracle.py``). The form keeps what an expression means and drops
how it was spelled:

- body: ``{"attrs": {name: expr}, "blocks": [{"type", "labels", "body"}]}``;
- literals: ``{"str": s}``, ``{"num": "<decimal>"}``, ``{"bool": b}``,
  ``{"null": true}``; a template of literals only is its ``str``;
- ``{"template": [{"lit": s} | {"interp": expr}]}`` (adjacent literals
  merged, empty ones dropped), ``{"wrap": expr}`` (``"${x}"``),
  ``{"join": for}`` (a ``%{for}`` directive); an ``%{if}`` directive is a
  ``cond`` part;
- ``{"get": source, "steps": [...]}``: every attribute access, index and
  splat from its source (``{"var": name}`` for a variable, ``{"item": true}``
  inside a splat), steps ``{"attr": n}``, ``{"index": expr}``,
  ``{"splat": [steps]}``;
- ``{"call": name, "args": [...], "expand": bool}``, ``{"cond": [c, t, f]}``,
  ``{"op": sym, "args": [...]}`` (unary minus is ``neg``),
  ``{"tuple": [...]}``, ``{"object": [[key, value], ...]}`` (a bare-name key
  is its ``str``), ``{"for": {key, val, coll, kexpr, vexpr, cond, group}}``;
- parentheses are transparent.
"""

from __future__ import annotations

from typing import Any

from ..num import format_number
from . import ast as A

__all__ = ["dump_body", "dump_expr", "format_number"]

Obj = dict[str, Any]


def dump_body(body: A.Body) -> Obj:
    return {
        "attrs": {name: dump_expr(a.expr) for name, a in sorted(body.attributes.items())},
        "blocks": [{"type": b.type, "labels": list(b.labels), "body": dump_body(b.body)} for b in body.blocks],
    }


def _value(v: Any) -> Obj:
    if v is None:
        return {"null": True}
    if isinstance(v, bool):
        return {"bool": v}
    if isinstance(v, str):
        return {"str": v}
    return {"num": format_number(v)}


def _chain(src: Obj, *steps: Any) -> Obj:
    if "get" in src:
        return {"get": src["get"], "steps": [*src["steps"], *steps]}
    return {"get": src, "steps": list(steps)}


def _steps(steps: list[A.Step]) -> list[Obj]:
    return [{"attr": s.name} if isinstance(s, A.Attr) else {"index": _value(s.key)} for s in steps]


def _parts(exprs: list[A.Expr]) -> list[Obj]:
    out: list[Obj] = []
    for e in exprs:
        if isinstance(e, A.Literal) and isinstance(e.value, str):
            if not e.value:
                continue
            if out and "lit" in out[-1]:
                out[-1] = {"lit": out[-1]["lit"] + e.value}
            else:
                out.append({"lit": e.value})
            continue
        out.append({"interp": dump_expr(e)})
    return out


def _opt(e: A.Expr | None) -> Obj | None:
    return None if e is None else dump_expr(e)


def dump_expr(e: A.Expr) -> Obj:
    match e:
        case A.Literal(value=v):
            return _value(v)
        case A.TemplateExpr(parts=parts):
            p = _parts(parts)
            if not p:
                return {"str": ""}
            if len(p) == 1 and "lit" in p[0]:
                return {"str": p[0]["lit"]}
            return {"template": p}
        case A.TemplateWrap(wrapped=w):
            return {"wrap": dump_expr(w)}
        case A.TemplateJoin(tuple=t):
            return {"join": dump_expr(t)}
        case A.Parens(expr=inner):
            return dump_expr(inner)
        case A.ScopeTraversal(root=root, steps=steps):
            return {"get": {"var": root}, "steps": _steps(steps)}
        case A.RelativeTraversal(source=s, steps=steps):
            return _chain(dump_expr(s), *_steps(steps))
        case A.Index(collection=c, key=k):
            return _chain(dump_expr(c), {"index": dump_expr(k)})
        case A.AnonSymbol():
            return {"item": True}
        case A.Splat(source=s, each=each):
            d = dump_expr(each)
            if "get" in d and d["get"] == {"item": True}:
                steps = d["steps"]
            elif d == {"item": True}:
                steps = []
            else:
                steps = [{"each": d}]
            return _chain(dump_expr(s), {"splat": steps})
        case A.FunctionCall(name=name, args=args, expand_final=expand):
            return {"call": name, "args": [dump_expr(a) for a in args], "expand": expand}
        case A.Conditional(cond=c, true=t, false=f):
            return {"cond": [dump_expr(c), dump_expr(t), dump_expr(f)]}
        case A.BinaryOp(op=op, lhs=lhs, rhs=rhs):
            return {"op": op, "args": [dump_expr(lhs), dump_expr(rhs)]}
        case A.UnaryOp(op=op, operand=x):
            return {"op": "neg" if op == "-" else op, "args": [dump_expr(x)]}
        case A.TupleCons(items=items):
            return {"tuple": [dump_expr(i) for i in items]}
        case A.ObjectCons(items=items):
            return {"object": [[dump_expr(k), dump_expr(v)] for k, v in items]}
        case A.ObjectKey():
            name = e.literal_name()
            return {"str": name} if name is not None else dump_expr(e.wrapped)
        case A.ForExpr():
            return {"for": {"key": e.key_var, "val": e.val_var, "coll": dump_expr(e.coll),
                            "kexpr": _opt(e.key_expr), "vexpr": dump_expr(e.val_expr),
                            "cond": _opt(e.cond), "group": e.group}}
    return {"unsupported": type(e).__name__}
