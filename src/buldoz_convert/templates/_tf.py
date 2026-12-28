"""Helpers of a program converted from Terraform by bdz convert.

Terraform's semantics where Python's differ (iteration order, set and
number conversions, jsonencode's spelling), the address key rule, the rules
of aws_iam_policy_document (the documents' JSON), and a few interim bridges the front-end does not offer yet (each says so). This file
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


# ---------------------------------------------------------------- IAM policy documents
#
# aws_iam_policy_document's rendering rules (hashicorp/aws 5.0 and later),
# for what bdz convert could not render as a literal: values from the
# program, dynamic blocks, source and override documents. A set becomes its
# unique elements sorted in reverse order, one element a string; ``&{`` is
# the IAM policy variable ``${`` in resources, principals and conditions.

_DOC_KEYS = ("Version", "Id", "Statement")
_STATEMENT_KEYS = (
    "Sid",
    "Effect",
    "Action",
    "NotAction",
    "Resource",
    "NotResource",
    "Principal",
    "NotPrincipal",
    "Condition",
)


def _utf8(text: str) -> bytes:
    return text.encode("utf-8")


def _policy_var(value: Any) -> Any:
    return value.replace("&{", "${") if isinstance(value, str) else value


def _policy_string(value: Any) -> Any:
    """A number or bool as the string Terraform's string set holds."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return tostring(value)
    return value


def policy_values(values: Any, variables: bool = False) -> Any:
    """A set argument (actions, resources, identifiers…) as the document
    writes it: unique, one element as itself, else sorted in reverse byte
    order (kept in order when some element is known only at apply); None
    when empty."""
    if values is None:
        return None
    if isinstance(values, (str, int, float, bool)) or not isinstance(
        values, (list, tuple, set, dict)
    ):
        values = [values]  # one value (a string, or a value known only at apply)
    out: list[Any] = []
    seen: set[str] = set()
    for v in values:
        v = _policy_string(v)
        if isinstance(v, str):
            if v in seen:
                continue
            seen.add(v)
        out.append(_policy_var(v) if variables else v)
    if not out:
        return None
    if len(out) == 1:
        return out[0]
    if all(isinstance(v, str) for v in out):
        out.sort(key=_utf8, reverse=True)
    return out


def _is_text(value: Any, text: str) -> bool:
    """``value == text`` without comparing a value known only at apply."""
    return isinstance(value, str) and value == text


def _is_star(value: Any) -> bool:
    return _is_text(value, "*") or (
        isinstance(value, list) and len(value) == 1 and _is_text(value[0], "*")
    )


def policy_principals(blocks: Any) -> Any:
    """``principals`` blocks (``{"type", "identifiers"}``) as a statement's
    Principal: identifiers grouped by type, in block order; ``*``/``*``
    alone is ``"*"``; None without blocks."""
    rendered = [
        (b["type"], policy_values(b["identifiers"], variables=True)) for b in blocks
    ]
    if len(rendered) == 1 and _is_star(rendered[0][0]) and _is_star(rendered[0][1]):
        return "*"
    out: dict[str, Any] = {}
    for kind, ids in rendered:
        ids = [] if ids is None else ids
        prev = out.get(kind)
        if isinstance(ids, list):
            out[kind] = (
                ids
                if prev is None
                else (prev if isinstance(prev, list) else [prev]) + ids
            )
        elif prev is None:
            out[kind] = ids
        else:
            out[kind] = (prev if isinstance(prev, list) else [prev]) + [ids]
    return {k: out[k] for k in sorted(out, key=_utf8)} or None


def policy_conditions(blocks: Any) -> Any:
    """``condition`` blocks (``{"test", "variable", "values"}``) as a
    statement's Condition: values in order, grouped by test and variable,
    one value as a string; None without blocks."""
    grouped: dict[str, dict[str, list[Any]]] = {}
    for b in blocks:
        values = b["values"]
        if isinstance(values, str) or not isinstance(values, (list, tuple)):
            values = [values]
        target = grouped.setdefault(b["test"], {}).setdefault(b["variable"], [])
        target.extend(_policy_var(_policy_string(v)) for v in values)
    out = {
        test: {
            var: (vals[0] if len(vals) == 1 else vals)
            for var, vals in sorted(variables.items(), key=lambda kv: _utf8(kv[0]))
        }
        for test, variables in sorted(grouped.items(), key=lambda kv: _utf8(kv[0]))
    }
    return out or None


def _reparsed(document: Any) -> dict[str, Any]:
    """A source or override document as the data source reads it back: JSON
    text parsed, principals and condition values in its spelling."""
    doc = json.loads(document) if isinstance(document, str) else dict(document)
    statements = doc.get("Statement") or []
    out_statements = []
    for s in statements:
        s = {k: v for k, v in s.items() if k in _STATEMENT_KEYS}
        for key in ("Principal", "NotPrincipal"):
            p = s.get(key)
            if isinstance(p, str):  # any string reads as "*"
                s[key] = "*"
            elif isinstance(p, dict):  # a list stays a list, sorted in reverse order
                p = {
                    k: (
                        sorted(v, key=_utf8, reverse=True)
                        if isinstance(v, list) and all(isinstance(x, str) for x in v)
                        else v
                    )
                    for k, v in p.items()
                }
                star = len(p) == 1 and _is_star(p.get("*"))
                s[key] = "*" if star else {k: p[k] for k in sorted(p, key=_utf8)}
        c = s.get("Condition")
        if isinstance(c, dict):
            blocks = [
                {"test": test, "variable": var, "values": vals}
                for test, variables in c.items()
                for var, vals in variables.items()
            ]
            s["Condition"] = policy_conditions(blocks)
        out_statements.append(s)
    out = {k: v for k, v in doc.items() if k in _DOC_KEYS}
    if out_statements:
        out["Statement"] = out_statements
    return out


def _merged(into: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    out = dict(into)
    if new.get("Id"):
        out["Id"] = new["Id"]
    if (new.get("Version") or "") > (out.get("Version") or ""):
        out["Version"] = new["Version"]
    statements = list(out.get("Statement") or [])
    for s in new.get("Statement") or []:
        sid = s.get("Sid") if isinstance(s.get("Sid"), str) else ""
        same = [
            i for i, t in enumerate(statements) if sid and _is_text(t.get("Sid"), sid)
        ]
        if same:
            statements[same[0]] = s
        else:
            statements.append(s)
    if statements:
        out["Statement"] = statements
    return out


def policy_merge(sources: Any, document: Any, overrides: Any) -> dict[str, Any]:
    """``source_policy_documents``, the document's own statements, then
    ``override_policy_documents``: a statement with the Sid of an earlier
    one replaces it, others are appended; the highest Version wins."""
    merged: dict[str, Any] = {}
    for d in sources:
        merged = _merged(merged, _reparsed(d))
    merged = _merged(merged, document)
    for d in overrides:
        merged = _merged(merged, _reparsed(d))
    return merged


def _policy_shape(doc: dict[str, Any], empty_sid: bool) -> dict[str, Any]:
    def empty(v: Any) -> bool:
        return v is None or (isinstance(v, (str, list, dict)) and not v)

    def ordered(d: dict[str, Any], keys: tuple[str, ...]) -> list[str]:
        return [k for k in keys if k in d] + [k for k in d if k not in keys]

    out: dict[str, Any] = {}
    for key in ordered(doc, _DOC_KEYS):
        value = doc[key]
        if key == "Statement" and isinstance(value, list):
            statements = []
            for s in value:
                shaped: dict[str, Any] = {}
                if empty_sid and s.get("Sid") is None:
                    shaped["Sid"] = ""
                for k in ordered(s, _STATEMENT_KEYS):
                    v = s[k]
                    if isinstance(v, dict):  # Principal, Condition: maps in key order
                        v = {
                            n: (
                                {m: v[n][m] for m in sorted(v[n], key=_utf8)}
                                if isinstance(v[n], dict)
                                else v[n]
                            )
                            for n in sorted(v, key=_utf8)
                        }
                    if not empty(v) or (k == "Sid" and empty_sid and _is_text(v, "")):
                        shaped[k] = v
                statements.append(shaped)
            value = statements
        if not empty(value):
            out[key] = value
    return out


def _plain_json(value: Any) -> bool:
    if isinstance(value, dict):
        return all(_plain_json(v) for v in value.values())
    if isinstance(value, list):
        return all(_plain_json(v) for v in value)
    return value is None or isinstance(value, (str, int, float, bool))


def policy_json(
    document: dict[str, Any], minified: bool = False, empty_sid: bool = False
) -> Any:
    """A policy document as aws_iam_policy_document's ``json`` (indented by
    two spaces) or ``minified_json``: keys in the data source's order, empty
    fields left out (``empty_sid``: ``"Sid": ""`` kept, as hashicorp/aws
    before 5.0 wrote it). A document holding values known only at apply is
    spelled at apply (``Output.json_dumps``), without Go's escapes of
    ``<``, ``>`` and ``&``."""
    shaped = _policy_shape(document, empty_sid)
    options: dict[str, Any] = (
        {"separators": (",", ":")}
        if minified
        else {"indent": 2, "separators": (",", ": ")}
    )
    if not _plain_json(shaped):
        from buldoz import Output

        return Output.json_dumps(shaped, sort_keys=False, ensure_ascii=False, **options)
    text = json.dumps(shaped, ensure_ascii=False, **options)
    for ch, esc in (
        ("<", "\\u003c"),
        (">", "\\u003e"),
        ("&", "\\u0026"),
        ("\u2028", "\\u2028"),
        ("\u2029", "\\u2029"),
    ):
        text = text.replace(ch, esc)
    return text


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
