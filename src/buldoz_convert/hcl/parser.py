"""tree-sitter-hcl → the syntax tree of ``ast`` (tf-convert ◆1).

tree-sitter-hcl gives a concrete syntax tree, error-tolerant, with positions
and comments. This module folds it into hclsyntax's shapes (see ``ast``):

- postfix operations (``.attr``, ``[key]``, ``.*``, ``[*]``, legacy ``.0``),
  flat in the concrete tree, are folded the way hclsyntax's
  ``parseExpressionTraversals`` folds them;
- template literals are taken from the source bytes between the
  interpolations and directives (the concrete tree leaves out their leading
  and trailing whitespace), then run through hclsyntax's template rules:
  escapes, strip markers (``~``) per token (a heredoc has one literal token
  per line), flush heredocs (``<<-``), adjacent literals melded, and a lone
  interpolation wrapped.

A file with a syntax error raises ``HclSyntaxError`` with every error node's
position; nothing of a broken file is used.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from .. import num
from . import ast as A

__all__ = ["HclSyntaxError", "parse", "parse_file", "parse_template"]

_BINARY_OPS = {"||", "&&", "==", "!=", "<", ">", "<=", ">=", "+", "-", "*", "/", "%"}
_EXPONENT = re.compile(r"[eE][+-]?[0-9]")  # tree-sitter-hcl 1.2.0 gap: 1e3 (tests/corpus/gaps)


class HclSyntaxError(Exception):
    """A file that does not parse: ``errors`` holds (range, message) pairs."""

    def __init__(self, errors: list[tuple[A.Range, str]]):
        self.errors = errors
        super().__init__("; ".join(f"{r.file}:{r.line}:{r.col}: {m}" for r, m in errors))


@cache
def _parser() -> Any:
    import tree_sitter
    import tree_sitter_hcl

    return tree_sitter.Parser(tree_sitter.Language(tree_sitter_hcl.language()))


def parse_file(path: str | Path, name: str | None = None) -> A.File:
    path = Path(path)
    return parse(path.read_bytes(), name or path.name)


def parse(source: bytes, name: str) -> A.File:
    """Parse one HCL file (``.tf``, ``.tfvars``)."""
    tree = _parser().parse(source)
    conv = _Converter(source, name)
    errors = conv.errors_in(tree.root_node)
    if errors:
        raise HclSyntaxError(errors)
    body_node = next((c for c in tree.root_node.children if c.type == "body"), None)
    body = conv.body(body_node) if body_node is not None else A.Body({}, [], conv.rng(tree.root_node))
    if conv.errors:
        raise HclSyntaxError(conv.errors)
    return A.File(name, body, conv.comments, source)


def parse_template(text: str, name: str) -> A.Expr:
    """A bare template (``templatefile``'s file): parsed as the body of a
    heredoc, which follows the same rules (no backslash escapes, a literal
    token per line), ending exactly where the text ends."""
    marker = "BULDOZ_TEMPLATE_END"
    while marker in text:
        marker += "_"
    prefix = f"t = <<{marker}\n".encode()
    body = text.encode("utf-8")
    source = prefix + body + f"\n{marker}\n".encode()
    tree = _parser().parse(source)
    conv = _Converter(source, name)
    errors = conv.errors_in(tree.root_node)
    if errors:
        raise HclSyntaxError(errors)
    stack = [tree.root_node]
    while stack[-1].type != "heredoc_template":
        node = stack.pop()
        stack.extend(reversed(node.children))
    node = stack[-1]
    expr = conv.template(node, heredoc=True, content=(len(prefix), len(prefix) + len(body)))
    if conv.errors:
        raise HclSyntaxError(conv.errors)
    return expr


# ------------------------------------------------------------- template tokens


@dataclass
class _Lit:
    raw: str
    rng: A.Range
    val: str = ""


@dataclass
class _Interp:
    expr: A.Expr
    open_strip: bool
    close_strip: bool


@dataclass
class _Ctrl:
    kind: str  # if, else, endif, for, endfor
    open_strip: bool
    close_strip: bool
    rng: A.Range
    cond: A.Expr | None = None  # if
    key_var: str | None = None  # for
    val_var: str = ""
    coll: A.Expr | None = None


_ESCAPE = re.compile(r'\\(?:[nrt"\\]|u[0-9A-Fa-f]{4}|U[0-9A-Fa-f]{8})|\$\$\{|%%\{')
_ESCAPE_HEREDOC = re.compile(r"\$\$\{|%%\{")
_SIMPLE = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}


def _unescape(raw: str, quoted: bool) -> str:
    def one(m: re.Match[str]) -> str:
        s = m.group(0)
        if s in ("$${", "%%{"):
            return s[1:]
        if s[1] in "uU":
            return chr(int(s[2:], 16))
        return _SIMPLE[s[1]]

    return (_ESCAPE if quoted else _ESCAPE_HEREDOC).sub(one, raw)


def _flush_heredoc(tokens: list[Any]) -> None:
    """hclsyntax's flushHeredocTemplateParts: remove the smallest leading
    space count of the lines from every line-leading literal; a blank line
    (only spaces, then a newline) neither counts nor changes; a line led by an
    interpolation counts as zero."""
    big = 1 << 62
    min_spaces = big
    newline = True
    adjust: list[_Lit] = []
    for tok in tokens:
        if newline:
            newline = False
            spaces = 0
            if isinstance(tok, _Lit):
                trimmed = tok.val.lstrip()
                if not trimmed and tok.val.endswith("\n"):
                    spaces = big
                else:
                    spaces = len(tok.val) - len(trimmed)
                    adjust.append(tok)
            min_spaces = min(min_spaces, spaces)
        if isinstance(tok, _Lit) and tok.val.endswith("\n"):
            newline = True
    if min_spaces == big:
        return
    for tok in adjust:
        tok.val = tok.val[min_spaces:]


@dataclass
class _Converter:
    src: bytes
    name: str
    comments: list[A.Comment] = field(default_factory=list)
    errors: list[tuple[A.Range, str]] = field(default_factory=list)

    # ---------------------------------------------------------------- helpers

    def rng(self, node: Any) -> A.Range:
        return A.Range(self.name, node.start_point[0] + 1, node.start_point[1] + 1,
                       node.end_point[0] + 1, node.end_point[1] + 1, node.start_byte, node.end_byte)

    def text(self, node: Any) -> str:
        return self.src[node.start_byte:node.end_byte].decode("utf-8")

    def errors_in(self, root: Any) -> list[tuple[A.Range, str]]:
        found: list[tuple[A.Range, str]] = []
        stack = [root]
        while stack:
            n = stack.pop()
            if n.type == "comment":
                self.comments.append(A.Comment(self.text(n), self.rng(n)))
                continue
            if n.is_missing:
                found.append((self.rng(n), f"syntax error (tree-sitter expected {n.type!r} here)"))
            elif n.type == "ERROR":
                snippet = self.text(n)[:40].replace("\n", " ")
                message = f"syntax error near {snippet!r}"
                if _EXPONENT.match(snippet) and n.start_byte and self.src[n.start_byte - 1:n.start_byte].isdigit():
                    message += " (a number with an exponent needs a fractional part here: write 1.0e3, not 1e3)"
                found.append((self.rng(n), message))
                continue
            if n.has_error or n.child_count:
                stack.extend(reversed(n.children))
        self.comments.sort(key=lambda c: c.rng.start_byte)
        return sorted(found, key=lambda e: e[0].start_byte)

    def fail(self, node: Any, message: str) -> None:
        self.errors.append((self.rng(node), message))

    @staticmethod
    def kids(node: Any) -> list[Any]:
        return [c for c in node.children if c.type != "comment"]

    # ---------------------------------------------------------------- structure

    def body(self, node: Any) -> A.Body:
        attributes: dict[str, A.Attribute] = {}
        blocks: list[A.Block] = []
        for c in self.kids(node):
            if c.type == "attribute":
                ident = self.kids(c)[0]
                name = self.text(ident)
                if name in attributes:
                    self.fail(c, f"attribute {name!r} redefined (first at line {attributes[name].rng.line})")
                expr_node = next(k for k in self.kids(c) if k.type == "expression")
                attributes[name] = A.Attribute(name, self.expr(expr_node), self.rng(c))
            elif c.type == "block":
                blocks.append(self.block(c))
        return A.Body(attributes, blocks, self.rng(node))

    def block(self, node: Any) -> A.Block:
        kids = self.kids(node)
        type_ = self.text(kids[0])
        labels: list[str] = []
        body: A.Body | None = None
        for c in kids[1:]:
            if c.type == "identifier":
                labels.append(self.text(c))
            elif c.type == "string_lit":
                tmpl = self.template(c, heredoc=False)
                if isinstance(tmpl, A.TemplateExpr) and tmpl.is_string_literal():
                    labels.append(tmpl.parts[0].value)  # type: ignore[arg-type]
                elif isinstance(tmpl, A.TemplateExpr) and not tmpl.parts:
                    labels.append("")
                else:
                    self.fail(c, "a block label cannot hold a template")
            elif c.type == "body":
                body = self.body(c)
        return A.Block(type_, labels, body or A.Body({}, [], self.rng(node)), self.rng(node))

    # ---------------------------------------------------------------- expressions

    def expr(self, node: Any) -> A.Expr:
        if node.type == "expression":
            return self.seq(self.kids(node), node)
        return self.term(node)

    def seq(self, nodes: list[Any], whole: Any) -> A.Expr:
        """A primary term then its postfix operations (as tree-sitter lays
        them out inside ``expression``, operands and splats)."""
        if not nodes:
            self.fail(whole, "empty expression")
            return A.Literal(None, rng=self.rng(whole))
        if nodes[0].type == "(":
            close = next(i for i, n in enumerate(nodes) if n.type == ")")
            inner = [n for n in nodes[1:close]]
            primary: A.Expr = A.Parens(self.seq(inner, whole), rng=self._span(nodes[0], nodes[close]))
            rest = nodes[close + 1:]
        else:
            primary = self.term(nodes[0])
            rest = nodes[1:]
        if not rest:
            return primary
        steps = self._postfix_tokens(rest)
        ret, _ = self._traversals(primary, steps, 0, nodes[0])
        return ret

    def _span(self, first: Any, last: Any) -> A.Range:
        a, b = self.rng(first), self.rng(last)
        return A.Range(self.name, a.line, a.col, b.end_line, b.end_col, a.start_byte, b.end_byte)

    def term(self, node: Any) -> A.Expr:
        t = node.type
        rng = self.rng(node)
        if t == "expression":
            return self.expr(node)
        if t == "variable_expr":
            return A.ScopeTraversal(self.text(self.kids(node)[0]), [], rng=rng)
        if t == "literal_value":
            return self.literal(self.kids(node)[0])
        if t == "template_expr":
            inner = self.kids(node)[0]
            return self.template(inner, heredoc=inner.type == "heredoc_template")
        if t == "collection_value":
            return self.term(self.kids(node)[0])
        if t == "tuple":
            return A.TupleCons([self.expr(c) for c in self.kids(node) if c.type == "expression"], rng=rng)
        if t == "object":
            items = []
            for elem in self.kids(node):
                if elem.type != "object_elem":
                    continue
                key_node = elem.child_by_field_name("key")
                val_node = elem.child_by_field_name("val")
                forced = bool(key_node.child_count) and self.kids(key_node)[0].type == "("
                key = A.ObjectKey(self.expr(key_node), forced, rng=self.rng(key_node))
                items.append((key, self.expr(val_node)))
            return A.ObjectCons(items, rng=rng)
        if t == "function_call":
            kids = self.kids(node)
            name = self.text(kids[0])
            args: list[A.Expr] = []
            expand = False
            for c in kids:
                if c.type == "function_arguments":
                    for a in self.kids(c):
                        if a.type == "expression":
                            args.append(self.expr(a))
                        elif a.type == "ellipsis":
                            expand = True
            return A.FunctionCall(name, args, expand, rng=rng)
        if t == "for_expr":
            return self.for_expr(self.kids(node)[0])
        if t == "operation":
            return self.term(self.kids(node)[0])
        if t == "unary_operation":
            kids = self.kids(node)
            return A.UnaryOp(kids[0].type, self.seq(kids[1:], node), rng=rng)
        if t == "binary_operation":
            kids = self.kids(node)
            at = next(i for i, k in enumerate(kids) if not k.is_named and k.type in _BINARY_OPS)
            return A.BinaryOp(kids[at].type, self.seq(kids[:at], node), self.seq(kids[at + 1:], node), rng=rng)
        if t == "conditional":
            return self.conditional(node)
        if t in ("string_lit", "quoted_template"):
            return self.template(node, heredoc=False)
        if t == "heredoc_template":
            return self.template(node, heredoc=True)
        self.fail(node, f"unexpected {t}")
        return A.Literal(None, rng=rng)

    def conditional(self, node: Any) -> A.Expr:
        """``c ? t : f``. tree-sitter-hcl 1.2.0 makes the conditional
        left-associative: ``a ? 1 : b ? 2 : 3`` comes as ``(a ? 1 : b) ? 2 : 3``
        (the oracle found it). HCL's is right-associative, and a condition can
        only be a conditional in parentheses, so an unparenthesized
        conditional in the condition position is rotated back:
        ``(c1 ? t1 : f1) ? t : f`` → ``c1 ? t1 : (f1 ? t : f)``."""
        cond_node, true_node, false_node = (c for c in self.kids(node) if c.type == "expression")
        return self._rotate(cond_node, self.expr(true_node), self.expr(false_node), self.rng(node))

    def _rotate(self, cond_node: Any, true: A.Expr, false: A.Expr, rng: A.Range) -> A.Expr:
        inner = self.kids(cond_node)
        if len(inner) == 1 and inner[0].type == "conditional":
            c1, t1, f1 = (c for c in self.kids(inner[0]) if c.type == "expression")
            rotated = A.Conditional(self.expr(f1), true, false, rng=self._join(self.rng(f1), false.rng))
            return self._rotate(c1, self.expr(t1), rotated, rng)
        return A.Conditional(self.expr(cond_node), true, false, rng=rng)

    def literal(self, node: Any) -> A.Expr:
        rng = self.rng(node)
        t = node.type
        if t == "numeric_lit":
            return A.Literal(parse_number(self.text(node)), rng=rng)
        if t == "bool_lit":
            return A.Literal(self.text(node) == "true", rng=rng)
        if t == "null_lit":
            return A.Literal(None, rng=rng)
        if t == "string_lit":
            return self.template(node, heredoc=False)
        self.fail(node, f"unexpected literal {t}")
        return A.Literal(None, rng=rng)

    def for_expr(self, node: Any) -> A.ForExpr:
        kids = self.kids(node)
        intro = next(k for k in kids if k.type == "for_intro")
        idents = [self.text(k) for k in self.kids(intro) if k.type == "identifier"]
        coll = self.expr(next(k for k in self.kids(intro) if k.type == "expression"))
        key_var, val_var = (idents[0], idents[1]) if len(idents) == 2 else (None, idents[0])
        exprs = [k for k in kids if k.type == "expression"]
        cond_node = next((k for k in kids if k.type == "for_cond"), None)
        cond = self.expr(next(k for k in self.kids(cond_node) if k.type == "expression")) if cond_node else None
        if node.type == "for_object_expr":
            group = any(k.type == "ellipsis" for k in kids)
            return A.ForExpr(key_var, val_var, coll, self.expr(exprs[0]), self.expr(exprs[1]), cond, group,
                             rng=self.rng(node))
        return A.ForExpr(key_var, val_var, coll, None, self.expr(exprs[0]), cond, rng=self.rng(node))

    # ---------------------------------------------------------------- traversals

    def _postfix_tokens(self, nodes: list[Any]) -> list[tuple[str, Any, Any]]:
        """Flatten tree-sitter's postfix nodes into hclsyntax's token order:
        (attr, name), (legacy, number), (index, key node), (attrsplat|fullsplat, None)."""
        out: list[tuple[str, Any, Any]] = []

        def one(n: Any) -> None:
            if n.type == "get_attr":
                out.append(("attr", self.text(self.kids(n)[-1]), n))
            elif n.type == "index":
                inner = self.kids(n)[0]
                if inner.type == "legacy_index":
                    out.append(("legacy", parse_number(self.text(inner)[1:]), n))
                else:
                    key = next(k for k in self.kids(inner) if k.type == "expression")
                    out.append(("index", key, n))
            elif n.type == "splat":
                inner = self.kids(n)[0]
                out.append(("attrsplat" if inner.type == "attr_splat" else "fullsplat", None, n))
                for k in self.kids(inner)[1:]:
                    one(k)
            else:
                self.fail(n, f"unexpected {n.type} after an expression")

        for n in nodes:
            one(n)
        return out

    def _traversals(self, ret: A.Expr, toks: list[tuple[str, Any, Any]], i: int, first: Any) -> tuple[A.Expr, int]:
        """hclsyntax's parseExpressionTraversals over the flattened tokens."""
        while i < len(toks):
            kind, val, node = toks[i]
            end = self.rng(node)
            if kind == "attr":
                ret = self._rel(ret, A.Attr(val), end)
                i += 1
            elif kind == "legacy":
                ret = self._rel(ret, A.IndexStep(val), end)
                i += 1
            elif kind == "index":
                key = self.expr(val)
                if isinstance(key, A.Literal) and key.value is not None and not isinstance(key.value, bool):
                    ret = self._rel(ret, A.IndexStep(key.value), end)
                elif isinstance(key, A.TemplateExpr) and key.is_string_literal():
                    ret = self._rel(ret, A.IndexStep(key.parts[0].value), end)  # type: ignore[arg-type]
                else:
                    ret = A.Index(ret, key, rng=self._join(ret.rng, end))
                i += 1
            elif kind == "attrsplat":
                i += 1
                trav: list[A.Step] = []
                last = end
                while i < len(toks) and toks[i][0] in ("attr", "legacy"):
                    k2, v2, n2 = toks[i]
                    trav.append(A.Attr(v2) if k2 == "attr" else A.IndexStep(v2))
                    last = self.rng(n2)
                    i += 1
                item = A.AnonSymbol(rng=end)
                each: A.Expr = A.RelativeTraversal(item, trav, rng=last) if trav else item
                ret = A.Splat(ret, each, item, attr_only=True, rng=self._join(ret.rng, last))
            else:  # fullsplat: every following step applies to each element
                item = A.AnonSymbol(rng=end)
                each, i = self._traversals(item, toks, i + 1, first)
                ret = A.Splat(ret, each, item, rng=self._join(ret.rng, each.rng if each is not item else end))
        return ret, i

    def _join(self, a: A.Range, b: A.Range) -> A.Range:
        return A.Range(self.name, a.line, a.col, b.end_line, b.end_col, a.start_byte, b.end_byte)

    def _rel(self, expr: A.Expr, step: A.Step, end: A.Range) -> A.Expr:
        if isinstance(expr, A.ScopeTraversal | A.RelativeTraversal):
            expr.steps.append(step)
            expr.rng = self._join(expr.rng, end)
            return expr
        return A.RelativeTraversal(expr, [step], rng=self._join(expr.rng, end))

    # ---------------------------------------------------------------- templates

    def template(self, node: Any, heredoc: bool, content: tuple[int, int] | None = None) -> A.Expr:
        kids = self.kids(node)
        tokens: list[Any] = []
        flush = False
        if content is not None:  # a bare template wrapped in a heredoc
            start, end = content
            inner = [k for k in kids if k.start_byte >= start and k.end_byte <= end and k.type != "heredoc_identifier"]
        elif heredoc:
            flush = self.text(kids[0]) == "<<-"
            idents = [k for k in kids if k.type == "heredoc_identifier"]
            nl = self.src.find(b"\n", idents[0].end_byte)
            start = nl + 1 if nl >= 0 else idents[0].end_byte
            close_line = self.src.rfind(b"\n", 0, idents[-1].start_byte) + 1 if len(idents) > 1 else node.end_byte
            end = max(close_line, start)
            inner = [k for k in kids if k.start_byte >= start and k.end_byte <= end and k not in idents]
        else:
            start = kids[0].end_byte  # after the opening quote
            end = kids[-1].start_byte if len(kids) > 1 and kids[-1].type == "quoted_template_end" else node.end_byte
            inner = kids[1:-1] if len(kids) > 1 else []
        cursor = self._emit(inner, start, tokens, heredoc)
        self._lit(cursor, end, tokens, heredoc)
        return self._build(tokens, heredoc, flush, node)

    def _lit(self, start: int, end: int, tokens: list[Any], heredoc: bool) -> None:
        if end <= start:
            return
        raw = self.src[start:end].decode("utf-8")
        chunks = raw.splitlines(keepends=True) if heredoc else [raw]
        pos = start
        for chunk in chunks:
            size = len(chunk.encode("utf-8"))
            rng = A.Range(self.name, 0, 0, 0, 0, pos, pos + size)
            tokens.append(_Lit(chunk, rng))
            pos += size

    def _strips(self, node: Any) -> tuple[bool, bool]:
        kids = self.kids(node)
        open_strip = len(kids) > 1 and kids[1].type == "strip_marker"
        close_strip = len(kids) > 2 and kids[-2].type == "strip_marker"
        return open_strip, close_strip

    def _emit(self, nodes: list[Any], cursor: int, tokens: list[Any], heredoc: bool) -> int:
        for n in nodes:
            t = n.type
            if t == "template_literal":
                continue
            if t in ("template_directive", "template_if", "template_for"):
                cursor = self._emit(self.kids(n), cursor, tokens, heredoc)
                continue
            self._lit(cursor, n.start_byte, tokens, heredoc)
            cursor = n.end_byte
            o, c = self._strips(n)
            exprs = [k for k in self.kids(n) if k.type == "expression"]
            if t == "template_interpolation":
                tokens.append(_Interp(self.expr(exprs[0]), o, c))
            elif t == "template_if_intro":
                tokens.append(_Ctrl("if", o, c, self.rng(n), cond=self.expr(exprs[0])))
            elif t == "template_else_intro":
                tokens.append(_Ctrl("else", o, c, self.rng(n)))
            elif t == "template_if_end":
                tokens.append(_Ctrl("endif", o, c, self.rng(n)))
            elif t == "template_for_start":
                idents = [self.text(k) for k in self.kids(n) if k.type == "identifier"]
                key_var, val_var = (idents[0], idents[1]) if len(idents) == 2 else (None, idents[0])
                tokens.append(_Ctrl("for", o, c, self.rng(n), key_var=key_var, val_var=val_var,
                                    coll=self.expr(exprs[0])))
            elif t == "template_for_end":
                tokens.append(_Ctrl("endfor", o, c, self.rng(n)))
            else:
                self.fail(n, f"unexpected {t} in a template")
        return cursor

    def _build(self, raw_tokens: list[Any], heredoc: bool, flush: bool, node: Any) -> A.Expr:
        # hclsyntax parseTemplateParts: trimming as tokens are read
        parts: list[Any] = []
        ltrim_next = False
        next_can_trim_prev = False
        for tok in raw_tokens:
            ltrim, ltrim_next = ltrim_next, False
            can_trim_prev, next_can_trim_prev = next_can_trim_prev, False
            if isinstance(tok, _Lit):
                tok.val = _unescape(tok.raw, quoted=not heredoc)
                if ltrim:
                    tok.val = tok.val.lstrip()
                parts.append(tok)
                next_can_trim_prev = True
                continue
            if tok.open_strip and can_trim_prev and parts and isinstance(parts[-1], _Lit):
                parts[-1].val = parts[-1].val.rstrip()
            parts.append(tok)
            if tok.close_strip:
                ltrim_next = True
        if not parts:
            parts.append(_Lit("", A.NO_RANGE))
        if flush:
            _flush_heredoc(parts)
        melded: list[Any] = []
        for tok in parts:
            if isinstance(tok, _Lit) and melded and isinstance(melded[-1], _Lit):
                prev = melded[-1]
                melded[-1] = _Lit(prev.raw + tok.raw, prev.rng, prev.val + tok.val)
            else:
                melded.append(tok)
        rng = self.rng(node)
        if len(melded) == 1 and isinstance(melded[0], _Interp):
            return A.TemplateWrap(melded[0].expr, rng=rng)
        exprs, pos = self._template_parts(melded, 0, node, ())
        return A.TemplateExpr(exprs, rng=rng)

    def _template_parts(self, toks: list[Any], i: int, node: Any, stop: tuple[str, ...]) -> tuple[list[A.Expr], int]:
        exprs: list[A.Expr] = []
        while i < len(toks):
            tok = toks[i]
            if isinstance(tok, _Lit):
                exprs.append(A.Literal(tok.val, rng=self._lit_rng(tok, node)))
                i += 1
            elif isinstance(tok, _Interp):
                exprs.append(tok.expr)
                i += 1
            elif tok.kind in stop:
                return exprs, i
            elif tok.kind == "if":
                then, i = self._template_parts(toks, i + 1, node, ("else", "endif"))
                other: list[A.Expr] = []
                if i < len(toks) and toks[i].kind == "else":
                    other, i = self._template_parts(toks, i + 1, node, ("endif",))
                if i >= len(toks) or toks[i].kind != "endif":
                    self.fail(node, "if directive without its endif")
                    return exprs, len(toks)
                end_rng = toks[i].rng
                i += 1
                exprs.append(A.Conditional(tok.cond, self._branch(then, tok.rng), self._branch(other, end_rng),
                                           rng=self._join(tok.rng, end_rng)))
            elif tok.kind == "for":
                content, i = self._template_parts(toks, i + 1, node, ("endfor",))
                if i >= len(toks) or toks[i].kind != "endfor":
                    self.fail(node, "for directive without its endfor")
                    return exprs, len(toks)
                end_rng = toks[i].rng
                i += 1
                rng = self._join(tok.rng, end_rng)
                f = A.ForExpr(tok.key_var, tok.val_var, tok.coll, None, self._branch(content, tok.rng), rng=rng)
                exprs.append(A.TemplateJoin(f, rng=rng))
            else:
                self.fail(node, f"unexpected {tok.kind} directive")
                i += 1
        if stop:
            self.fail(node, f"unterminated template directive (expected {' or '.join(stop)})")
        return exprs, i

    def _branch(self, exprs: list[A.Expr], at: A.Range) -> A.TemplateExpr:
        return A.TemplateExpr(exprs or [A.Literal("", rng=at)], rng=exprs[0].rng if exprs else at)

    def _lit_rng(self, tok: _Lit, node: Any) -> A.Range:
        if tok.rng is A.NO_RANGE or not tok.rng.end_byte:
            return self.rng(node)
        line = self.src.count(b"\n", 0, tok.rng.start_byte) + 1
        col = tok.rng.start_byte - (self.src.rfind(b"\n", 0, tok.rng.start_byte) + 1) + 1
        end_line = self.src.count(b"\n", 0, tok.rng.end_byte) + 1
        end_col = tok.rng.end_byte - (self.src.rfind(b"\n", 0, tok.rng.end_byte) + 1) + 1
        return A.Range(self.name, line, col, end_line, end_col, tok.rng.start_byte, tok.rng.end_byte)


def parse_number(text: str) -> A.Number:
    """A number literal: ``int`` when whole, else the 512-bit float it rounds to (``num``)."""
    return num.parse(text)
