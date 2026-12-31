"""Shared fixtures: the fake bundle and the recorded schema of the fake's
plain twin, read from the engine checkout next to this repository (the
pinned BULDOZ_REV in CI; README § Development). The converter's tests use
the fake alone, never a provider package."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def engine_repo() -> Path:
    path = Path(os.environ.get("BULDOZ_REPO", REPO.parent / "buldoz"))
    if not (path / "docs" / "specs" / "m0" / "fake-registry" / "manifest.json").is_file():
        pytest.fail(f"the engine repository is not checked out at {path} (set BULDOZ_REPO)")
    return path


@pytest.fixture(scope="session")
def fake_registry() -> Path:
    return engine_repo() / "docs" / "specs" / "m0" / "fake-registry"


@pytest.fixture(scope="session")
def fake_recording() -> Path:
    return engine_repo() / "docs" / "specs" / "m0" / "fake-plain" / "recording.json"


@pytest.fixture(scope="session")
def tffake_bundle(tmp_path_factory, fake_recording) -> Path:
    """The fake's plain twin as a plain bundle (namespace tffake), generated
    from its recorded schema as buldoz-aws generates tfaws."""
    from buldoz_registry.build import build, tfplugin_layer

    out = tmp_path_factory.mktemp("tffake") / "bundle"
    build([tfplugin_layer(fake_recording, ns="tffake")], ns="tffake", version="2026.12.0", out_dir=out)
    return out


@pytest.fixture(autouse=True)
def registry_cache(tmp_path_factory, monkeypatch) -> Path:
    """An empty registry cache of its own for each test: bundle discovery
    (``registries.locate_bundle``) never reads the machine's
    ``~/.cache/buldoz/registries``."""
    cache = tmp_path_factory.mktemp("xdg-cache")
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    return cache / "buldoz" / "registries"


NATIVE_CASE = REPO / "tests" / "cases" / "native"


@pytest.fixture(scope="session")
def shaped_bundle(tmp_path_factory, fake_registry) -> Path:
    """The fake bundle with the test's own tfmap instead of the fake's: the
    Terraform-shaped twin ``example/shaped`` (tests/cases/native/tfmap)
    mapped onto the fake's native types, compiled and checked against
    their entries as the bundle build does (its root does not move)."""
    import shutil

    from buldoz_core.registry import Bundle
    from buldoz_registry.tfmap import compile_tfmap, load_tfmap, write_tfmap

    out = tmp_path_factory.mktemp("shaped") / "bundle"
    shutil.copytree(fake_registry, out)
    bundle = Bundle.open(out)
    entries = {t: bundle.entry(t) for t in bundle.types()}
    doc, per_entry, whole = compile_tfmap(load_tfmap("example/shaped", NATIVE_CASE / "tfmap"), entries)
    assert not per_entry and not whole, (per_entry, whole)
    write_tfmap(out, doc)
    return out


@pytest.fixture(scope="session")
def tfshaped_bundle(tmp_path_factory) -> Path:
    """The shaped twin's plain bundle (namespace tfshaped), from its recording."""
    from buldoz_registry.build import build, tfplugin_layer

    out = tmp_path_factory.mktemp("tfshaped") / "bundle"
    build([tfplugin_layer(NATIVE_CASE / "recording.json", ns="tfshaped")], ns="tfshaped", version="1.0.0",
          out_dir=out)
    return out
