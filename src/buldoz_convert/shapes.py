"""The shape of plain types (tf-convert § Inputs, provider schemas): which
arguments a Terraform type has, which are nested blocks and how they nest
(a list of objects, or one object), the value type of each attribute, and
the Python name the registry gives each one.

Read from the plain bundle of the kind (``--registries tfaws=<bundle>``: its
entries are generated from the provider's schema, 11 § Generated layer from
tfplugin schemas), else from a recorded schema (``--schema``). Without
either, every name is used as written and a block becomes a list of
objects (most providers' blocks nest as lists).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from buldoz_core.registry import Bundle, RegistryError

from .registries import ProviderSchema

__all__ = ["Shapes", "TypeShape"]

_SINGLE, _LIST, _SET, _MAP, _GROUP = 1, 2, 3, 4, 5


@dataclass
class TypeShape:
    """One resource type's arguments. ``props``: name → JSON-schema-like
    node (``type``, ``properties``, ``items``); ``names``: pointer → Python
    name; ``source``: where it came from (bundle, recording)."""

    props: dict[str, Any]
    names: dict[str, str] = field(default_factory=dict)
    required: list[str] = field(default_factory=list)
    read_only: set[str] = field(default_factory=set)
    source: str = ""
    definitions: dict[str, Any] = field(default_factory=dict)  # a native schema's #/definitions
    methods: dict[str, str] = field(default_factory=dict)  # native: pointer → set_/add_ stem (12 § A9)

    def _resolve(self, node: Any) -> Any:
        seen = 0
        while isinstance(node, dict) and isinstance(node.get("$ref"), str) and seen < 32:
            ref = node["$ref"]
            if not ref.startswith("#/definitions/"):
                return node
            node = self.definitions.get(ref.split("/")[-1], {})
            seen += 1
        return node

    def node(self, path: list[str]) -> dict[str, Any] | None:
        """The schema node at ``path`` (``*``: an array's items)."""
        node: Any = {"type": "object", "properties": self.props}
        for part in path:
            node = self._resolve(node)
            if not isinstance(node, dict):
                return None
            if node.get("type") == "array":
                node = self._resolve(node.get("items", {}))
                if part == "*":
                    continue
            if part == "*":
                return None
            props = node.get("properties") if isinstance(node, dict) else None
            if not isinstance(props, dict) or part not in props:
                return None
            node = props[part]
        node = self._resolve(node)
        return node if isinstance(node, dict) else None

    def has(self, path: list[str]) -> bool:
        return self.node(path) is not None

    def block_is_list(self, path: list[str]) -> bool:
        """A nested block at ``path`` is a list of objects (else one object)."""
        node = self.node(path)
        return node is None or node.get("type") != "object" or "additionalProperties" in node

    def value_type(self, path: list[str]) -> str | None:
        node = self.node(path)
        if not node:
            return None
        t = node.get("type")
        return t if isinstance(t, str) else None

    def py_name(self, path: list[str]) -> str:
        return self.names.get("/" + "/".join(path), path[-1])


class Shapes:
    def __init__(self, bundles: dict[str, Bundle] | None = None,
                 recordings: dict[str, ProviderSchema] | None = None):
        self.bundles = bundles or {}
        self.recordings = recordings or {}  # provider source → schema
        self._cache: dict[tuple[str, str], TypeShape | None] = {}

    def resource(self, kind: str, source: str, tf_type: str) -> TypeShape | None:
        key = (kind, tf_type)
        if key not in self._cache:
            self._cache[key] = self._from_bundle(kind, tf_type) or self._from_recording(source, tf_type)
        return self._cache[key]

    def native(self, bundle: Bundle, type_name: str) -> TypeShape | None:
        """A native type's shape: its registry schema and program names."""
        key = (bundle.ns, type_name)
        if key not in self._cache:
            shape = None
            if type_name in bundle:
                try:
                    entry = bundle.entry(type_name)
                except RegistryError:
                    entry = None
                if entry is not None:
                    schema = entry.get("schema", {})
                    shape = TypeShape(dict(schema.get("properties", {})), dict(entry.get("names", {})),
                                      list(schema.get("required", [])),
                                      {p[0] for p in entry.get("read_only", []) if len(p) == 1},
                                      f"bundle {bundle.ns}", dict(schema.get("definitions", {})))
                    shape.methods = dict(entry.get("methods") or {})
            self._cache[key] = shape
        return self._cache[key]

    def has_bundle(self, kind: str) -> bool:
        return kind in self.bundles

    def _from_bundle(self, kind: str, tf_type: str) -> TypeShape | None:
        bundle = self.bundles.get(kind)
        if bundle is None:
            return None
        type_name = f"{kind}:{tf_type}"
        if type_name not in bundle:
            return None
        try:
            entry = bundle.entry(type_name)
        except RegistryError:
            return None
        schema = entry.get("schema", {})
        return TypeShape(dict(schema.get("properties", {})), dict(entry.get("names", {})),
                         list(schema.get("required", [])),
                         {p[0] for p in entry.get("read_only", []) if len(p) == 1}, f"bundle {kind}")

    def _from_recording(self, source: str, tf_type: str) -> TypeShape | None:
        rec = self.recordings.get(source)
        if rec is None or tf_type not in rec.resources:
            return None
        required: list[str] = []
        read_only: set[str] = set()
        props = _block(rec.resources[tf_type], required, read_only)
        return TypeShape(props, {}, required, read_only, f"recording {rec.provider} {rec.version}")


def _block(block: dict[str, Any], required: list[str] | None = None,
           read_only: set[str] | None = None) -> dict[str, Any]:
    props: dict[str, Any] = {}
    for a in block.get("attributes", []):
        props[a["name"]] = {"type": _cty_kind(a.get("type"))}
        if required is not None and a.get("required"):
            required.append(a["name"])
        if read_only is not None and a.get("computed") and not (a.get("optional") or a.get("required")):
            read_only.add(a["name"])
    for b in block.get("block_types", []):
        inner = {"type": "object", "properties": _block(b.get("block", {}))}
        nesting = b.get("nesting")
        if nesting in (_SINGLE, _GROUP):
            props[b["type_name"]] = inner
        elif nesting == _MAP:
            props[b["type_name"]] = {"type": "object", "additionalProperties": inner}
        else:
            props[b["type_name"]] = {"type": "array", "items": inner}
        if required is not None and b.get("min_items", 0) >= 1 and nesting in (_SINGLE, _LIST, _SET):
            required.append(b["type_name"])
    return props


def _cty_kind(t: Any) -> str | None:
    if t == "string":
        return "string"
    if t == "number":
        return "number"
    if t == "bool":
        return "boolean"
    if isinstance(t, list) and t:
        if t[0] in ("list", "set", "tuple"):
            return "array"
        if t[0] in ("map", "object"):
            return "object"
    return None
