"""Helpers of a program converted from Terraform by bdz convert.

Terraform's semantics where Python's differ (iteration order, set and
number conversions, jsonencode's spelling), the address key rule, and a few
interim bridges the front-end does not offer yet (each says so). This file
is yours: edit or inline it as the program evolves.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

_KEY = re.compile(r"^[A-Za-z0-9_.@+=-]+$")
_KEY_OTHER = re.compile(r"[^A-Za-z0-9_.@+=-]")


def todo(expression: str) -> Any:
    """A value bdz convert could not write (see the TODO comment above the
    statement and CONVERSION.md): None, so the property is left out.
    Replace each call with the real value."""
    return None


# ---------------------------------------------------------------- addresses


def _slug(key: str) -> str:
    return key if _KEY.match(key) else (_KEY_OTHER.sub("-", key) or "-")


def key(value: Any, among: Any = None) -> str:
    """A for_each key as an address key (01's key charset ``[A-Za-z0-9_.@+=-]``):
    other characters become ``-``; when another key of ``among`` gives the
    same slug, ``-`` and 8 hex digits of the key's sha256 are added (the rule
    tf-address-map.json records as ``key: slug``)."""
    text = str(value)
    if _KEY.match(text):
        return text
    slug = _slug(text)
    if among is not None and any(
        other != text and _slug(other) == slug for other, _ in each(among)
    ):
        slug += "-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    return slug


# ---------------------------------------------------------------- iteration


class Set(list):
    """A Terraform set: unique elements in Terraform's order (strings sorted)."""


def toset(values: Any) -> Set:
    out: list[Any] = []
    for v in values:
        if v not in out:
            out.append(v)
    if all(isinstance(v, str) for v in out):
        out.sort(key=lambda s: s.encode("utf-8"))
    elif all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in out):
        out.sort()
    return Set(out)


def each(collection: Any) -> list[tuple[Any, Any]]:
    """``for_each``'s instances: a map's entries in key order, a set's
    elements as (element, element)."""
    if isinstance(collection, dict):
        return sorted(collection.items(), key=lambda kv: kv[0].encode("utf-8"))
    return [(v, v) for v in toset(collection)]


def items(collection: Any) -> list[tuple[Any, Any]]:
    """A ``for`` expression's or ``dynamic`` block's (key, value) pairs: a
    map in key order, a set as (element, element), a list with its indexes."""
    if isinstance(collection, dict):
        return sorted(collection.items(), key=lambda kv: kv[0].encode("utf-8"))
    if isinstance(collection, Set):
        return [(v, v) for v in collection]
    return list(enumerate(collection))


def splat(value: Any) -> list[Any]:
    """A splat's source: a list as is, null as [], a single value as [value]."""
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def values(mapping: dict[str, Any]) -> list[Any]:
    return [v for _, v in items(mapping)]


def element(values: list[Any], index: int) -> Any:
    return values[index % len(values)]


def flatten(values: Any) -> list[Any]:
    out: list[Any] = []
    for v in values:
        if isinstance(v, list):
            out.extend(flatten(v))
        else:
            out.append(v)
    return out


def distinct(values: list[Any]) -> list[Any]:
    out: list[Any] = []
    for v in values:
        if v not in out:
            out.append(v)
    return out


def compact(values: list[Any]) -> list[Any]:
    return [v for v in values if v is not None and v != ""]


def coalesce(*values: Any) -> Any:
    for v in values:
        if v is not None and v != "":
            return v
    raise ValueError("coalesce: no non-null, non-empty argument")


def one(values: list[Any]) -> Any:
    if len(values) > 1:
        raise ValueError("one: the list has more than one element")
    return values[0] if values else None


def setunion(*sets: Any) -> Set:
    return toset([v for s in sets for v in s])


def setintersection(first: Any, *others: Any) -> Set:
    return toset([v for v in first if all(v in o for o in others)])


def setsubtract(a: Any, b: Any) -> Set:
    return toset([v for v in a if v not in b])


# ---------------------------------------------------------------- conversions and strings


def tostring(value: Any) -> Any:
    """Terraform's string conversion: true/false, numbers without a trailing .0."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def tonumber(value: Any) -> Any:
    if value is None or (
        isinstance(value, (int, float)) and not isinstance(value, bool)
    ):
        return value
    number = float(value)
    return (
        int(number)
        if number.is_integer()
        and "." not in str(value)
        and "e" not in str(value).lower()
        else number
    )


def tobool(value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if value in ("true", "false"):
        return value == "true"
    raise ValueError(f"tobool: {value!r} is not a bool")


def jsonencode(value: Any) -> str:
    """Terraform's jsonencode: compact, keys sorted, ``<``, ``>``, ``&``,
    U+2028 and U+2029 escaped (a value known at synth)."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    for ch, esc in (
        ("<", "\\u003c"),
        (">", "\\u003e"),
        ("&", "\\u0026"),
        ("\u2028", "\\u2028"),
        ("\u2029", "\\u2029"),
    ):
        text = text.replace(ch, esc)
    return text


def replace(text: str, search: str, replacement: str) -> str:
    """Terraform's replace: a ``/regex/`` search is a regular expression
    (``$1`` in the replacement is a group)."""
    if len(search) > 1 and search.startswith("/") and search.endswith("/"):
        return re.sub(
            search[1:-1], re.sub(r"\$\{?(\d+)\}?", r"\\\1", replacement), text
        )
    return text.replace(search, replacement)


def substr(text: str, offset: int, length: int) -> str:
    if offset < 0:
        offset += len(text)
    return text[offset:] if length < 0 else text[offset : offset + length]


def title(text: str) -> str:
    return re.sub(r"\b([a-z])", lambda m: m.group(1).upper(), text)


# ---------------------------------------------------------------- interim bridges


def declare(
    component: Any, type_: str, name: str, instance_key: str | None, opts: Any
) -> None:
    """Interim: declare a component with an instance key (a module call's
    count or for_each). ``ComponentResource`` takes no key yet."""
    from buldoz import ComponentResource
    from buldoz.origin import node_origin

    if instance_key is None:
        ComponentResource.__init__(component, type_, name, None, opts)
    else:
        component._declare(type_, name, instance_key, opts, node_origin())


def resources_of(component: Any) -> list[Any]:
    """Interim: the resources declared under a component, for ``depends_on``
    (until a component in ``depends_on`` stands for its resources)."""
    from buldoz._program import program

    prefix = component.address_prefix + "/"
    return [
        r
        for address, r in sorted(program().resources.items())
        if address.startswith(prefix)
    ]


def provider(component: Any, ns: str) -> Any:
    """Interim: the provider of namespace ``ns`` a component's children get
    (passed down, else the program's default)."""
    from buldoz.components import providers_of
    from buldoz.resource import _default_provider

    found = providers_of(component).get(ns) if component is not None else None
    return found or _default_provider(ns, {"file": "_tf.py", "line": 1})
