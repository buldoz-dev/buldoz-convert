"""The program model (tf-convert § Pipeline: lower → print): the converter's
own small, language-neutral AST. It holds declarations, loops,
conditionals, calls, literals, references, f-string parts and comments;
the printers (Python now, TypeScript with build step C7) are its only
language-specific code. It is not the IR: the IR comes from running the
generated program.

Operations a language spells its own way (``len(x)`` / ``x.length``,
``{**a, **b}`` / ``{...a, ...b}``) are ``Intr`` nodes, named in
``INTRINSICS``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

__all__ = ["INTRINSICS", "Assign", "Attr", "Blank", "Call", "ClassDef", "Comment", "Comp", "Cond", "DataclassDef",
           "DictE", "Expr", "ExprStmt", "FStr", "For", "FuncDef", "If", "Index", "Intr", "Lit", "ListE", "Name", "Op",
           "Param", "Program", "Raise", "Return", "SourceFile", "Spread", "Stmt", "Todo", "Unary", "has_todo",
           "walk_expr"]


# ---------------------------------------------------------------- expressions


class Expr:
    pass


@dataclass(eq=False)
class Lit(Expr):
    value: Any  # str | int | float | bool | None


@dataclass(eq=False)
class Name(Expr):
    id: str


@dataclass(eq=False)
class Attr(Expr):
    obj: Expr
    name: str


@dataclass(eq=False)
class Index(Expr):
    obj: Expr
    key: Expr


@dataclass(eq=False)
class Call(Expr):
    func: Expr
    args: list[Expr] = field(default_factory=list)
    kwargs: list[tuple[str, Expr]] = field(default_factory=list)


@dataclass(eq=False)
class FStr(Expr):
    parts: list[str | Expr]


@dataclass(eq=False)
class Spread(Expr):
    """``*x`` in a list, ``**x`` in a dict."""

    value: Expr


@dataclass(eq=False)
class ListE(Expr):
    items: list[Expr]


@dataclass(eq=False)
class DictE(Expr):
    items: list[tuple[Expr, Expr] | Spread]


@dataclass(eq=False)
class Op(Expr):
    op: str  # and or == != < <= > >= + - * / % in
    lhs: Expr
    rhs: Expr


@dataclass(eq=False)
class Unary(Expr):
    op: str  # not, -
    operand: Expr


@dataclass(eq=False)
class Cond(Expr):
    cond: Expr
    then: Expr
    orelse: Expr


@dataclass(eq=False)
class Comp(Expr):
    """A comprehension: ``[elt for vars in iter if cond]`` or, with ``key``,
    ``{key: elt for …}``."""

    elt: Expr
    vars: list[str]
    iter: Expr
    cond: Expr | None = None
    key: Expr | None = None


@dataclass(eq=False)
class Intr(Expr):
    """A language intrinsic (``INTRINSICS``)."""

    name: str
    args: list[Expr]


@dataclass(eq=False)
class Todo(Expr):
    """A value the converter cannot write (tf-convert ladder rung 7): the
    original expression and why; ``None`` at run time (``_tf.todo``)."""

    text: str
    reason: str


INTRINSICS = {
    "len": "length of a string, list or map",
    "lower": "lower case",
    "upper": "upper case",
    "strip": "trimspace",
    "join": "join(list, sep)",
    "split": "split(string, sep)",
    "replace": "replace(string, old, new): literal substrings",
    "startswith": "startswith(string, prefix)",
    "endswith": "endswith(string, suffix)",
    "removeprefix": "trimprefix",
    "removesuffix": "trimsuffix",
    "keys": "sorted keys of a map",
    "get": "get(map, key, default)",
    "contains": "contains(collection, value)",
    "slice": "slice(list, start, end)",
    "reverse": "reverse(list)",
    "sorted": "sorted(list)",
    "range": "range(…) as a list",
    "zipmap": "zipmap(keys, values)",
    "abs": "abs",
    "min": "min(…)",
    "max": "max(…)",
    "sum": "sum(list)",
    "all": "alltrue",
    "any": "anytrue",
    "ceil": "ceil",
    "floor": "floor",
    "basename": "basename",
    "dirname": "dirname",
    "json_loads": "jsondecode",
    "read_text": "file()",
    "module_dir": "path.module: the directory of the file",
    "cwd": "path.cwd",
    "list_of": "a single value as a list ([x], or [] when null)",
}


# ---------------------------------------------------------------- statements


class Stmt:
    pass


@dataclass(eq=False)
class Comment(Stmt):
    lines: list[str]


@dataclass(eq=False)
class Blank(Stmt):
    pass


@dataclass(eq=False)
class Assign(Stmt):
    target: Expr
    value: Expr
    comments: list[str] = field(default_factory=list)  # printed above the statement


@dataclass(eq=False)
class ExprStmt(Stmt):
    value: Expr
    comments: list[str] = field(default_factory=list)


@dataclass(eq=False)
class For(Stmt):
    vars: list[str]
    iter: Expr
    body: list[Stmt]
    comments: list[str] = field(default_factory=list)


@dataclass(eq=False)
class If(Stmt):
    cond: Expr
    body: list[Stmt]
    comments: list[str] = field(default_factory=list)


@dataclass(eq=False)
class Raise(Stmt):
    message: Expr


@dataclass(eq=False)
class Return(Stmt):
    value: Expr


@dataclass(eq=False)
class Param:
    name: str
    default: Expr | None = None
    annotation: str | None = None


@dataclass(eq=False)
class ClassDef(Stmt):
    """A component class: ``__init__(self, resource_name, *, params…, opts)``."""

    name: str
    base: Expr
    doc: str
    params: list[Param]
    body: list[Stmt]


@dataclass(eq=False)
class DataclassDef(Stmt):
    name: str
    doc: str
    fields: list[str]


@dataclass(eq=False)
class FuncDef(Stmt):
    name: str
    doc: str
    params: list[Param]  # keyword-only
    body: list[Stmt]
    returns: str | None = None


@dataclass(eq=False)
class SourceFile:
    """One file of the program: its path, docstring, imports, statements."""

    path: str
    doc: str
    body: list[Stmt]
    imports: set[tuple[str, str | None]] = field(default_factory=set)  # (module, name) or (module, None)


@dataclass(eq=False)
class Program:
    files: list[SourceFile]


def walk_expr(e: Expr):
    """Every expression node under ``e`` (included)."""
    yield e
    match e:
        case Attr(obj=o) | Spread(value=o) | Unary(operand=o):
            yield from walk_expr(o)
        case Index(obj=o, key=k):
            yield from walk_expr(o)
            yield from walk_expr(k)
        case Call(func=f, args=args, kwargs=kwargs):
            yield from walk_expr(f)
            for a in args:
                yield from walk_expr(a)
            for _, v in kwargs:
                yield from walk_expr(v)
        case FStr(parts=parts):
            for p in parts:
                if isinstance(p, Expr):
                    yield from walk_expr(p)
        case ListE(items=items):
            for i in items:
                yield from walk_expr(i)
        case DictE(items=items):
            for item in items:
                if isinstance(item, Spread):
                    yield from walk_expr(item)
                else:
                    yield from walk_expr(item[0])
                    yield from walk_expr(item[1])
        case Op(lhs=lhs, rhs=rhs):
            yield from walk_expr(lhs)
            yield from walk_expr(rhs)
        case Cond(cond=c, then=t, orelse=f):
            yield from walk_expr(c)
            yield from walk_expr(t)
            yield from walk_expr(f)
        case Comp(elt=elt, iter=it, cond=c, key=k):
            for x in (k, elt, it, c):
                if x is not None:
                    yield from walk_expr(x)
        case Intr(args=args):
            for a in args:
                yield from walk_expr(a)


def has_todo(e: Expr) -> bool:
    return any(isinstance(x, Todo) for x in walk_expr(e))
