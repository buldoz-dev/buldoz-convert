"""What the converter knows of the target types: registry bundles and their
Terraform maps (tf-convert § The tfmap artifact), and provider schemas
recorded from Terraform providers (tf-convert § Inputs).

Bundles are read through ``buldoz_core.registry`` only; no provider package
is ever imported (◆2, ◆5).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from buldoz_core.registry import Bundle, RegistryError, TfMap

from .config import normalize_source

__all__ = ["DEFAULT_DATA_SOURCES", "ProviderSchema", "Registries", "RegistryInput", "builtin_catalog"]

# Data source entries the converter holds itself until the provider's tfmap
# carries them (tf-convert § Data sources; the aws tfmap is build step C5):
# hashicorp/aws's policy document, a pure function of its arguments written
# by the converter's own mechanism, and the caller identity's account, the
# backend's. A tfmap entry for the same data source wins.
DEFAULT_DATA_SOURCES: dict[str, dict[str, dict[str, Any]]] = {
    "hashicorp/aws": {
        "aws_caller_identity": {"target": {"backend": {"account_id": "account"}}, "origin": "converter"},
        "aws_iam_policy_document": {"target": {"mechanism": "policy_document"}, "origin": "converter"},
    },
}


@dataclass(frozen=True)
class RegistryInput:
    ns: str
    path: Path


@dataclass
class Registries:
    """The bundles given (``--registries ns=path``), and for each Terraform
    provider (``hashicorp/aws``) the bundle whose tfmap maps it."""

    bundles: dict[str, Bundle] = field(default_factory=dict)
    tfmaps: dict[str, tuple[str, TfMap]] = field(default_factory=dict)  # provider source → (ns, map)
    errors: list[str] = field(default_factory=list)

    @classmethod
    def open(cls, inputs: list[RegistryInput]) -> Registries:
        reg = cls()
        for item in inputs:
            try:
                bundle = Bundle.open(item.path)
            except RegistryError as exc:
                reg.errors.append(f"--registries {item.ns}={item.path}: {exc}")
                continue
            if bundle.ns != item.ns:
                reg.errors.append(f"--registries {item.ns}={item.path}: the bundle's namespace is {bundle.ns!r}")
                continue
            reg.bundles[item.ns] = bundle
            try:
                tfmap = bundle.tfmap()
            except RegistryError as exc:
                reg.errors.append(f"--registries {item.ns}={item.path}: tfmap.json: {exc}")
                continue
            if tfmap is not None:
                reg.tfmaps[normalize_source(tfmap.provider)] = (item.ns, tfmap)
        return reg

    def data_source(self, source: str, tf_type: str) -> dict[str, Any] | None:
        """The entry for a data source of provider ``source``: its tfmap's,
        else the converter's default (``DEFAULT_DATA_SOURCES``)."""
        found = self.tfmaps.get(source)
        entry = found[1].data_sources.get(tf_type) if found else None
        return entry if entry is not None else DEFAULT_DATA_SOURCES.get(source, {}).get(tf_type)

    def tfmap_hashes(self) -> dict[str, str]:
        """namespace → ``tfmap.json`` hash (the address map's ``tfmaps``)."""
        return {ns: self.bundles[ns].manifest["files"]["tfmap.json"] for ns, _ in self.tfmaps.values()
                if ns in self.bundles}


@dataclass
class ProviderSchema:
    """A provider's resource and data source schemas, from a recording
    (``bdz-registry record``, 11 § Generated layer from tfplugin schemas)."""

    provider: str
    version: str
    resources: dict[str, dict[str, Any]]
    data_sources: dict[str, dict[str, Any]]

    @classmethod
    def from_recording(cls, path: str | Path) -> ProviderSchema:
        from buldoz_registry.tfplugin import load_recording

        doc = load_recording(path)
        if doc.get("recording") != 1 or not doc.get("licence"):
            raise ValueError(f"{path}: not a tfplugin recording (version 1, with a licence)")
        schema = doc.get("GetProviderSchema") or {}
        return cls(normalize_source(doc.get("provider", "")), str(doc.get("version", "")),
                   {k: v.get("block", {}) for k, v in (schema.get("resource_schemas") or {}).items()},
                   {k: v.get("block", {}) for k, v in (schema.get("data_source_schemas") or {}).items()})

    @staticmethod
    def names(block: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        """A block's attributes and nested block types, by name."""
        attrs = {a["name"]: a for a in block.get("attributes", [])}
        blocks = {b["type_name"]: b for b in block.get("block_types", [])}
        return attrs, blocks


@cache
def builtin_catalog() -> frozenset[str]:
    """The engine's built-in functions (``buldoz.fn.*``, 20): the names of the
    built-in bundle the engine ships, so the function ladder's rung 3 follows
    the engine's catalog. Empty when the engine is not installed."""
    try:
        from importlib import resources

        path = Path(str(resources.files("buldoz_engine").joinpath("builtin_registry")))
        bundle = Bundle.open(path)
    except (ImportError, ModuleNotFoundError, RegistryError, OSError):
        return frozenset()
    return frozenset(ref.split("::", 1)[1].split("@", 1)[0] for ref in bundle.functions())
