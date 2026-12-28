"""``aws_iam_policy_document`` (tf-convert § Data sources, the
``policy_document`` mechanism): the data source is a pure function of its
arguments, so the program holds the document itself, a dict in IAM's JSON
shape, rendered at convert time by the data source's own rules (hashicorp/aws
``policy_document_data_source.go`` and ``policy_model.go``):

- ``Version`` "2012-10-17" unless given, ``Id`` from ``policy_id``;
- per statement, the provider's key order (Sid, Effect, Action, NotAction,
  Resource, NotResource, Principal, NotPrincipal, Condition), ``Effect``
  "Allow" by default, empty fields left out (an empty ``Sid`` is written
  ``""`` before hashicorp/aws 5.0, from the lock file's version);
- a set (actions, resources, principal identifiers): unique elements, one
  as a string, else sorted in reverse byte order; ``&{`` is IAM's ``${`` in
  resources, identifiers and condition values;
- principals grouped by type (``*``/``*`` alone is ``"*"``); conditions
  grouped by test and variable, values in order, one as a string.

The rules live once, in the helpers the program ships (``templates/_tf.py``,
``policy_*``): the converter runs them on what it knows, a value of the
program standing as an opaque item, and writes a call to the same helper
where only the program can finish (a set of program values, a dynamic block
over a collection, source and override documents: ``_tf.policy_merge``).
A ``dynamic`` block that does not read its iterator and whose ``for_each``
is ``cond ? [x] : []`` is the block under ``cond``. References to ``.json``
and ``.minified_json`` are ``_tf.policy_json(doc)``, Terraform's spelling
of the document. Anything else (an unknown argument, a ``for_each`` known
only at apply, a ``TODO`` in a value) leaves the whole data source a
``TODO``: no placeholder document is ever written.
"""

from __future__ import annotations

import importlib.util
import json
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any

from . import model as M
from .classify import dynamic_iterator
from .evaluate import KNOWN, UNKNOWN
from .exprs import POLICY, Ctx, IterRef, Translator, value_to_model
from .hcl import ast as A
from .naming import identifier
from .values import EvalError, TfSet, find_unknown, to_string

__all__ = ["NotConverted", "PolicyWriter", "legacy_sid"]

DOC_ARGS = frozenset({"version", "policy_id", "source_policy_documents", "override_policy_documents",
                      "source_json", "override_json"})
STATEMENT_ARGS = frozenset({"sid", "effect", "actions", "not_actions", "resources", "not_resources"})
SETS = (("actions", "Action", False), ("not_actions", "NotAction", False), ("resources", "Resource", True),
        ("not_resources", "NotResource", True))
BLOCKS = {"principals": ("Principal", ("type", "identifiers")),
          "not_principals": ("NotPrincipal", ("type", "identifiers")),
          "condition": ("Condition", ("test", "variable", "values"))}


class NotConverted(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@cache
def helpers() -> ModuleType:
    """The program's helpers (``templates/_tf.py``), run by the converter on
    what it knows: one implementation of the rendering rules."""
    path = Path(__file__).parent / "templates" / "_tf.py"
    spec = importlib.util.spec_from_file_location("buldoz_convert._tf_template", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def legacy_sid(version: str | None) -> bool:
    """hashicorp/aws before 5.0 writes ``"Sid": ""`` for a statement without one."""
    try:
        return version is not None and int(version.split(".")[0]) < 5
    except ValueError:
        return False


class _Opaque:
    """A value of the program among convert-time values: the rules keep it in
    place (never sorted, never merged with another)."""

    __slots__ = ("expr",)

    def __init__(self, expr: M.Expr):
        self.expr = expr


def _model(v: Any) -> M.Expr:
    if isinstance(v, _Opaque):
        return v.expr
    if isinstance(v, dict):
        return M.DictE([(M.Lit(k), _model(x)) for k, x in v.items()])
    if isinstance(v, list):
        return M.ListE([_model(x) for x in v])
    return M.Lit(v)


def _strings(v: Any) -> Any:
    """A known value as the strings Terraform's string arguments hold."""
    if isinstance(v, (list, tuple, TfSet)):
        return [_strings(x) for x in v]
    if v is None or isinstance(v, str):
        return v
    try:
        return to_string(v)
    except EvalError as exc:
        raise NotConverted(f"value {v!r} is not a string") from exc


def _vars(e: M.Expr) -> M.Expr:
    """``&{`` → ``${`` in the literal parts of a value of the program."""
    if isinstance(e, M.Lit) and isinstance(e.value, str):
        return M.Lit(e.value.replace("&{", "${"))
    if isinstance(e, M.FStr):
        return M.FStr([p.replace("&{", "${") if isinstance(p, str) else p for p in e.parts])
    return e


def _tf(name: str) -> M.Expr:
    return M.Attr(M.Name("_tf"), name)


def _roots(body: A.Body) -> set[str]:
    """The root names a body's expressions read."""
    out: set[str] = set()
    for a in body.attributes.values():
        for node in A.walk(a.expr):
            if isinstance(node, A.ScopeTraversal):
                out.add(node.root)
    for b in body.blocks:
        out |= _roots(b.body)
    return out


def _toggle(e: A.Expr) -> tuple[A.Expr, bool] | None:
    """``cond ? [x] : []`` (negated for ``cond ? [] : [x]``)."""
    e = e.expr if isinstance(e, A.Parens) else e
    if not isinstance(e, A.Conditional):
        return None
    sizes = [len(x.items) if isinstance(x, A.TupleCons) else None for x in (e.true, e.false)]
    if sizes == [1, 0]:
        return e.cond, False
    if sizes == [0, 1]:
        return e.cond, True
    return None


@dataclass
class _Block:
    """A principals or condition block: its arguments as convert-time values
    (None when only the program can render it), as model expressions, and
    the condition it stands under."""

    names: tuple[str, ...]
    values: dict[str, Any] | None
    exprs: dict[str, M.Expr] = field(default_factory=dict)
    guard: M.Expr | None = None
    spread: M.Expr | None = None  # a dynamic block over a collection: the comprehension of its blocks

    def shaped(self) -> M.Expr:
        return M.DictE([(M.Lit(n), self.exprs[n]) for n in self.names])


class PolicyWriter:
    """One ``aws_iam_policy_document`` body → the document's model expression."""

    def __init__(self, tr: Translator, legacy: bool):
        self.tr = tr
        self.legacy = legacy

    # ---------------------------------------------------------------- values

    def _expr(self, e: A.Expr, ctx: Ctx) -> M.Expr:
        value = self.tr.expr(e, ctx)
        for x in M.walk_expr(value):
            if isinstance(x, M.Todo):
                raise NotConverted(x.reason)
        return value

    def _string(self, attr: A.Attribute | None, ctx: Ctx, default: str | None) -> M.Expr:
        if attr is None:
            return M.Lit(default)
        status, value = self.tr.status(attr.expr, ctx)
        if status == KNOWN and not find_unknown(value):
            return M.Lit(default if value is None else _strings(value))
        return self._expr(attr.expr, ctx)

    def _set(self, e: A.Expr, ctx: Ctx, variables: bool) -> M.Expr | None:
        """A set of strings as the document writes it; None when empty."""
        status, value = self.tr.status(e, ctx)
        if status == KNOWN and not find_unknown(value):
            if value is None:
                return None
            rendered = helpers().policy_values(_strings(list(value)), variables)
            return None if rendered is None else _model(rendered)
        if isinstance(e, A.TupleCons) and len(e.items) == 1:
            item = self._expr(e.items[0], ctx)
            return _vars(item) if variables else item
        self.tr.uses.add("_tf")
        return M.Call(_tf("policy_values"), [self._expr(e, ctx)],
                      [("variables", M.Lit(True))] if variables else [])

    # ---------------------------------------------------------------- the document

    def document(self, body: A.Body, ctx: Ctx) -> M.Expr:
        attrs = body.attributes
        for name, a in attrs.items():
            if name not in DOC_ARGS:
                raise NotConverted(f"argument {name!r} of aws_iam_policy_document")
            if name in ("source_json", "override_json"):
                status, value = self.tr.status(a.expr, ctx)
                if not (status == KNOWN and value in ("", None)):
                    raise NotConverted(f"{name} (hashicorp/aws before 4.0; source_policy_documents and "
                                       "override_policy_documents replace it)")
        items: list[tuple[M.Expr, M.Expr] | M.Spread] = [
            (M.Lit("Version"), self._string(attrs.get("version"), ctx, "2012-10-17"))]
        if "policy_id" in attrs:
            pid = self._string(attrs["policy_id"], ctx, None)
            if not (isinstance(pid, M.Lit) and pid.value in ("", None)):
                items.append((M.Lit("Id"), pid))
        statements = self._statements(body, ctx)
        if statements.items:
            items.append((M.Lit("Statement"), statements))
        doc = M.DictE(items)
        sources = self._documents(attrs.get("source_policy_documents"), ctx)
        overrides = self._documents(attrs.get("override_policy_documents"), ctx)
        if sources is None and overrides is None:
            return doc
        self.tr.uses.add("_tf")
        return M.Call(_tf("policy_merge"), [sources or M.ListE([]), doc, overrides or M.ListE([])])

    def _documents(self, attr: A.Attribute | None, ctx: Ctx) -> M.Expr | None:
        """source_policy_documents / override_policy_documents: each document
        as a dict (another policy document of the program, or JSON known
        here) or the program's JSON text."""
        if attr is None:
            return None
        status, value = self.tr.status(attr.expr, ctx)
        if status == KNOWN and not find_unknown(value):
            if value is None:
                return None
            return M.ListE([self._parsed(v) for v in value])
        if not isinstance(attr.expr, A.TupleCons):
            if status == UNKNOWN:
                raise NotConverted(f"{attr.name}: documents known only at apply")
            return self._expr(attr.expr, ctx)
        out: list[M.Expr] = []
        for item in attr.expr.items:
            doc = self._document_ref(item)
            if doc is not None:
                out.append(doc)
                continue
            status, value = self.tr.status(item, ctx)
            if status == KNOWN and not find_unknown(value):
                out.append(self._parsed(value))
            elif status == UNKNOWN:
                raise NotConverted(f"{attr.name}: a document known only at apply")
            else:
                out.append(self._expr(item, ctx))
        return M.ListE(out)

    def _parsed(self, text: Any) -> M.Expr:
        if not isinstance(text, str):
            raise NotConverted("a source or override document that is not JSON text")
        try:
            return value_to_model(json.loads(text))
        except (ValueError, TypeError) as exc:
            raise NotConverted(f"a source or override document is not JSON: {exc}") from exc

    def _document_ref(self, e: A.Expr) -> M.Expr | None:
        """``data.aws_iam_policy_document.<name>.json`` of a document of the
        program: the document itself (no JSON round trip)."""
        if not (isinstance(e, A.ScopeTraversal) and e.root == "data" and len(e.steps) == 3
                and all(isinstance(s, A.Attr) for s in e.steps)):
            return None
        tf_type, name, attr = (s.name for s in e.steps)  # type: ignore[union-attr]
        sym = self.tr.syms.get(f"data.{tf_type}.{name}")
        if sym is None or sym.kind != POLICY or sym.mode != "single" or attr not in ("json", "minified_json"):
            return None
        return sym.expr

    # ---------------------------------------------------------------- statements

    def _statements(self, body: A.Body, ctx: Ctx) -> M.ListE:
        items: list[M.Expr] = []
        for b in body.blocks:
            if b.type == "statement":
                items.append(self._statement(b.body, ctx))
            elif b.type == "dynamic" and b.labels[:1] == ["statement"]:
                expansion = self._expand(b, ctx)
                if expansion[0] == "copies":
                    _, content, n, guard = expansion
                    stmt = self._statement(content, ctx)
                    if guard is None:
                        items.extend([stmt] * n)
                    else:
                        items.append(M.Spread(M.Cond(guard, M.ListE([stmt]), M.ListE([]))))
                else:
                    _, content, inner, names, iterable = expansion
                    items.append(M.Spread(M.Comp(self._statement(content, inner), names, iterable)))
            else:
                raise NotConverted(f"block {b.type!r} of aws_iam_policy_document")
        return M.ListE(items)

    def _expand(self, b: A.Block, ctx: Ctx) -> tuple[Any, ...]:
        """A dynamic block: ``("copies", content, n, guard)`` when its content
        does not read the iterator (``n`` known here, or one copy under a
        toggle's condition), else ``("loop", content, ctx, names, iterable)``."""
        fe = b.body.attributes.get("for_each")
        content = b.body.blocks_of("content")
        extra = set(b.body.attributes) - {"for_each", "iterator", "labels"}
        if fe is None or len(content) != 1 or extra:
            raise NotConverted(f"dynamic {b.labels[0] if b.labels else ''} block: for_each and one content "
                               "block expected")
        it = dynamic_iterator(b)
        it_name = next(iter(it))
        status, value = self.tr.status(fe.expr, ctx)
        if it_name not in _roots(content[0].body):
            if status == KNOWN and isinstance(value, (list, tuple, TfSet, dict)) and not find_unknown(list(value)):
                return ("copies", content[0].body, len(value), None)
            toggle = _toggle(fe.expr)
            if toggle is not None:
                test = self._expr(toggle[0], ctx)
                return ("copies", content[0].body, 1, M.Unary("not", test) if toggle[1] else test)
        if status == UNKNOWN:
            raise NotConverted(f"dynamic {b.labels[0] if b.labels else ''} block over values known only at apply")
        coll = self._expr(fe.expr, ctx)
        kname, vname = f"{identifier(it_name)}_key", f"{identifier(it_name)}_value"
        inner = ctx.bind({it_name: (IterRef(kname, vname), it[it_name])})
        self.tr.uses.add("_tf")
        return ("loop", content[0].body, inner, [kname, vname], M.Call(_tf("items"), [coll]))

    def _statement(self, body: A.Body, ctx: Ctx) -> M.DictE:
        attrs = body.attributes
        for name in attrs:
            if name not in STATEMENT_ARGS:
                raise NotConverted(f"argument {name!r} of a statement")
        items: list[tuple[M.Expr, M.Expr] | M.Spread] = []
        sid = self._string(attrs.get("sid"), ctx, None)
        if not (isinstance(sid, M.Lit) and sid.value in ("", None)):
            items.append((M.Lit("Sid"), sid))
        elif self.legacy:
            items.append((M.Lit("Sid"), M.Lit("")))
        items.append((M.Lit("Effect"), self._string(attrs.get("effect"), ctx, "Allow")))
        for tf_name, key, variables in SETS:
            if tf_name in attrs:
                value = self._set(attrs[tf_name].expr, ctx, variables)
                if value is not None:
                    items.append((M.Lit(key), value))
        groups: dict[str, list[_Block]] = {k: [] for k in BLOCKS}
        for b in body.blocks:
            kind = b.labels[0] if b.type == "dynamic" and b.labels else b.type
            if kind not in BLOCKS:
                raise NotConverted(f"block {kind!r} of a statement")
            groups[kind].extend(self._blocks(b, kind, ctx))
        for kind, blocks in groups.items():
            if blocks:
                items.append(self._group(kind, blocks))
        return M.DictE(items)

    # ---------------------------------------------------------------- principals and conditions

    def _blocks(self, b: A.Block, kind: str, ctx: Ctx) -> list[_Block]:
        if b.type != "dynamic":
            return [self._block(b.body, kind, ctx, None)]
        expansion = self._expand(b, ctx)
        if expansion[0] == "copies":
            _, content, n, guard = expansion
            return [self._block(content, kind, ctx, guard) for _ in range(n)]
        _, content, inner, names, iterable = expansion
        block = self._block(content, kind, inner, None)
        return [_Block(block.names, None, spread=M.Spread(M.Comp(block.shaped(), names, iterable)))]

    def _block(self, body: A.Body, kind: str, ctx: Ctx, guard: M.Expr | None) -> _Block:
        names = BLOCKS[kind][1]
        attrs = body.attributes
        if set(attrs) != set(names) or body.blocks:
            raise NotConverted(f"a {kind} block takes {', '.join(names)}")
        values: dict[str, Any] | None = {}
        exprs: dict[str, M.Expr] = {}
        for n in names:
            e = attrs[n].expr
            exprs[n] = self._expr(e, ctx)
            if n in ("identifiers", "values"):
                exprs[n] = _vars(exprs[n])
            status, value = self.tr.status(e, ctx)
            if values is None:
                continue
            if status == KNOWN and not find_unknown(value):
                values[n] = _strings(list(value) if isinstance(value, (TfSet, tuple)) else value)
            elif n in ("identifiers", "values") and isinstance(e, A.TupleCons) \
                    and (n == "values" or len(e.items) == 1):
                # condition values keep their order; one identifier needs no sorting
                values[n] = [_Opaque(_vars(self._expr(i, ctx))) for i in e.items]
            else:
                values = None  # rendered by the program
        return _Block(names, values, exprs, guard)

    def _group(self, kind: str, blocks: list[_Block]) -> tuple[M.Expr, M.Expr] | M.Spread:
        key = BLOCKS[kind][0]
        fn = "policy_conditions" if kind == "condition" else "policy_principals"
        static = all(b.values is not None for b in blocks) and \
            (len(blocks) == 1 or all(b.guard is None for b in blocks))
        render = getattr(helpers(), fn)
        if static:
            rendered = render([b.values for b in blocks])
            item = (M.Lit(key), _model(rendered))
            guard = blocks[0].guard
            return item if guard is None else M.Spread(M.Cond(guard, M.DictE([item]), M.DictE([])))
        if all(b.values is not None for b in blocks):
            # blocks under conditions, each the only one of its test (or type): an entry under its condition
            first = "test" if kind == "condition" else "type"
            plain = [b for b in blocks if b.guard is None]
            guarded = [b for b in blocks if b.guard is not None]
            keys = [b.values[first] for b in guarded]  # type: ignore[index]
            others = {b.values[first] for b in plain}  # type: ignore[index]
            if len(set(keys)) == len(keys) and not set(keys) & others and "*" not in set(keys) | others:
                base = render([b.values for b in plain]) if plain else None
                entries_: list[tuple[M.Expr, M.Expr] | M.Spread] = \
                    [(M.Lit(k), _model(v)) for k, v in base.items()] if base else []
                for b in guarded:
                    entries_.append(M.Spread(M.Cond(b.guard, _model(render([b.values])), M.DictE([]))))  # type: ignore[arg-type]
                return (M.Lit(key), M.DictE(entries_))
        entries: list[M.Expr] = []
        for b in blocks:
            if b.spread is not None:
                entries.append(b.spread)
            elif b.guard is not None:
                entries.append(M.Spread(M.Cond(b.guard, M.ListE([b.shaped()]), M.ListE([]))))
            else:
                entries.append(b.shaped())
        self.tr.uses.add("_tf")
        if len(entries) == 1 and isinstance(entries[0], M.Spread) and isinstance(entries[0].value, M.Comp):
            return (M.Lit(key), M.Call(_tf(fn), [entries[0].value]))  # the comprehension's list as is
        return (M.Lit(key), M.Call(_tf(fn), [M.ListE(entries)]))
