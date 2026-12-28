"""The Python printer (tf-convert § Output layout and code style): the
program model as Python source, deterministic, in the layout ``ruff
format`` leaves unchanged (line length 88, double quotes, black's splits:
a bracket's content on one indented line when it fits, else one item per
line with a trailing comma).
"""

from __future__ import annotations

import re
from fractions import Fraction

from . import model as M

__all__ = ["WIDTH", "print_file", "py_string"]

WIDTH = 88
INDENT = "    "

# Precedence of the Python spelling (higher binds tighter).
_PREC = {"cond": 1, "or": 2, "and": 3, "not": 4, "cmp": 5, "+": 6, "-": 6, "*": 7, "/": 7, "%": 7, "neg": 8,
         "postfix": 9, "atom": 10}
_CMP = {"==", "!=", "<", "<=", ">", ">=", "in", "not in", "is", "is not"}


def py_string(s: str, quote: str | None = None) -> str:
    """A string literal as ruff format writes it: double quotes unless the
    text holds more double than single quotes."""
    if quote is None:
        quote = "'" if s.count('"') > s.count("'") else '"'
    body = repr(s)[1:-1]  # escapes as Python spells them, for repr's own quote
    if repr(s)[0] == "'":
        body = body.replace("\\'", "'")
    else:
        body = body.replace('\\"', '"')
    body = body.replace(quote, "\\" + quote)
    return quote + body + quote


def _number(v: object) -> str:
    if isinstance(v, bool):
        return "True" if v else "False"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, Fraction):
        if v.denominator == 1:
            return str(v.numerator)
        return repr(float(v))
    return repr(v)


class _Printer:
    def __init__(self) -> None:
        self.imports: set[tuple[str, str | None]] = set()

    # ------------------------------------------------------------ flat expressions

    def prec(self, e: M.Expr) -> int:
        match e:
            case M.Cond():
                return _PREC["cond"]
            case M.Op(op=op):
                if op in ("and", "or"):
                    return _PREC[op]
                if op in _CMP:
                    return _PREC["cmp"]
                return _PREC[op]
            case M.Unary(op="not"):
                return _PREC["not"]
            case M.Unary():
                return _PREC["neg"]
            case M.Intr(name="contains"):
                return _PREC["cmp"]
            case M.Intr(name="list_of"):
                return _PREC["cond"]
            case M.Lit(value=v) if isinstance(v, (int, float, Fraction)) and not isinstance(v, bool) and v < 0:
                return _PREC["neg"]
        return _PREC["atom"]

    def sub(self, e: M.Expr, at_least: int, fstr: int = 0) -> str:
        text = self.flat(e, fstr)
        return f"({text})" if self.prec(e) < at_least else text

    def flat(self, e: M.Expr, fstr: int = 0) -> str:
        """``e`` on one line; ``fstr``: inside an f-string's braces (strings
        get the other quote)."""
        q = None if not fstr else ("'" if int(fstr) % 2 else '"')  # alternating quotes in nested f-strings
        if isinstance(e, _Raw):
            return e.text
        match e:
            case M.Lit(value=v):
                if isinstance(v, str):
                    return py_string(v, q)
                if v is None:
                    return "None"
                return _number(v)
            case M.Name(id=name):
                return name
            case M.Attr(obj=o, name=name):
                return f"{self.sub(o, _PREC['postfix'], fstr)}.{name}"
            case M.Index(obj=o, key=k):
                return f"{self.sub(o, _PREC['postfix'], fstr)}[{self.flat(k, fstr)}]"
            case M.Call(func=f, args=args, kwargs=kwargs):
                parts = [self.flat(a, fstr) for a in args] + [f"{k}={self.flat(v, fstr)}" for k, v in kwargs]
                return f"{self.sub(f, _PREC['postfix'], fstr)}({', '.join(parts)})"
            case M.FStr(parts=parts):
                return self.fstring(parts, int(fstr))
            case M.Spread(value=v):
                return "*" + self.sub(v, _PREC["postfix"], fstr)
            case M.ListE(items=items):
                return "[" + ", ".join(self.flat(i, fstr) for i in items) + "]"
            case M.DictE(items=items):
                return "{" + ", ".join(self.dict_item(i, fstr) for i in items) + "}"
            case M.Op(op=op, lhs=lhs, rhs=rhs):
                p = self.prec(e)
                # left-associative: the right operand binds tighter
                right = p + 1 if op not in ("and", "or") else p
                return f"{self.sub(lhs, p, fstr)} {op} {self.sub(rhs, right, fstr)}"
            case M.Unary(op="not", operand=x):
                return f"not {self.sub(x, _PREC['not'], fstr)}"
            case M.Unary(op=op, operand=x):
                return f"{op}{self.sub(x, _PREC['neg'] + 1, fstr)}"
            case M.Cond(cond=c, then=t, orelse=f):
                return (f"{self.sub(t, _PREC['cond'] + 1, fstr)} if {self.sub(c, _PREC['cond'] + 1, fstr)} "
                        f"else {self.sub(f, _PREC['cond'] + 1, fstr)}")
            case M.Comp():
                return self.brackets_of(e)[0] + " ".join(self.comp_parts(e, fstr)) + self.brackets_of(e)[1]
            case M.Intr():
                return self.flat(self.intrinsic(e), fstr)
            case M.Todo(text=text):
                self.imports.add(("_tf", None))
                return f"_tf.todo({py_string(_one_line(text), q)})"
        raise TypeError(f"cannot print {type(e).__name__}")

    def dict_item(self, item: tuple[M.Expr, M.Expr] | M.Spread, fstr: int = 0) -> str:
        if isinstance(item, M.Spread):
            return "**" + self.sub(item.value, _PREC["postfix"], fstr)
        return f"{self.flat(item[0], fstr)}: {self.flat(item[1], fstr)}"

    def comp_parts(self, e: M.Comp, fstr: int = 0) -> list[str]:
        head = self.flat(e.elt, fstr) if e.key is None else f"{self.flat(e.key, fstr)}: {self.flat(e.elt, fstr)}"
        parts = [head, f"for {', '.join(e.vars)} in {self.sub(e.iter, _PREC['cond'] + 1, fstr)}"]
        if e.cond is not None:
            parts.append(f"if {self.sub(e.cond, _PREC['cond'] + 1, fstr)}")
        return parts

    @staticmethod
    def brackets_of(e: M.Comp) -> tuple[str, str]:
        return ("{", "}") if e.key is not None else ("[", "]")

    def fstring(self, parts: list[str | M.Expr], depth: int = 0) -> str:
        text = "".join(p for p in parts if isinstance(p, str))
        if depth:
            quote = "'" if depth % 2 else '"'
        else:
            quote = "'" if text.count('"') > text.count("'") else '"'
        out = []
        for p in parts:
            if isinstance(p, str):
                lit = py_string(p, quote)[1:-1]
                out.append(lit.replace("{", "{{").replace("}", "}}"))
            else:
                inner = self.flat(p, fstr=depth + 1)
                if inner.startswith("{"):
                    inner = " " + inner
                out.append("{" + inner + "}")
        return "f" + quote + "".join(out) + quote

    def intrinsic(self, e: M.Intr) -> M.Expr:
        """An intrinsic in Python's spelling, as model nodes."""
        a = e.args

        def method(obj: M.Expr, name: str, *args: M.Expr) -> M.Expr:
            return M.Call(M.Attr(obj, name), list(args))

        def builtin(name: str, *args: M.Expr) -> M.Expr:
            return M.Call(M.Name(name), list(args))

        match e.name:
            case "len" | "sorted" | "abs" | "min" | "max" | "sum" | "all" | "any":
                return builtin(e.name, *a)
            case "lower" | "upper" | "strip":
                return method(a[0], e.name)
            case "join":
                return method(a[1], "join", a[0])
            case "split" | "replace" | "startswith" | "endswith" | "removeprefix" | "removesuffix":
                return method(a[0], e.name, *a[1:])
            case "keys":
                return builtin("sorted", a[0])
            case "get":
                return method(a[0], "get", *a[1:])
            case "contains":
                return M.Op("in", a[1], a[0])
            case "slice":
                return _Raw(f"{self.sub(a[0], _PREC['postfix'])}[{self.flat(a[1])}:{self.flat(a[2])}]")
            case "reverse":
                return _Raw(f"{self.sub(a[0], _PREC['postfix'])}[::-1]")
            case "range":
                return builtin("list", builtin("range", *a))
            case "zipmap":
                return builtin("dict", builtin("zip", *a))
            case "ceil" | "floor":
                self.imports.add(("math", None))
                return M.Call(M.Attr(M.Name("math"), e.name), list(a))
            case "basename" | "dirname":
                self.imports.add(("os", None))
                return M.Call(M.Attr(M.Attr(M.Name("os"), "path"), e.name), list(a))
            case "json_loads":
                self.imports.add(("json", None))
                return M.Call(M.Attr(M.Name("json"), "loads"), list(a))
            case "read_text":
                self.imports.add(("pathlib", "Path"))
                return method(builtin("Path", a[0]), "read_text")
            case "module_dir":
                self.imports.add(("pathlib", "Path"))
                return builtin("str", M.Attr(builtin("Path", M.Name("__file__")), "parent"))
            case "cwd":
                self.imports.add(("os", None))
                return M.Call(M.Attr(M.Name("os"), "getcwd"))
            case "list_of":
                return M.Cond(M.Op("is not", a[0], M.Lit(None)), M.ListE([a[0]]), M.ListE([]))
        raise ValueError(f"unknown intrinsic {e.name}")

    # ------------------------------------------------------------ broken layout

    def lines(self, e: M.Expr, ind: int, col: int, tail: int) -> list[str]:
        """``e`` starting at column ``col`` (the first line continues the
        current one), ``tail`` characters following its end; later lines carry
        their own indentation (``ind`` is the current line's)."""
        flat = self.flat(e)
        if col + len(flat) + tail <= WIDTH:
            return [flat]
        if isinstance(e, M.Todo):
            e = M.Call(M.Attr(M.Name("_tf"), "todo"), [M.Lit(_one_line(e.text))])
        if isinstance(e, M.Intr):
            spelled = self.intrinsic(e)
            if not isinstance(spelled, _Raw):
                return self.lines(spelled, ind, col, tail)
        match e:
            case M.Call(func=f, args=args, kwargs=kwargs):
                head = self.flat(f)
                items = [("", a) for a in args] + [(f"{k}=", v) for k, v in kwargs]
                return self.bracketed(head + "(", ")", items, ind)
            case M.ListE(items=items):
                return self.bracketed("[", "]", [("", i) for i in items], ind)
            case M.DictE(items=items):
                return self.bracketed("{", "}", [("", i) for i in items], ind)
            case M.Comp():
                return self.comprehension(e, ind)
            case M.Index(obj=o, key=k) if self.prec(o) >= _PREC["postfix"]:
                head = self.sub(o, _PREC["postfix"]) + "["
                if col + len(head) > WIDTH:
                    return [flat]
                pad = INDENT * (ind + 1)
                inner = self.lines(k, ind + 1, len(pad), 0)
                return [head, pad + inner[0], *inner[1:], INDENT * ind + "]"]
            case M.Cond(cond=c, then=t, orelse=f):
                # inside brackets: split before `if` and `else`, at the current indentation
                pad = INDENT * ind
                then = self.operand_lines(t, ind, col, 0)
                cond = self.operand_lines(c, ind, len(pad) + 3, 0)
                orelse = self.operand_lines(f, ind, len(pad) + 5, tail)
                return [*then, f"{pad}if {cond[0]}", *cond[1:], f"{pad}else {orelse[0]}", *orelse[1:]]
        return [flat]

    def operand_lines(self, e: M.Expr, ind: int, col: int, tail: int) -> list[str]:
        """An operand of a split conditional: a nested conditional in
        parentheses (split inside them when too long), anything else as is."""
        if self.prec(e) > _PREC["cond"]:
            return self.lines(e, ind, col, tail)
        flat = self.flat(e)
        if col + len(flat) + 2 + tail <= WIDTH:
            return [f"({flat})"]
        pad = INDENT * (ind + 1)
        inner = self.lines(e, ind + 1, len(pad), 0)
        return ["(", pad + inner[0], *inner[1:], INDENT * ind + ")"]

    def item_lines(self, prefix: str, item: M.Expr | tuple[M.Expr, M.Expr] | M.Spread, ind: int,
                   tail: int) -> list[str]:
        pad = INDENT * (ind + 1)
        col = len(pad) + len(prefix)
        if isinstance(item, tuple):  # a dict entry
            key = self.flat(item[0])
            sub = self.lines(item[1], ind + 1, col + len(key) + 2, tail)
            sub[0] = f"{key}: {sub[0]}"
        elif isinstance(item, M.Spread) and prefix == "" and not isinstance(item.value, M.Spread):
            return self.spread_lines("*", item.value, ind, tail)
        else:
            sub = self.lines(item, ind + 1, col, tail)
        sub[0] = pad + prefix + sub[0]
        return sub

    def spread_lines(self, star: str, value: M.Expr, ind: int, tail: int) -> list[str]:
        """``*x`` or ``**x`` as an item of a broken bracket: an operand that
        needs parentheses is split inside them when too long."""
        pad = INDENT * (ind + 1)
        if self.prec(value) >= _PREC["postfix"]:
            sub = self.lines(value, ind + 1, len(pad) + len(star), tail)
            return [pad + star + sub[0], *sub[1:]]
        flat = f"{star}({self.flat(value)})"
        if len(pad) + len(flat) + tail <= WIDTH:
            return [pad + flat]
        inner_pad = INDENT * (ind + 2)
        sub = self.lines(value, ind + 2, len(inner_pad), 0)
        return [pad + star + "(", inner_pad + sub[0], *sub[1:], pad + ")"]

    def bracketed(self, open_: str, close: str, items: list, ind: int) -> list[str]:
        pad = INDENT * (ind + 1)
        texts = []
        for prefix, item in items:
            if isinstance(item, M.Spread) and open_ == "{":
                texts.append(prefix + "**" + self.sub(item.value, _PREC["postfix"]))
            elif isinstance(item, tuple):
                texts.append(prefix + self.dict_item(item))
            else:
                texts.append(prefix + self.flat(item))
        one = ", ".join(texts)
        # a call's arguments may stay on one line inside its brackets; a list or
        # dict of several items is one item per line (ruff format)
        if len(pad) + len(one) <= WIDTH and (open_.endswith("(") or len(items) == 1):
            return [open_, pad + one, INDENT * ind + close]
        out = [open_]
        for prefix, item in items:
            if isinstance(item, M.Spread) and open_ == "{":
                sub = self.spread_lines(prefix + "**", item.value, ind, 1)
                sub[-1] += ","
                out.extend(sub)
                continue
            sub = self.item_lines(prefix, item, ind, 1)
            sub[-1] += ","
            out.extend(sub)
        out.append(INDENT * ind + close)
        return out

    def comprehension(self, e: M.Comp, ind: int) -> list[str]:
        open_, close = self.brackets_of(e)
        pad = INDENT * (ind + 1)
        parts = self.comp_parts(e)
        one = " ".join(parts)
        if len(pad) + len(one) <= WIDTH:
            return [open_, pad + one, INDENT * ind + close]
        out = [open_]
        if e.key is None:
            first = self.lines(e.elt, ind + 1, len(pad), 0)
        else:
            key = self.flat(e.key)
            if len(pad) + len(key) + 2 + len(self.flat(e.elt)) > WIDTH and isinstance(e.key, M.Cond):
                keys = self.lines(e.key, ind + 1, len(pad), 2 + len(self.flat(e.elt)))
                value = self.lines(e.elt, ind + 1, len(keys[-1]) + 2, 0)
                first = [*keys[:-1], f"{keys[-1]}: {value[0]}", *value[1:]]
            else:
                first = self.lines(e.elt, ind + 1, len(pad) + len(key) + 2, 0)
                first[0] = f"{key}: {first[0]}"
        first[0] = pad + first[0]
        out.extend(first)
        head = f"for {', '.join(e.vars)} in "
        it = self.lines(e.iter, ind + 1, len(pad) + len(head), 0) if self.prec(e.iter) > _PREC["cond"] \
            else [self.sub(e.iter, _PREC["cond"] + 1)]
        out.append(pad + head + it[0])
        out.extend(it[1:])
        if e.cond is not None:
            cond = self.lines(e.cond, ind + 1, len(pad) + 3, 0) if self.prec(e.cond) > _PREC["cond"] \
                else [self.sub(e.cond, _PREC["cond"] + 1)]
            out.append(pad + "if " + cond[0])
            out.extend(cond[1:])
        out.append(INDENT * ind + close)
        return out

    # ------------------------------------------------------------ statements

    def stmts(self, body: list[M.Stmt], ind: int, top: bool = False) -> list[str]:
        out: list[str] = []
        prev: M.Stmt | None = None
        for s in body:
            is_def = isinstance(s, (M.ClassDef, M.FuncDef, M.DataclassDef))
            if prev is not None and (is_def or isinstance(prev, (M.ClassDef, M.FuncDef, M.DataclassDef))):
                while out and out[-1] == "":
                    out.pop()
                out.extend([""] * (2 if top else 1))
            if isinstance(s, M.Blank):
                if out and out[-1] != "":
                    out.append("")
                prev = s
                continue
            out.extend(self.stmt(s, ind))
            prev = s
        while out and out[-1] == "":
            out.pop()
        return out

    def comments(self, lines: list[str], ind: int) -> list[str]:
        out = []
        for line in lines:
            for part in line.split("\n"):
                out.append((INDENT * ind + "# " + part).rstrip() if part else INDENT * ind + "#")
        return out

    def stmt(self, s: M.Stmt, ind: int) -> list[str]:
        pad = INDENT * ind
        match s:
            case M.Comment(lines=lines):
                return self.comments(lines, ind)
            case M.Assign(target=t, value=v, comments=c):
                target = self.flat(t)
                return self.comments(c, ind) + self.rhs(pad + target + " = ", v, ind)
            case M.ExprStmt(value=v, comments=c):
                return self.comments(c, ind) + self.rhs(pad, v, ind)
            case M.For(vars=names, iter=it, body=body, comments=c):
                head = f"{pad}for {', '.join(names)} in {self.flat(it)}:"
                return self.comments(c, ind) + [head] + self.stmts(body, ind + 1)
            case M.If(cond=cond, body=body, comments=c):
                return self.comments(c, ind) + [f"{pad}if {self.flat(cond)}:"] + self.stmts(body, ind + 1)
            case M.Raise(message=msg):
                return self.rhs(pad + "raise ", M.Call(M.Name("ValueError"), [msg]), ind)
            case M.Return(value=v):
                return self.rhs(pad + "return ", v, ind)
            case M.DataclassDef(name=name, doc=doc, fields=fields):
                self.imports.add(("dataclasses", "dataclass"))
                self.imports.add(("typing", "Any"))
                out = [f"{pad}@dataclass(frozen=True)", f"{pad}class {name}:", f"{pad}{INDENT}{_docstring(doc)}", ""]
                out += [f"{pad}{INDENT}{f}: Any" for f in fields]
                if not fields:
                    out.pop()
                return out
            case M.FuncDef(name=name, doc=doc, params=params, body=body, returns=returns):
                sig = self.signature(f"{pad}def {name}(", ["*"] + [self.param(p) for p in params] if params else [],
                                     f") -> {returns}:" if returns else "):", ind)
                return sig + [f"{pad}{INDENT}{_docstring(doc)}"] + self.stmts(body, ind + 1)
            case M.ClassDef(name=name, base=base, doc=doc, params=params, body=body):
                out = [f"{pad}class {name}({self.flat(base)}):", f"{pad}{INDENT}{_docstring(doc)}", ""]
                items = ["self", "resource_name: str"]
                if params:
                    items.append("*")
                items += [self.param(p) for p in params]
                out += self.signature(f"{pad}{INDENT}def __init__(", items, "):", ind + 1)
                out += self.stmts(body, ind + 2)
                return out
        raise TypeError(f"cannot print {type(s).__name__}")

    def param(self, p: M.Param) -> str:
        text = p.name
        if p.annotation:
            text += f": {p.annotation}"
        if p.default is not None:
            text += (" = " if p.annotation else "=") + self.flat(p.default)
        return text

    def signature(self, head: str, items: list[str], close: str, ind: int) -> list[str]:
        one = head + ", ".join(items) + close
        if len(one) <= WIDTH:
            return [one]
        pad = INDENT * (ind + 1)
        joined = ", ".join(items)
        if len(pad) + len(joined) <= WIDTH:
            return [head, pad + joined, INDENT * ind + close]
        return [head] + [pad + i + "," for i in items] + [INDENT * ind + close]

    def rhs(self, prefix: str, v: M.Expr, ind: int) -> list[str]:
        """A statement's value after ``prefix`` (``x = ``, ``return ``…)."""
        flat = self.flat(v)
        if len(prefix) + len(flat) <= WIDTH:
            return [prefix + flat]
        spelled = self.intrinsic(v) if isinstance(v, M.Intr) else v
        bracketed = isinstance(spelled, (M.Call, M.ListE, M.DictE, M.Comp, M.Todo))
        v = spelled
        body = self.lines(v, ind, len(prefix), 0) if bracketed else [flat]
        if bracketed and len(prefix) + len(body[0]) <= WIDTH:
            body[0] = prefix + body[0]
            return body
        splittable = bracketed or isinstance(v, (M.Cond, M.Op))
        if not prefix.rstrip().endswith(("=", "return", "raise")) and not bracketed:
            return [prefix + flat]
        if not splittable and len(INDENT * (ind + 1)) + len(flat) > WIDTH:
            return [prefix + flat]  # parentheses would not make it fit
        # the head does not fit, or the value has no brackets of its own: it goes in parentheses,
        # split inside them (black's optional parentheses)
        pad = INDENT * (ind + 1)
        inner = self.lines(v, ind + 1, len(pad), 0)
        return [prefix + "(", pad + inner[0], *inner[1:], INDENT * ind + ")"]


class _Raw(M.Expr):
    """Already-spelled Python (slices)."""

    def __init__(self, text: str):
        self.text = text


def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _docstring(doc: str) -> str:
    text = doc.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
    return f'"""{text}"""'


def _imports_block(imports: set[tuple[str, str | None]], local: set[str]) -> list[str]:
    std = {"json", "os", "re", "math", "pathlib", "dataclasses", "typing"}
    groups: list[list[str]] = [[], [], []]

    def group(mod: str) -> int:
        top = mod.split(".")[0]
        if top in std:
            return 0
        if top in local:
            return 2
        return 1

    by_module: dict[str, set[str]] = {}
    plain: set[str] = set()
    for mod, name in imports:
        if name is None:
            plain.add(mod)
        else:
            by_module.setdefault(mod, set()).add(name)
    entries: list[tuple[int, str, str]] = []
    for mod in plain:
        entries.append((group(mod), mod, f"import {mod}"))
    for mod, names in by_module.items():
        line = f"from {mod} import {', '.join(sorted(names, key=lambda n: (not n[0].isupper(), n.lower())))}"
        entries.append((group(mod), mod, line))
    for g, _mod, line in sorted(entries, key=lambda t: (t[0], t[2].startswith("from "), t[1].lower())):
        groups[g].append(line)
    out: list[str] = []
    for g in groups:
        if g:
            if out:
                out.append("")
            out.extend(g)
    return out


def print_file(f: M.SourceFile, local_modules: set[str]) -> str:
    """One source file as text."""
    p = _Printer()
    body = p.stmts(f.body, 0, top=True)
    imports = set(f.imports) | p.imports
    out = [_docstring(f.doc), ""]
    block = _imports_block(imports, local_modules)
    if block:
        out += block
        first_def = next((s for s in f.body if not isinstance(s, M.Blank)), None)
        out += [""] * (2 if isinstance(first_def, (M.ClassDef, M.FuncDef, M.DataclassDef)) else 1)
    out += body
    return "\n".join(out).rstrip() + "\n"
