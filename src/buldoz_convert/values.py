"""Terraform values at convert time, and cty's conversions.

A value is plain Python: ``str``, a number (``num``), ``bool``, ``None``
(null), ``list`` (a tuple or a list), ``dict`` (an object or a map),
``TfSet``, or ``Unknown``, which may also sit inside a collection (cty's
unknowns do too: a list of known length whose elements are not known).

``Unknown`` carries what it depends on (``refs``) and whether that is only
configuration (``config``: a variable with no value at convert time) or the
world (a resource attribute, a data source, ``timestamp()``): tf-convert §
Partial evaluation's config-dependent and unknown statuses.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from fractions import Fraction
from typing import Any

from . import num

__all__ = ["EvalError", "TfSet", "Unknown", "find_unknown", "has_unknown", "json_encode", "json_text",
           "to_bool", "to_list", "to_map", "to_number", "to_set", "to_string", "type_name", "unify"]


class EvalError(Exception):
    """An expression Terraform itself would refuse (a function's error)."""


class Unknown:
    """A value not known at convert time."""

    __slots__ = ("config", "refs")

    def __init__(self, refs: Iterable[str] = (), config: bool = False):
        self.refs = frozenset(refs)
        self.config = config

    @staticmethod
    def merge(values: Iterable[Unknown]) -> Unknown:
        values = list(values)
        refs: set[str] = set()
        for v in values:
            refs |= v.refs
        return Unknown(refs, config=all(v.config for v in values))

    def __repr__(self) -> str:
        return f"Unknown({sorted(self.refs)}{', config' if self.config else ''})"


class TfSet(list):
    """A set, in cty's iteration order (strings lexically, numbers ascending,
    false before true; other elements by their JSON spelling)."""

    @classmethod
    def of(cls, items: Iterable[Any]) -> TfSet:
        out: list[Any] = []
        seen: set[str] = set()
        for item in items:
            key = _key(item)
            if key not in seen:
                seen.add(key)
                out.append(item)
        if all(isinstance(i, str) for i in out):
            out.sort(key=lambda s: s.encode("utf-8"))
        elif all(num.is_number(i) for i in out):
            out.sort(key=Fraction)
        elif all(isinstance(i, bool) for i in out):
            out.sort()
        else:
            out.sort(key=_key)
        return cls(out)


def _key(v: Any) -> str:
    return json.dumps(_plain(v), sort_keys=True, default=str)


def _plain(v: Any) -> Any:
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return v
    if num.is_number(v):
        return {"#n": num.format_number(v)}
    if isinstance(v, TfSet):
        return {"#set": [_plain(i) for i in v]}
    if isinstance(v, list):
        return [_plain(i) for i in v]
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    return repr(v)


def find_unknown(v: Any) -> list[Unknown]:
    """Every ``Unknown`` in ``v``."""
    if isinstance(v, Unknown):
        return [v]
    if isinstance(v, list):
        return [u for i in v for u in find_unknown(i)]
    if isinstance(v, dict):
        return [u for i in v.values() for u in find_unknown(i)]
    return []


def has_unknown(v: Any) -> bool:
    return bool(find_unknown(v))


def type_name(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, str):
        return "string"
    if num.is_number(v):
        return "number"
    if isinstance(v, TfSet):
        return "set"
    if isinstance(v, list):
        return "tuple"
    if isinstance(v, dict):
        return "object"
    return "unknown"


# ---------------------------------------------------------------- conversions


def to_string(v: Any, what: str = "value") -> str | None:
    if v is None or isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if num.is_number(v):
        return num.format_number(v)
    raise EvalError(f"Invalid {what}: string required, got {type_name(v)}.")


def to_number(v: Any, what: str = "value") -> num.Number | None:
    if v is None or (num.is_number(v)):
        return v
    if isinstance(v, str):
        try:
            return num.parse(v)
        except ValueError:
            raise EvalError(f"Invalid {what}: cannot convert {v!r} to number; given string must be a decimal "
                            "representation of a number.") from None
    raise EvalError(f"Invalid {what}: number required, got {type_name(v)}.")


def to_bool(v: Any, what: str = "value") -> bool | None:
    if v is None or isinstance(v, bool):
        return v
    if v == "true" and isinstance(v, str):
        return True
    if v == "false" and isinstance(v, str):
        return False
    raise EvalError(f"Invalid {what}: bool required, got {type_name(v)}.")


def _is_primitive(v: Any) -> bool:
    return v is None or isinstance(v, str | bool) or num.is_number(v)


def unify(items: list[Any], what: str = "value") -> list[Any]:
    """cty's unification of collection elements: mixed primitives become
    strings (all numbers stay numbers, all bools stay bools)."""
    known = [i for i in items if i is not None and not isinstance(i, Unknown)]
    if not known:
        return list(items)
    kinds = {type_name(i) for i in known}
    if len(kinds) == 1:
        return list(items)
    if all(_is_primitive(i) for i in known):
        return [i if i is None or isinstance(i, Unknown) else to_string(i) for i in items]
    if kinds <= {"tuple", "set"}:
        return list(items)
    if kinds <= {"object"}:
        return list(items)
    raise EvalError(f"Invalid {what}: all elements must have the same type ({', '.join(sorted(kinds))}).")


def to_list(v: Any, what: str = "value") -> list[Any] | None:
    if v is None:
        return None
    if isinstance(v, list):
        return unify(list(v), what)
    raise EvalError(f"Invalid {what}: list required, got {type_name(v)}.")


def to_set(v: Any, what: str = "value") -> TfSet | None:
    if v is None:
        return None
    if isinstance(v, list):
        items = unify(list(v), what)
        if any(isinstance(i, Unknown) for i in items):
            raise _UnknownSet(Unknown.merge(find_unknown(items)))
        return TfSet.of(items)
    raise EvalError(f"Invalid {what}: set required, got {type_name(v)}.")


class _UnknownSet(Exception):
    """A set with an unknown element is wholly unknown (its size is not known)."""

    def __init__(self, unknown: Unknown):
        self.unknown = unknown


def to_map(v: Any, what: str = "value") -> dict[str, Any] | None:
    if v is None:
        return None
    if isinstance(v, dict):
        keys = list(v)
        return dict(zip(keys, unify([v[k] for k in keys], what), strict=True))
    raise EvalError(f"Invalid {what}: map required, got {type_name(v)}.")


# ---------------------------------------------------------------- JSON


def json_text(v: Any) -> Any:
    """``v`` as JSON-able data (numbers as their JSON number spelling)."""
    if isinstance(v, Unknown):
        raise EvalError("unknown value")
    if num.is_number(v):
        return _RawNumber(num.format_number(v))
    if isinstance(v, list):
        return [json_text(i) for i in v]
    if isinstance(v, dict):
        return {k: json_text(v[k]) for k in sorted(v)}
    return v


class _RawNumber(float):
    """A number the encoder writes as its exact spelling."""

    def __new__(cls, text: str):
        obj = super().__new__(cls, 0.0)
        obj.text = text  # type: ignore[attr-defined]
        return obj

    def __repr__(self) -> str:
        return self.text  # type: ignore[attr-defined]


def json_encode(v: Any) -> str:
    """Terraform's ``jsonencode``: compact, object keys sorted, Go's escaping
    of ``<``, ``>``, ``&``, U+2028 and U+2029."""
    data = json_text(v)
    encoder = json.JSONEncoder(separators=(",", ":"), ensure_ascii=False, check_circular=False)
    text = "".join(_iterencode(encoder, data))
    for ch, esc in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026"), ("\u2028", "\\u2028"),
                    ("\u2029", "\\u2029")):
        text = text.replace(ch, esc)
    return text


def _iterencode(encoder: json.JSONEncoder, data: Any):
    if isinstance(data, _RawNumber):
        yield data.text  # type: ignore[attr-defined]
    elif isinstance(data, list):
        yield "["
        for i, item in enumerate(data):
            if i:
                yield ","
            yield from _iterencode(encoder, item)
        yield "]"
    elif isinstance(data, dict):
        yield "{"
        for i, (k, item) in enumerate(data.items()):
            if i:
                yield ","
            yield encoder.encode(k)
            yield ":"
            yield from _iterencode(encoder, item)
        yield "}"
    else:
        yield encoder.encode(data)


def json_decode(text: str) -> Any:
    """Terraform's ``jsondecode``: numbers as cty numbers."""
    try:
        data = json.loads(text, parse_float=num.parse, parse_int=num.parse,
                          parse_constant=lambda c: (_ for _ in ()).throw(EvalError(f"invalid JSON: {c}")))
    except json.JSONDecodeError as exc:
        raise EvalError(f"Call to function \"jsondecode\" failed: {exc.msg}.") from None
    return data
