"""What the converter knows of the target types: registry bundles and their
Terraform maps (tf-convert § The tfmap artifact), and provider schemas
recorded from Terraform providers (tf-convert § Inputs).

Bundles are read through ``buldoz_core.registry`` only; no provider package
is ever imported (◆2, ◆5). A bundle not given with ``--registries`` is
found the way the engine finds a ``[registries] <ns> = "<version>"`` pin
for ``bdz plan`` (13 § Configuration, ``buldoz_engine.config``): the
``bundle`` directory of the installed Python package ``buldoz_<ns>`` (located,
not imported), else the registry cache
``$XDG_CACHE_HOME/buldoz/registries/<ns>/<version>``.
"""

from __future__ import annotations

import importlib.util
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from buldoz_core.registry import Bundle, RegistryError, TfMap

from .config import normalize_source

__all__ = ["DEFAULT_DATA_SOURCES", "Found", "ProviderSchema", "Registries", "RegistryInput", "builtin_catalog",
           "locate_bundle"]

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


@dataclass(frozen=True)
class Found:
    """Where a bundle came from. ``via``: ``--registries``, ``buldoz_<ns>``
    (the package shipping it) or ``cache``; ``pin``: the ``[registries]``
    value the engine resolves to the same bundle (its version), None for a
    bundle given by path (written ``{ path = … }``)."""

    path: Path
    via: str
    version: str | None = None
    pin: str | None = None


def _bundle_version(directory: Path) -> str | None:
    try:
        return str(json.loads((directory / "manifest.json").read_text("utf-8"))["version"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def cache_dir() -> Path:
    """The engine's registry cache (13: caches live in ``~/.cache/buldoz/``)."""
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "buldoz" / "registries"


def locate_bundle(ns: str, version: str | None, *, use_cache: bool = True) -> Found | None:
    """The bundle of namespace ``ns`` the engine would use: the one the
    installed package ``buldoz_<ns>`` ships (``bundle/``) when its version is
    ``version`` (or no version is asked), else the cached
    ``registries/<ns>/<version>``, else the shipped one of another version
    (the caller reports the difference), else None. The package is located
    with ``importlib.util.find_spec``, never imported."""
    shipped: Found | None = None
    try:
        spec = importlib.util.find_spec(f"buldoz_{ns}")
    except (ImportError, ValueError):
        spec = None
    if spec is not None and spec.submodule_search_locations:
        directory = Path(list(spec.submodule_search_locations)[0]) / "bundle"
        found_version = _bundle_version(directory)
        if found_version is not None:
            shipped = Found(directory, f"buldoz_{ns}", found_version, found_version)
    if shipped is not None and (version is None or shipped.version == version):
        return shipped
    if use_cache and version:
        cached = cache_dir() / ns / version
        if _bundle_version(cached) is not None:
            return Found(cached, "cache", version, version)
    return shipped


@dataclass
class Registries:
    """The bundles given (``--registries ns=path``) or found (``discover``),
    and for each Terraform provider (``hashicorp/aws``) the bundle whose tfmap
    maps it."""

    bundles: dict[str, Bundle] = field(default_factory=dict)
    tfmaps: dict[str, tuple[str, TfMap]] = field(default_factory=dict)  # provider source → (ns, map)
    errors: list[str] = field(default_factory=list)
    found: dict[str, Found] = field(default_factory=dict)  # ns → where its bundle came from
    given: set[str] = field(default_factory=set)  # namespaces named by --registries (found or in error)

    @classmethod
    def open(cls, inputs: list[RegistryInput]) -> Registries:
        reg = cls()
        for item in inputs:
            reg.given.add(item.ns)
            error = reg._add(item.ns, Found(item.path, "--registries"))
            if error:
                reg.errors.append(f"--registries {item.ns}={item.path}: {error}")
        return reg

    def _add(self, ns: str, found: Found, *, source: str | None = None) -> str | None:
        """Open ``found``'s bundle as namespace ``ns``; ``source``: keep it only
        if its tfmap maps that provider (a native candidate). An error text,
        or None."""
        try:
            bundle = Bundle.open(found.path)
        except RegistryError as exc:
            return str(exc)
        if bundle.ns != ns:
            return f"the bundle's namespace is {bundle.ns!r}"
        try:
            tfmap = bundle.tfmap()
        except RegistryError as exc:
            self.bundles[ns], self.found[ns] = bundle, found
            return f"tfmap.json: {exc}"
        if source is not None and (tfmap is None or normalize_source(tfmap.provider) != source):
            return None
        self.bundles[ns], self.found[ns] = bundle, found
        if tfmap is not None:
            self.tfmaps[normalize_source(tfmap.provider)] = (ns, tfmap)
        return None

    def discover(self, plain: Mapping[str, str | None], native: Mapping[str, str]) -> None:
        """Find the bundles not given with ``--registries`` (``locate_bundle``):
        ``plain``: the plain kinds the configuration uses → the provider
        version its lock file pins (None: no entry); ``native``: candidate
        native namespaces (a provider's name, ``aws``) → provider source,
        kept only when the bundle's tfmap maps that provider. A bundle that
        cannot be opened is an error, as when given."""
        for ns, version in sorted(plain.items()):
            if ns in self.given or ns in self.bundles:
                continue
            hit = locate_bundle(ns, version)
            if hit is not None:
                error = self._add(ns, hit)
                if error:
                    self.errors.append(f"the {ns} bundle found at {hit.path} ({hit.via}): {error}")
        for ns, source in sorted(native.items()):
            if ns in self.given or ns in self.bundles or ns in plain or source in self.tfmaps:
                continue
            hit = locate_bundle(ns, None, use_cache=False)
            if hit is not None:
                error = self._add(ns, hit, source=source)
                if error:
                    self.errors.append(f"the {ns} bundle found at {hit.path} ({hit.via}): {error}")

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
