"""Terraform's built-in functions over known values (tf-convert § Partial
evaluation), in Python, checked against vectors recorded with Terraform's
own console (``tests/vectors``).

``FUNCTIONS`` maps a name to a ``Fn``: the implementation, which takes the
evaluated arguments, and how unknowns are handled. By default an argument
that holds an unknown makes the result unknown (the evaluator does that
before calling); ``shape`` functions only rearrange values, so they run on
collections holding unknowns (``length``, ``concat``, ``keys``…), and
``NONDETERMINISTIC`` ones (``timestamp``, ``uuid``, ``bcrypt``) are always
unknown at convert time (tf-convert ladder rung 6). ``try`` and ``can`` are
the evaluator's: they need their arguments unevaluated.

Not here (not evaluated at convert time; the expression stays as written):
``yamlencode``/``yamldecode``, ``base64gzip``, ``textencodebase64``/
``textdecodebase64``, ``templatestring``, ``abspath``, ``pathexpand``,
``ephemeralasnull``, ``issensitive``, ``type``, and every provider function.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import ipaddress
import math
import re
import unicodedata
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from . import num
from .values import (
    EvalError,
    TfSet,
    Unknown,
    find_unknown,
    json_decode,
    json_encode,
    to_bool,
    to_list,
    to_map,
    to_number,
    to_set,
    to_string,
    type_name,
    unify,
)

__all__ = ["FUNCTIONS", "NONDETERMINISTIC", "Fn", "FnContext"]


@dataclass
class FnContext:
    """What file functions read: paths are relative to the root module's directory
    (Terraform's working directory)."""

    base_dir: Path = Path(".")


@dataclass(frozen=True)
class Fn:
    impl: Callable[..., Any]
    shape: bool = False  # runs on values holding unknowns
    context: bool = False  # takes the FnContext first


FUNCTIONS: dict[str, Fn] = {}
NONDETERMINISTIC = frozenset({"timestamp", "plantimestamp", "uuid", "bcrypt"})


def fn(name: str, *, shape: bool = False, context: bool = False):
    def register(impl: Callable[..., Any]) -> Callable[..., Any]:
        FUNCTIONS[name] = Fn(impl, shape, context)
        return impl

    return register


def _fail(name: str, message: str) -> EvalError:
    return EvalError(f'Call to function "{name}" failed: {message}')


def _str(v: Any, name: str) -> str:
    if v is None:
        raise _fail(name, "argument must not be null.")
    return to_string(v)  # type: ignore[return-value]


def _num(v: Any, name: str) -> num.Number:
    if v is None:
        raise _fail(name, "argument must not be null.")
    return to_number(v)  # type: ignore[return-value]


def _int(v: Any, name: str, what: str = "argument") -> int:
    n = _num(v, name)
    if Fraction(n).denominator != 1:
        raise _fail(name, f"{what} must be a whole number.")
    return int(n)


def _seq(v: Any, name: str) -> list[Any]:
    if v is None:
        raise _fail(name, "argument must not be null.")
    if not isinstance(v, list):
        raise EvalError(f'Invalid value for "{name}" argument: list or set required, got {type_name(v)}.')
    return list(v)


def _map(v: Any, name: str) -> dict[str, Any]:
    if v is None:
        raise _fail(name, "argument must not be null.")
    if not isinstance(v, dict):
        raise EvalError(f'Invalid value for "{name}" argument: map or object required, got {type_name(v)}.')
    return v


def _graphemes(s: str) -> list[str]:
    """Grapheme clusters, approximated: a base character and its combining marks."""
    out: list[str] = []
    for ch in s:
        if out and (unicodedata.combining(ch) or ch in "\u200d\ufe0f"):
            out[-1] += ch
        else:
            out.append(ch)
    return out


def _equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if num.is_number(a) and num.is_number(b):
        return Fraction(a) == Fraction(b)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_equal(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


# ---------------------------------------------------------------- numeric


@fn("abs")
def _abs(x: Any) -> Any:
    n = _num(x, "abs")
    return num.neg(n) if n < 0 else n


@fn("ceil")
def _ceil(x: Any) -> Any:
    return math.ceil(Fraction(_num(x, "ceil")))


@fn("floor")
def _floor(x: Any) -> Any:
    return math.floor(Fraction(_num(x, "floor")))


@fn("log")
def _log(x: Any, base: Any) -> Any:
    return num.from_float(math.log(float(_num(x, "log"))) / math.log(float(_num(base, "log"))))


@fn("pow")
def _pow(x: Any, y: Any) -> Any:
    return num.from_float(math.pow(float(_num(x, "pow")), float(_num(y, "pow"))))


@fn("signum")
def _signum(x: Any) -> Any:
    n = _num(x, "signum")
    return (n > 0) - (n < 0)


@fn("max")
def _max(*xs: Any) -> Any:
    if not xs:
        raise _fail("max", "must pass at least one number.")
    return max((_num(x, "max") for x in xs), key=Fraction)


@fn("min")
def _min(*xs: Any) -> Any:
    if not xs:
        raise _fail("min", "must pass at least one number.")
    return min((_num(x, "min") for x in xs), key=Fraction)


@fn("parseint")
def _parseint(s: Any, base: Any) -> Any:
    text = _str(s, "parseint")
    b = _int(base, "parseint")
    if not 2 <= b <= 62:
        raise _fail("parseint", "base must be a whole number between 2 and 62 inclusive.")
    try:
        if b <= 36:
            return int(text, b) if text.strip() == text and "_" not in text else _bad_int(text, b)
        digits = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
        sign = -1 if text.startswith("-") else 1
        body = text.lstrip("+-")
        value = 0
        for ch in body:
            d = digits.index(ch)
            if d >= b:
                raise ValueError
            value = value * b + d
        if not body:
            raise ValueError
        return sign * value
    except ValueError:
        return _bad_int(text, b)


def _bad_int(text: str, b: int) -> Any:
    raise _fail("parseint", f"cannot parse {json_encode(text)} as a base {b} integer.")


@fn("sum")
def _sum(xs: Any) -> Any:
    items = _seq(xs, "sum")
    if not items:
        raise _fail("sum", "cannot sum an empty list.")
    total: Any = None
    for i in items:
        if i is None:
            raise _fail("sum", "argument must be list, set, or tuple of number values; null found.")
        n = _num(i, "sum")
        total = n if total is None else num.add(total, n)
    return total


# ---------------------------------------------------------------- strings


@fn("chomp")
def _chomp(s: Any) -> Any:
    return re.sub(r"(?:\r\n|\r|\n)+\Z", "", _str(s, "chomp"))


@fn("endswith")
def _endswith(s: Any, suffix: Any) -> Any:
    return _str(s, "endswith").endswith(_str(suffix, "endswith"))


@fn("startswith")
def _startswith(s: Any, prefix: Any) -> Any:
    return _str(s, "startswith").startswith(_str(prefix, "startswith"))


@fn("strcontains")
def _strcontains(s: Any, sub: Any) -> Any:
    return _str(sub, "strcontains") in _str(s, "strcontains")


@fn("indent")
def _indent(n: Any, s: Any) -> Any:
    pad = " " * _int(n, "indent")
    return _str(s, "indent").replace("\n", "\n" + pad)


@fn("join")
def _join(sep: Any, *lists: Any) -> Any:
    separator = _str(sep, "join")
    if not lists:
        raise _fail("join", "at least one list is required.")
    items: list[str] = []
    for lst in lists:
        for i, v in enumerate(_seq(lst, "join")):
            if v is None:
                raise EvalError(f'Invalid function argument: element {i} is null; cannot concatenate null values.')
            items.append(to_string(v, "join element"))  # type: ignore[arg-type]
    return separator.join(items)


@fn("lower")
def _lower(s: Any) -> Any:
    return _str(s, "lower").lower()


@fn("upper")
def _upper(s: Any) -> Any:
    return _str(s, "upper").upper()


@fn("title")
def _title(s: Any) -> Any:
    out = []
    prev_sep = True
    for ch in _str(s, "title"):
        out.append(ch.upper() if prev_sep and ch.isalpha() else ch)
        prev_sep = not (ch.isalnum() or ch == "_")
    return "".join(out)


@fn("strrev")
def _strrev(s: Any) -> Any:
    return "".join(reversed(_graphemes(_str(s, "strrev"))))


@fn("substr")
def _substr(s: Any, offset: Any, length: Any) -> Any:
    chars = _graphemes(_str(s, "substr"))
    off = _int(offset, "substr")
    ln = _int(length, "substr")
    if off < 0:
        off += len(chars)
        if off < 0:
            raise _fail("substr", "offset cannot be larger than the length of the string.")
    if off > len(chars):
        raise _fail("substr", "offset cannot be larger than the length of the string.")
    if ln < 0:
        if ln != -1:
            raise _fail("substr", "length cannot be negative, except -1 for the rest of the string.")
        return "".join(chars[off:])
    return "".join(chars[off:off + ln])


@fn("trim")
def _trim(s: Any, cutset: Any) -> Any:
    return _str(s, "trim").strip(_str(cutset, "trim"))


@fn("trimprefix")
def _trimprefix(s: Any, prefix: Any) -> Any:
    return _str(s, "trimprefix").removeprefix(_str(prefix, "trimprefix"))


@fn("trimsuffix")
def _trimsuffix(s: Any, suffix: Any) -> Any:
    return _str(s, "trimsuffix").removesuffix(_str(suffix, "trimsuffix"))


@fn("trimspace")
def _trimspace(s: Any) -> Any:
    return _str(s, "trimspace").strip()


@fn("split")
def _split(sep: Any, s: Any) -> Any:
    separator = _str(sep, "split")
    text = _str(s, "split")
    if separator == "":
        return list(text)
    return text.split(separator)


def _go_regex(pattern: str, name: str) -> re.Pattern[str]:
    """RE2 → Python ``re``: named groups and the common syntax are shared."""
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise EvalError(f'Invalid function argument: invalid regular expression pattern: {exc}.') from None


def _match_value(m: re.Match[str], rx: re.Pattern[str]) -> Any:
    if rx.groups == 0:
        return m.group(0)
    if rx.groupindex:
        if len(rx.groupindex) != rx.groups:
            raise EvalError("Invalid function argument: invalid regular expression pattern: "
                            "can't mix capture and non-capture groups.")
        return {k: (m.group(k) or "") for k in rx.groupindex}
    return [g or "" for g in m.groups()]


@fn("regex")
def _regex(pattern: Any, s: Any) -> Any:
    rx = _go_regex(_str(pattern, "regex"), "regex")
    m = rx.search(_str(s, "regex"))
    if m is None:
        raise EvalError("Invalid function argument: pattern did not match any part of the given string.")
    return _match_value(m, rx)


@fn("regexall")
def _regexall(pattern: Any, s: Any) -> Any:
    rx = _go_regex(_str(pattern, "regexall"), "regexall")
    return [_match_value(m, rx) for m in rx.finditer(_str(s, "regexall"))]


_GO_EXPAND = re.compile(r"\$(\$|\{([A-Za-z0-9_]+)\}|([A-Za-z0-9_]+))")


@fn("replace")
def _replace(s: Any, substr: Any, replacement: Any) -> Any:
    text = _str(s, "replace")
    old = _str(substr, "replace")
    new = _str(replacement, "replace")
    if len(old) > 1 and old.startswith("/") and old.endswith("/"):
        rx = _go_regex(old[1:-1], "replace")

        def expand(m: re.Match[str]) -> str:
            def ref(r: re.Match[str]) -> str:
                if r.group(1) == "$":
                    return "$"
                key = r.group(2) or r.group(3)
                try:
                    g = m.group(int(key)) if key.isdigit() else m.group(key)
                except IndexError:
                    return ""
                return g or ""
            return _GO_EXPAND.sub(ref, new)

        return rx.sub(expand, text)
    return text.replace(old, new)


# ---------------------------------------------------------------- format


_VERB = re.compile(r"%(?:\[(\d+)\])?([-+# 0]*)(\*|\d+)?(?:\.(\*|\d*))?(?:\[(\d+)\])?([a-zA-Z%])")


def _go_number(verb: str, n: num.Number, flags: str, prec: int | None) -> str:
    f = Fraction(n)
    if verb in "dboxX":
        if f.denominator != 1:
            raise EvalError(f"unsupported value for %{verb} at position: number must be a whole number")
        i = int(f)
        body = {"d": str(abs(i)), "b": format(abs(i), "b"), "o": format(abs(i), "o"),
                "x": format(abs(i), "x"), "X": format(abs(i), "X")}[verb]
        sign = "-" if i < 0 else ("+" if "+" in flags else (" " if " " in flags else ""))
        return sign + body
    value = float(f)
    p = 6 if prec is None else prec
    if verb == "f":
        from decimal import ROUND_HALF_EVEN, Decimal, localcontext

        with localcontext() as ctx:
            ctx.prec = 600
            d = Decimal(f.numerator) / Decimal(f.denominator)
            text = str(d.quantize(Decimal(1).scaleb(-p), rounding=ROUND_HALF_EVEN))
            if p == 0:
                text = text.split(".")[0]
    elif verb in "eE":
        text = format(value, f".{p}{verb}")
    else:  # g G
        text = format(value, f".{prec}{verb.lower()}") if prec is not None else repr(value)
        if verb == "G":
            text = text.upper()
    if not text.startswith("-"):
        text = ("+" if "+" in flags else (" " if " " in flags else "")) + text
    return text


def _format_one(verb: str, flags: str, width: int | None, prec: int | None, v: Any) -> str:
    if verb == "v" and "#" in flags:
        text = json_encode(v)
    elif verb == "v":
        if isinstance(v, str):
            text = v
        elif v is None:
            text = "null"
        elif isinstance(v, bool):
            text = "true" if v else "false"
        elif num.is_number(v):
            text = num.format_number(v)
        else:
            text = json_encode(v)
    elif v is None:
        raise EvalError(f"unsupported value for %{verb}: null value cannot be formatted")
    elif verb == "t":
        text = "true" if to_bool(v) else "false"
    elif verb in "dboxXeEfgG":
        text = _go_number(verb, to_number(v), flags, prec)  # type: ignore[arg-type]
    elif verb == "s":
        text = to_string(v)  # type: ignore[assignment]
        if prec is not None:
            text = "".join(_graphemes(text)[:prec])
    elif verb == "q":
        text = json_encode(to_string(v))
    else:
        raise EvalError(f"unrecognized format character {verb!r}")
    if width is not None and len(text) < width:
        if "-" in flags:
            text = text.ljust(width)
        elif "0" in flags and verb in "dboxXeEfgG":
            sign = text[0] if text[:1] in "+- " else ""
            text = sign + text[len(sign):].rjust(width - len(sign), "0")
        else:
            text = text.rjust(width)
    return text


def _format(name: str, spec: str, args: list[Any]) -> str:
    out: list[str] = []
    pos = 0
    argi = 0
    for m in _VERB.finditer(spec):
        out.append(spec[pos:m.start()])
        pos = m.end()
        index, flags, width, prec, index2, verb = m.groups()
        if verb == "%":
            out.append("%")
            continue
        if index or index2:
            argi = int(index or index2) - 1
        w = int(width) if width and width != "*" else None
        p = (int(prec) if prec else 0) if prec is not None and prec != "*" else None
        if argi >= len(args):
            raise _fail(name, f"not enough arguments for %{verb} at {m.start()}")
        out.append(_format_one(verb, flags, w, p, args[argi]))
        argi += 1
    out.append(spec[pos:])
    if argi < len(args) and not any(m.group(1) or m.group(5) for m in _VERB.finditer(spec)):
        raise _fail(name, f"too many arguments; only {argi} used by format string")
    return "".join(out)


@fn("format")
def _format_fn(spec: Any, *args: Any) -> Any:
    return _format("format", _str(spec, "format"), list(args))


@fn("formatlist")
def _formatlist(spec: Any, *args: Any) -> Any:
    text = _str(spec, "formatlist")
    lengths = {len(a) for a in args if isinstance(a, list)}
    if len(lengths) > 1:
        raise _fail("formatlist", "all lists must have the same length.")
    n = lengths.pop() if lengths else 1
    return [_format("formatlist", text, [a[i] if isinstance(a, list) else a for a in args]) for i in range(n)]


# ---------------------------------------------------------------- collections


@fn("length", shape=True)
def _length(v: Any) -> Any:
    if isinstance(v, Unknown):
        return v
    if isinstance(v, str):
        return len(_graphemes(v))
    if isinstance(v, list | dict):
        return len(v)
    if v is None:
        raise EvalError('Invalid function argument: argument must not be null.')
    raise EvalError(f'Invalid value for "value" parameter: collection or structural type is required, '
                    f'got {type_name(v)}.')


@fn("alltrue")
def _alltrue(v: Any) -> Any:
    return all(to_bool(i) is True for i in _seq(v, "alltrue"))


@fn("anytrue")
def _anytrue(v: Any) -> Any:
    return any(to_bool(i) is True for i in _seq(v, "anytrue"))


@fn("chunklist", shape=True)
def _chunklist(v: Any, size: Any) -> Any:
    items = _seq(v, "chunklist")
    n = _int(size, "chunklist")
    if n < 0:
        raise _fail("chunklist", "the size argument must be positive.")
    if n == 0:
        return [items]
    return [items[i:i + n] for i in range(0, len(items), n)]


@fn("coalesce")
def _coalesce(*vals: Any) -> Any:
    unified = unify(list(vals), "coalesce argument")
    for v in unified:
        if v is not None and v != "":
            return v
    raise _fail("coalesce", "no non-null, non-empty-string arguments.")


@fn("coalescelist", shape=True)
def _coalescelist(*lists: Any) -> Any:
    for lst in lists:
        if isinstance(lst, Unknown):
            return lst
        if lst is not None and len(_seq(lst, "coalescelist")):
            return lst
    raise _fail("coalescelist", "no non-null arguments.")


@fn("compact")
def _compact(v: Any) -> Any:
    return [to_string(i) for i in _seq(v, "compact") if i is not None and i != ""]


@fn("concat", shape=True)
def _concat(*lists: Any) -> Any:
    out: list[Any] = []
    for lst in lists:
        if isinstance(lst, Unknown):
            return lst
        out.extend(_seq(lst, "concat"))
    return out


@fn("contains")
def _contains(v: Any, value: Any) -> Any:
    return any(_equal(i, value) for i in _seq(v, "contains"))


@fn("distinct")
def _distinct(v: Any) -> Any:
    out: list[Any] = []
    for i in _seq(v, "distinct"):
        if not any(_equal(i, o) for o in out):
            out.append(i)
    return out


@fn("element", shape=True)
def _element(v: Any, index: Any) -> Any:
    if isinstance(v, Unknown):
        return v
    items = _seq(v, "element")
    i = _int(index, "element")
    if not items:
        raise _fail("element", "cannot use element function with an empty list.")
    return items[i % len(items)]  # a negative index counts from the end, wrapping too


@fn("flatten", shape=True)
def _flatten(v: Any) -> Any:
    if isinstance(v, Unknown):
        return v
    out: list[Any] = []

    def walk(items: list[Any]) -> None:
        for i in items:
            if isinstance(i, list):
                walk(i)
            elif isinstance(i, Unknown):
                raise _ShapeUnknown(i)
            else:
                out.append(i)

    try:
        walk(_seq(v, "flatten"))
    except _ShapeUnknown as exc:
        return exc.unknown
    return out


class _ShapeUnknown(Exception):
    def __init__(self, unknown: Unknown):
        self.unknown = unknown


@fn("index")
def _index(v: Any, value: Any) -> Any:
    for i, item in enumerate(_seq(v, "index")):
        if _equal(item, value):
            return i
    raise _fail("index", "item not found.")


@fn("keys", shape=True)
def _keys(v: Any) -> Any:
    if isinstance(v, Unknown):
        return v
    return sorted(_map(v, "keys"), key=lambda k: k.encode("utf-8"))


@fn("values", shape=True)
def _values(v: Any) -> Any:
    if isinstance(v, Unknown):
        return v
    m = _map(v, "values")
    return [m[k] for k in sorted(m, key=lambda k: k.encode("utf-8"))]


@fn("lookup", shape=True)
def _lookup(m: Any, key: Any, *default: Any) -> Any:
    if isinstance(m, Unknown) or isinstance(key, Unknown):
        return m if isinstance(m, Unknown) else key
    mp = _map(m, "lookup")
    k = _str(key, "lookup")
    if k in mp:
        return mp[k]
    if default:
        return default[0]
    raise EvalError(f'Invalid function argument: the given object has no attribute "{k}".')


@fn("matchkeys")
def _matchkeys(values: Any, keys: Any, searchset: Any) -> Any:
    vs, ks, ss = _seq(values, "matchkeys"), _seq(keys, "matchkeys"), _seq(searchset, "matchkeys")
    if len(vs) != len(ks):
        raise _fail("matchkeys", "length of keys and values should be equal.")
    return [v for v, k in zip(vs, ks, strict=True) if any(_equal(k, s) for s in ss)]


@fn("merge", shape=True)
def _merge(*maps: Any) -> Any:
    out: dict[str, Any] = {}
    for m in maps:
        if m is None:
            continue
        if isinstance(m, Unknown):
            return m
        out.update(_map(m, "merge"))
    return out


@fn("one", shape=True)
def _one(v: Any) -> Any:
    if isinstance(v, Unknown):
        return v
    items = _seq(v, "one")
    if len(items) > 1:
        raise EvalError("Invalid function argument: must be a list, set, or tuple value with either zero "
                        "or one elements.")
    return items[0] if items else None


@fn("range")
def _range(*args: Any) -> Any:
    if not 1 <= len(args) <= 3:
        raise EvalError("Invalid number of arguments: range accepts one to three arguments.")
    nums = [Fraction(_num(a, "range")) for a in args]
    start, step = Fraction(0), Fraction(1)
    if len(nums) == 1:
        limit = nums[0]
    else:
        start, limit = nums[0], nums[1]
        if len(nums) == 3:
            step = nums[2]
        elif limit < start:
            step = Fraction(-1)
    if step == 0:
        raise _fail("range", "step must not be zero.")
    if (step > 0 and limit < start) or (step < 0 and limit > start):
        raise _fail("range", "step must be negative when limit is less than start." if step > 0 else
                    "step must be positive when limit is greater than start.")
    out: list[Any] = []
    i = start
    while (i < limit) if step > 0 else (i > limit):
        out.append(num.normalize(i) if i.denominator != 1 else int(i))
        i += step
        if len(out) > 1024:
            raise _fail("range", "more than 1024 values were generated; either decrease the difference "
                        "between start and end or use a smaller step.")
    return out


@fn("reverse", shape=True)
def _reverse(v: Any) -> Any:
    if isinstance(v, Unknown):
        return v
    return list(reversed(_seq(v, "reverse")))


@fn("slice", shape=True)
def _slice(v: Any, start: Any, end: Any) -> Any:
    if isinstance(v, Unknown):
        return v
    items = _seq(v, "slice")
    a, b = _int(start, "slice"), _int(end, "slice")
    if a < 0:
        raise EvalError('Invalid value for "start_index" parameter: must be greater than or equal to 0.')
    if b > len(items):
        raise EvalError('Invalid value for "end_index" parameter: end index must not be greater than the '
                        'length of the list.')
    if a > b:
        raise EvalError('Invalid value for "start_index" parameter: start index must not be greater than '
                        'end index.')
    return items[a:b]


@fn("sort")
def _sort(v: Any) -> Any:
    items = _seq(v, "sort")
    if any(i is None for i in items):
        raise EvalError("Invalid function argument: given list element is null; a null string cannot be sorted.")
    return sorted((to_string(i) for i in items), key=lambda s: s.encode("utf-8"))  # type: ignore[union-attr]


@fn("setproduct")
def _setproduct(*sets: Any) -> Any:
    if len(sets) < 2:
        raise EvalError("Invalid function argument: at least two arguments are required.")
    result: list[list[Any]] = [[]]
    for s in sets:
        items = _seq(s, "setproduct")
        result = [r + [i] for r in result for i in items]
    if all(isinstance(s, TfSet) for s in sets):
        return TfSet.of(result)
    return result


def _as_set(v: Any, name: str) -> TfSet:
    return to_set(_seq(v, name)) or TfSet()


@fn("setunion")
def _setunion(*sets: Any) -> Any:
    out: list[Any] = []
    for s in sets:
        out.extend(_as_set(s, "setunion"))
    return TfSet.of(unify(out))


@fn("setintersection")
def _setintersection(first: Any, *rest: Any) -> Any:
    base = list(_as_set(first, "setintersection"))
    for s in rest:
        other = list(_as_set(s, "setintersection"))
        base = [i for i in base if any(_equal(i, o) for o in other)]
    return TfSet.of(base)


@fn("setsubtract")
def _setsubtract(a: Any, b: Any) -> Any:
    other = list(_as_set(b, "setsubtract"))
    return TfSet.of(i for i in _as_set(a, "setsubtract") if not any(_equal(i, o) for o in other))


@fn("transpose")
def _transpose(m: Any) -> Any:
    out: dict[str, list[str]] = {}
    for k, lst in _map(m, "transpose").items():
        for v in _seq(lst, "transpose"):
            out.setdefault(to_string(v), []).append(k)  # type: ignore[arg-type]
    return {k: sorted(v, key=lambda s: s.encode("utf-8")) for k, v in sorted(out.items())}


@fn("zipmap", shape=True)
def _zipmap(keys: Any, values: Any) -> Any:
    if isinstance(keys, Unknown) or isinstance(values, Unknown):
        return keys if isinstance(keys, Unknown) else values
    ks, vs = _seq(keys, "zipmap"), _seq(values, "zipmap")
    if len(ks) != len(vs):
        raise _fail("zipmap", f"number of keys ({len(ks)}) does not match number of values ({len(vs)}).")
    if any(isinstance(k, Unknown) for k in ks):
        return Unknown.merge(find_unknown(ks))
    return {_str(k, "zipmap"): v for k, v in zip(ks, vs, strict=True)}


# ---------------------------------------------------------------- type conversion


@fn("tostring")
def _tostring(v: Any) -> Any:
    return to_string(v)


@fn("tonumber")
def _tonumber(v: Any) -> Any:
    return to_number(v)


@fn("tobool")
def _tobool(v: Any) -> Any:
    return to_bool(v)


@fn("tolist", shape=True)
def _tolist(v: Any) -> Any:
    if isinstance(v, Unknown):
        return v
    return to_list(v)


@fn("toset")
def _toset(v: Any) -> Any:
    return to_set(v)


@fn("tomap", shape=True)
def _tomap(v: Any) -> Any:
    if isinstance(v, Unknown):
        return v
    return to_map(v)


@fn("sensitive", shape=True)
def _sensitive(v: Any) -> Any:
    return v


@fn("nonsensitive", shape=True)
def _nonsensitive(v: Any) -> Any:
    return v


# ---------------------------------------------------------------- encoding


@fn("jsonencode")
def _jsonencode(v: Any) -> Any:
    return json_encode(v)


@fn("jsondecode")
def _jsondecode(s: Any) -> Any:
    return json_decode(_str(s, "jsondecode"))


@fn("base64encode")
def _base64encode(s: Any) -> Any:
    return base64.b64encode(_str(s, "base64encode").encode("utf-8")).decode("ascii")


@fn("base64decode")
def _base64decode(s: Any) -> Any:
    try:
        raw = base64.b64decode(_str(s, "base64decode"), validate=True)
    except ValueError:
        raise _fail("base64decode", "failed to decode base64 data.") from None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _fail("base64decode", "the result of decoding the provided string is not valid UTF-8.") from None


@fn("urlencode")
def _urlencode(s: Any) -> Any:
    return quote_plus(_str(s, "urlencode"), safe="-_.~")


@fn("csvdecode")
def _csvdecode(s: Any) -> Any:
    rows = list(csv.reader(io.StringIO(_str(s, "csvdecode")), strict=True))
    if not rows:
        raise _fail("csvdecode", "missing header line.")
    header, out = rows[0], []
    for line, row in enumerate(rows[1:], start=2):
        if len(row) != len(header):
            raise _fail("csvdecode", f"record on line {line}: wrong number of fields.")
        out.append(dict(zip(header, row, strict=True)))
    return out


# ---------------------------------------------------------------- hashes


def _hash(name: str, algo: str, b64: bool = False) -> None:
    @fn(name)
    def impl(s: Any) -> Any:
        h = hashlib.new(algo, _str(s, name).encode("utf-8"))
        return base64.b64encode(h.digest()).decode("ascii") if b64 else h.hexdigest()


for _n, _a in (("md5", "md5"), ("sha1", "sha1"), ("sha256", "sha256"), ("sha512", "sha512")):
    _hash(_n, _a)
_hash("base64sha256", "sha256", b64=True)
_hash("base64sha512", "sha512", b64=True)

_UUID_NS = {"dns": uuid.NAMESPACE_DNS, "url": uuid.NAMESPACE_URL, "oid": uuid.NAMESPACE_OID,
            "x500": uuid.NAMESPACE_X500}


@fn("uuidv5")
def _uuidv5(namespace: Any, name: Any) -> Any:
    ns_text = _str(namespace, "uuidv5")
    ns = _UUID_NS.get(ns_text)
    if ns is None:
        try:
            ns = uuid.UUID(ns_text)
        except ValueError:
            raise _fail("uuidv5", f"uuidv5() doesn't support namespace {ns_text}.") from None
    return str(uuid.uuid5(ns, _str(name, "uuidv5")))


# ---------------------------------------------------------------- files


def _file(ctx: FnContext, path: Any, name: str) -> bytes:
    p = Path(_str(path, name))
    full = p if p.is_absolute() else ctx.base_dir / p
    try:
        return full.read_bytes()
    except OSError:
        raise EvalError(f'Invalid value for "path" parameter: no file exists at "{p}".') from None


@fn("file", context=True)
def _file_fn(ctx: FnContext, path: Any) -> Any:
    data = _file(ctx, path, "file")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise EvalError(f'Invalid value for "path" parameter: contents of "{path}" are not valid UTF-8; '
                        "use the filebase64 function to obtain the Base64 encoded contents or the other "
                        "file functions (e.g. filemd5, filesha256) to obtain file hashing results "
                        "instead.") from None


@fn("filebase64", context=True)
def _filebase64(ctx: FnContext, path: Any) -> Any:
    return base64.b64encode(_file(ctx, path, "filebase64")).decode("ascii")


@fn("fileexists", context=True)
def _fileexists(ctx: FnContext, path: Any) -> Any:
    p = Path(_str(path, "fileexists"))
    full = p if p.is_absolute() else ctx.base_dir / p
    if full.is_dir():
        raise _fail("fileexists", f'"{p}" is a directory, not a file.')
    return full.is_file()


def _file_hash(name: str, algo: str, b64: bool = False) -> None:
    @fn(name, context=True)
    def impl(ctx: FnContext, path: Any) -> Any:
        h = hashlib.new(algo, _file(ctx, path, name))
        return base64.b64encode(h.digest()).decode("ascii") if b64 else h.hexdigest()


for _n, _a in (("filemd5", "md5"), ("filesha1", "sha1"), ("filesha256", "sha256"), ("filesha512", "sha512")):
    _file_hash(_n, _a)
_file_hash("filebase64sha256", "sha256", b64=True)
_file_hash("filebase64sha512", "sha512", b64=True)


@fn("fileset", context=True)
def _fileset(ctx: FnContext, path: Any, pattern: Any) -> Any:
    base = Path(_str(path, "fileset"))
    root = base if base.is_absolute() else ctx.base_dir / base
    pat = _str(pattern, "fileset")
    found = [p.relative_to(root).as_posix() for p in root.glob(pat) if p.is_file()]
    if "**" in pat:  # doublestar: ** also matches zero directories
        found += [p.relative_to(root).as_posix() for p in root.glob(pat.replace("**/", "")) if p.is_file()]
    return TfSet.of(found)


@fn("basename")
def _basename(path: Any) -> Any:
    p = _str(path, "basename")
    stripped = p.rstrip("/")
    if not stripped:
        return "/" if p else "."
    return stripped.rsplit("/", 1)[-1]


@fn("dirname")
def _dirname(path: Any) -> Any:
    p = _str(path, "dirname")
    if "/" not in p:
        return "."
    head = p.rsplit("/", 1)[0]
    return _clean(head or "/")


def _clean(p: str) -> str:
    """Go's filepath.Clean."""
    if not p:
        return "."
    rooted = p.startswith("/")
    parts: list[str] = []
    for seg in p.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if parts and parts[-1] != "..":
                parts.pop()
            elif not rooted:
                parts.append("..")
            continue
        parts.append(seg)
    out = "/".join(parts)
    return ("/" + out) if rooted else (out or ".")


# ---------------------------------------------------------------- dates


def _parse_ts(s: Any, name: str) -> datetime:
    text = _str(s, name)
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d+)?(Z|[+-]\d{2}:\d{2})", text)
    if not m:
        raise _fail(name, f'not a valid RFC3339 timestamp: cannot use "{text}" as year.')
    frac = m.group(7) or ""
    tz = m.group(8)
    base = datetime.fromisoformat(text[: m.start(7) if frac else m.start(8)] + ("+00:00" if tz == "Z" else tz))
    if frac:
        base = base.replace(microsecond=int(frac[1:7].ljust(6, "0")))
    return base


@fn("formatdate")
def _formatdate(spec: Any, ts: Any) -> Any:
    t = _parse_ts(ts, "formatdate")
    fmt = _str(spec, "formatdate")
    out: list[str] = []
    i = 0
    tokens = ["YYYY", "YY", "MMMM", "MMM", "MM", "M", "DD", "D", "EEEE", "EEE", "hh", "h", "HH", "H", "mm",
              "m", "ss", "s", "AA", "aa", "ZZZZZ", "ZZZZ", "ZZZ", "Z"]
    off = t.utcoffset() or timedelta(0)
    mins = int(off.total_seconds() // 60)
    sign = "-" if mins < 0 else "+"
    hh, mm = divmod(abs(mins), 60)
    while i < len(fmt):
        if fmt[i] == "'":
            j = fmt.find("'", i + 1)
            if j < 0:
                raise _fail("formatdate", "unterminated literal '.")
            out.append("'" if j == i + 1 else fmt[i + 1:j])
            i = j + 1
            continue
        tok = next((tk for tk in tokens if fmt.startswith(tk, i)), None)
        if tok is None:
            if fmt[i].isalpha():
                raise _fail("formatdate", f"invalid date format verb {fmt[i]!r}.")
            out.append(fmt[i])
            i += 1
            continue
        hour12 = t.hour % 12 or 12
        out.append({
            "YYYY": f"{t.year:04d}", "YY": f"{t.year % 100:02d}", "MMMM": t.strftime("%B"),
            "MMM": t.strftime("%b"), "MM": f"{t.month:02d}", "M": str(t.month), "DD": f"{t.day:02d}",
            "D": str(t.day), "EEEE": t.strftime("%A"), "EEE": t.strftime("%a"), "hh": f"{t.hour:02d}",
            "h": str(t.hour), "HH": f"{hour12:02d}", "H": str(hour12), "mm": f"{t.minute:02d}",
            "m": str(t.minute), "ss": f"{t.second:02d}", "s": str(t.second),
            "AA": "PM" if t.hour >= 12 else "AM", "aa": "pm" if t.hour >= 12 else "am",
            "ZZZZZ": f"{sign}{hh:02d}:{mm:02d}", "ZZZZ": f"{sign}{hh:02d}{mm:02d}",
            "ZZZ": "UTC" if mins == 0 else f"{sign}{hh:02d}{mm:02d}", "Z": "Z" if mins == 0 else f"{sign}{hh:02d}:{mm:02d}",
        }[tok])
        i += len(tok)
    return "".join(out)


_DURATION = re.compile(r"([0-9]*\.?[0-9]+)(ns|us|µs|ms|s|m|h)")
_UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1, "m": 60, "h": 3600}


def _go_duration(text: str) -> timedelta:
    sign = -1 if text.startswith("-") else 1
    body = text.lstrip("+-")
    if body == "0":
        return timedelta(0)
    pos, total = 0, Fraction(0)
    for m in _DURATION.finditer(body):
        if m.start() != pos:
            break
        total += Fraction(m.group(1)) * Fraction(_UNITS[m.group(2)])
        pos = m.end()
    if pos != len(body) or not body:
        raise EvalError(f'Call to function "timeadd" failed: time: invalid duration "{text}".')
    return timedelta(seconds=float(sign * total))


def _rfc3339(t: datetime) -> str:
    off = t.utcoffset()
    base = t.strftime("%Y-%m-%dT%H:%M:%S")
    if t.microsecond:
        base += ("." + f"{t.microsecond:06d}").rstrip("0")
    if not off:
        return base + "Z"
    mins = int(off.total_seconds() // 60)
    sign = "-" if mins < 0 else "+"
    hh, mm = divmod(abs(mins), 60)
    return f"{base}{sign}{hh:02d}:{mm:02d}"


@fn("timeadd")
def _timeadd(ts: Any, duration: Any) -> Any:
    return _rfc3339(_parse_ts(ts, "timeadd") + _go_duration(_str(duration, "timeadd")))


@fn("timecmp")
def _timecmp(a: Any, b: Any) -> Any:
    ta, tb = _parse_ts(a, "timecmp").astimezone(UTC), _parse_ts(b, "timecmp").astimezone(UTC)
    return (ta > tb) - (ta < tb)


# ---------------------------------------------------------------- IP


def _network(prefix: Any, name: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
    text = _str(prefix, name)
    try:
        return ipaddress.ip_network(text, strict=False)
    except ValueError:
        raise EvalError(f'Invalid value for "prefix" parameter: invalid CIDR address: {text}.') from None


@fn("cidrhost")
def _cidrhost(prefix: Any, hostnum: Any) -> Any:
    net = _network(prefix, "cidrhost")
    n = _int(hostnum, "cidrhost")
    size = net.num_addresses
    if n < 0:
        n += size
    if not 0 <= n < size:
        raise _fail("cidrhost", f"prefix of {net.prefixlen} does not accommodate a host numbered "
                    f"{_int(hostnum, 'cidrhost')}.")
    return str(net.network_address + n)


@fn("cidrnetmask")
def _cidrnetmask(prefix: Any) -> Any:
    net = _network(prefix, "cidrnetmask")
    if net.version != 4:
        raise _fail("cidrnetmask", "only IPv4 networks are supported.")
    return str(net.netmask)


def _subnet(net: Any, newbits: int, netnum: int, name: str) -> Any:
    new_prefix = net.prefixlen + newbits
    if new_prefix > net.max_prefixlen:
        raise _fail(name, f"insufficient address space to extend prefix of {net.prefixlen} by {newbits}.")
    if not 0 <= netnum < (1 << newbits):
        raise _fail(name, f"prefix extension of {newbits} does not accommodate a subnet numbered {netnum}.")
    base = int(net.network_address) + (netnum << (net.max_prefixlen - new_prefix))
    return ipaddress.ip_network((base, new_prefix))


@fn("cidrsubnet")
def _cidrsubnet(prefix: Any, newbits: Any, netnum: Any) -> Any:
    net = _network(prefix, "cidrsubnet")
    return str(_subnet(net, _int(newbits, "cidrsubnet"), _int(netnum, "cidrsubnet"), "cidrsubnet"))


@fn("cidrsubnets")
def _cidrsubnets(prefix: Any, *newbits: Any) -> Any:
    net = _network(prefix, "cidrsubnets")
    out: list[str] = []
    next_start = int(net.network_address)
    end = int(net.broadcast_address)
    for nb in newbits:
        bits = _int(nb, "cidrsubnets")
        new_prefix = net.prefixlen + bits
        if bits < 1 or new_prefix > net.max_prefixlen:
            raise _fail("cidrsubnets", f"would extend prefix to {new_prefix} bits, which is too long for an "
                        f"IPv{net.version} address.")
        size = 1 << (net.max_prefixlen - new_prefix)
        start = -(-next_start // size) * size  # align up
        if start + size - 1 > end:
            raise _fail("cidrsubnets", f"not enough remaining address space for a subnet with a prefix of "
                        f"{new_prefix} bits after {out[-1] if out else str(net)}.")
        out.append(str(ipaddress.ip_network((start, new_prefix))))
        next_start = start + size
    return out


# ---------------------------------------------------------------- templatefile


@fn("templatefile", context=True)
def _templatefile(ctx: FnContext, path: Any, variables: Any) -> Any:
    from .evaluate import render_template_text

    data = _file(ctx, path, "templatefile")
    if not isinstance(variables, dict):
        raise EvalError('Invalid value for "vars" parameter: a map or object is required.')
    return render_template_text(data.decode("utf-8"), str(path), variables, ctx)
