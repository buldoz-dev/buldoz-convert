"""HCL native syntax tree (the configuration language of Terraform and OpenTofu).

The node set mirrors hashicorp/hcl/v2's ``hclsyntax`` on purpose, so that its
evaluation rules (templates, traversals, splats) carry over one to one and the
fidelity oracle (``oracle/``, ``buldoz_convert.hcl.dump``) compares like with
like:

- an attribute access or a literal index on a variable extends a
  ``ScopeTraversal``; on anything else, a ``RelativeTraversal``; an index
  whose key is not a literal is an ``Index``;
- ``[*]`` (full splat) applies every following step to each element;
  ``.*`` (attribute-only splat) only the attribute steps right after it;
- a template that is a single interpolation (``"${x}"``) is a
  ``TemplateWrap`` (its value is ``x``'s, unconverted); an ``%{if}`` directive
  is a ``Conditional`` of two templates, a ``%{for}`` a ``TemplateJoin`` of a
  ``ForExpr``.

Every node carries its source ``Range``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..num import Number


@dataclass(frozen=True)
class Range:
    """A source range: 1-based line and column (in bytes), and byte offsets."""

    file: str
    line: int
    col: int
    end_line: int
    end_col: int
    start_byte: int = 0
    end_byte: int = 0

    def __str__(self) -> str:
        return f"{self.file}:{self.line}"


NO_RANGE = Range("", 0, 0, 0, 0)


# ---------------------------------------------------------------- expressions


@dataclass(eq=False)
class Expr:
    rng: Range = field(default=NO_RANGE, kw_only=True, repr=False)


@dataclass(eq=False)
class Literal(Expr):
    """A string, number (``int``, or a ``Fraction`` when not whole: ``num``), bool or null."""

    value: str | Number | bool | None


@dataclass(eq=False)
class TemplateExpr(Expr):
    """A string template: its parts are literals and any expressions."""

    parts: list[Expr]

    def is_string_literal(self) -> bool:
        return len(self.parts) == 1 and isinstance(self.parts[0], Literal) and isinstance(self.parts[0].value, str)


@dataclass(eq=False)
class TemplateWrap(Expr):
    """``"${x}"``: the value of ``x`` itself."""

    wrapped: Expr


@dataclass(eq=False)
class TemplateJoin(Expr):
    """A ``%{for}`` directive: the strings its ``ForExpr`` gives, joined."""

    tuple: ForExpr


@dataclass(eq=False)
class Attr:
    name: str


@dataclass(eq=False)
class IndexStep:
    key: str | Number


Step = Attr | IndexStep


@dataclass(eq=False)
class ScopeTraversal(Expr):
    """``var.x``, ``aws_s3_bucket.logs.arn``, ``each.value[0]``: a root name and steps."""

    root: str
    steps: list[Step]

    def text(self) -> str:
        out = self.root
        for s in self.steps:
            out += f".{s.name}" if isinstance(s, Attr) else f"[{s.key!r}]"
        return out


@dataclass(eq=False)
class RelativeTraversal(Expr):
    source: Expr
    steps: list[Step]


@dataclass(eq=False)
class Index(Expr):
    collection: Expr
    key: Expr


@dataclass(eq=False)
class AnonSymbol(Expr):
    """The element a splat's ``each`` is evaluated with."""


@dataclass(eq=False)
class Splat(Expr):
    source: Expr
    each: Expr
    item: AnonSymbol
    attr_only: bool = False


@dataclass(eq=False)
class FunctionCall(Expr):
    name: str  # may be namespaced: provider::aws::arn_parse
    args: list[Expr]
    expand_final: bool = False


@dataclass(eq=False)
class Conditional(Expr):
    cond: Expr
    true: Expr
    false: Expr


@dataclass(eq=False)
class BinaryOp(Expr):
    op: str  # || && == != < > <= >= + - * / %
    lhs: Expr
    rhs: Expr


@dataclass(eq=False)
class UnaryOp(Expr):
    op: str  # "-" or "!"
    operand: Expr


@dataclass(eq=False)
class TupleCons(Expr):
    items: list[Expr]


@dataclass(eq=False)
class ObjectKey(Expr):
    """An object constructor key: a bare name (``foo = 1``) is the string
    ``"foo"`` unless parenthesized (``(foo) = 1``)."""

    wrapped: Expr
    force_non_literal: bool = False

    def literal_name(self) -> str | None:
        if self.force_non_literal:
            return None
        w = self.wrapped
        if isinstance(w, ScopeTraversal) and not w.steps:
            return w.root
        if isinstance(w, Literal) and (w.value is None or isinstance(w.value, bool)):
            return {None: "null", True: "true", False: "false"}[w.value]
        return None


@dataclass(eq=False)
class ObjectCons(Expr):
    items: list[tuple[ObjectKey, Expr]]


@dataclass(eq=False)
class ForExpr(Expr):
    key_var: str | None
    val_var: str
    coll: Expr
    key_expr: Expr | None  # None: a tuple for
    val_expr: Expr
    cond: Expr | None = None
    group: bool = False


@dataclass(eq=False)
class Parens(Expr):
    expr: Expr


# ---------------------------------------------------------------- structure


@dataclass(eq=False)
class Attribute:
    name: str
    expr: Expr
    rng: Range


@dataclass(eq=False)
class Block:
    type: str
    labels: list[str]
    body: Body
    rng: Range


@dataclass(eq=False)
class Body:
    attributes: dict[str, Attribute]
    blocks: list[Block]
    rng: Range = NO_RANGE

    def blocks_of(self, type_: str) -> list[Block]:
        return [b for b in self.blocks if b.type == type_]


@dataclass(frozen=True)
class Comment:
    text: str
    rng: Range


@dataclass(eq=False)
class File:
    name: str
    body: Body
    comments: list[Comment]
    source: bytes

    def text(self, rng: Range) -> str:
        """The source text of a range of this file."""
        return self.source[rng.start_byte:rng.end_byte].decode("utf-8", "replace")


def walk(expr: Expr):
    """Every expression node under ``expr`` (included), depth first."""
    yield expr
    match expr:
        case TemplateExpr(parts=parts):
            for p in parts:
                yield from walk(p)
        case TemplateWrap(wrapped=w) | Parens(expr=w) | UnaryOp(operand=w):
            yield from walk(w)
        case TemplateJoin(tuple=t):
            yield from walk(t)
        case RelativeTraversal(source=s):
            yield from walk(s)
        case Index(collection=c, key=k):
            yield from walk(c)
            yield from walk(k)
        case Splat(source=s, each=e):
            yield from walk(s)
            yield from walk(e)
        case FunctionCall(args=args) | TupleCons(items=args):
            for a in args:
                yield from walk(a)
        case Conditional(cond=c, true=t, false=f):
            yield from walk(c)
            yield from walk(t)
            yield from walk(f)
        case BinaryOp(lhs=lhs, rhs=rhs):
            yield from walk(lhs)
            yield from walk(rhs)
        case ObjectCons(items=items):
            for k, v in items:
                yield from walk(k)
                yield from walk(v)
        case ObjectKey(wrapped=w):
            yield from walk(w)
        case ForExpr(coll=c, key_expr=k, val_expr=v, cond=cond):
            yield from walk(c)
            if k is not None:
                yield from walk(k)
            yield from walk(v)
            if cond is not None:
                yield from walk(cond)
