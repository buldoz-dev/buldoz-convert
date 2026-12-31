"""Bundle discovery (tf-convert § Inputs): a bundle not given with
``--registries`` is found the way the engine finds a ``[registries]`` pin
for ``bdz plan`` — the ``bundle/`` an installed package ``buldoz_<ns>``
ships, else the registry cache — and the program pins it by version.
Synthetic packages only: a directory on ``sys.path`` holding
``buldoz_<ns>/bundle``."""

from __future__ import annotations

import json
import shutil
import tomllib
from pathlib import Path

import pytest

from buldoz_convert import cli
from buldoz_convert.registries import Registries, locate_bundle

CASES = Path(__file__).parent / "cases"


def install(root: Path, ns: str, bundle: Path, monkeypatch) -> Path:
    """A package ``buldoz_<ns>`` shipping ``bundle`` under ``root``, importable."""
    package = root / f"buldoz_{ns}"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("raise AssertionError('a provider package is never imported')\n")
    shutil.copytree(bundle, package / "bundle")
    monkeypatch.syspath_prepend(str(root))
    return package / "bundle"


def versioned(bundle: Path, version: str, out: Path) -> Path:
    """A copy of ``bundle`` whose manifest says ``version``."""
    shutil.copytree(bundle, out)
    manifest = json.loads((out / "manifest.json").read_text())
    manifest["version"] = version
    (out / "manifest.json").write_text(json.dumps(manifest))
    return out


def written(tmp_path: Path, args: list[str], capsys) -> tuple[Path, dict]:
    """Convert on the plain path (``--plain buldoz/fake``: the plain bundle is
    the one discovered; the native fake bundle only maps)."""
    out = tmp_path / "program"
    report = tmp_path / "report.json"
    assert cli.command([*args, "--plain", "buldoz/fake", "--out", str(out), "--report", str(report)]) == 0
    capsys.readouterr()
    return out, json.loads(report.read_text())


def human_kinds(report: dict) -> list[str]:
    return [h["kind"] for h in report["needs_a_human"]]


def test_locate_package_then_cache(tffake_bundle, registry_cache, tmp_path, monkeypatch):
    assert locate_bundle("tffake", "2026.12.0") is None
    shipped = install(tmp_path / "site", "tffake", tffake_bundle, monkeypatch)
    hit = locate_bundle("tffake", "2026.12.0")
    assert (hit.path, hit.via, hit.pin) == (shipped, "buldoz_tffake", "2026.12.0")
    assert locate_bundle("tffake", None).path == shipped
    # another version asked: the cache's copy of that version first, else the shipped one (reported later)
    assert locate_bundle("tffake", "2027.1.0").path == shipped
    cached = versioned(tffake_bundle, "2027.1.0", registry_cache / "tffake" / "2027.1.0")
    hit = locate_bundle("tffake", "2027.1.0")
    assert (hit.path, hit.via, hit.pin) == (cached, "cache", "2027.1.0")
    assert locate_bundle("tffake", "2027.1.0", use_cache=False).path == shipped


def test_discover_keeps_native_bundles_with_a_tfmap_only(fake_registry, tffake_bundle, tmp_path, monkeypatch):
    install(tmp_path / "a", "fake", fake_registry, monkeypatch)
    install(tmp_path / "b", "other", tffake_bundle, monkeypatch)  # tffake's ns: refused
    reg = Registries.open([])
    reg.discover({}, {"fake": "buldoz/fake"})
    assert list(reg.bundles) == ["fake"] and reg.tfmaps["buldoz/fake"][0] == "fake"
    reg = Registries.open([])
    reg.discover({}, {"fake": "example/other"})  # its tfmap maps buldoz/fake, not this provider
    assert reg.bundles == {} and reg.errors == []
    reg = Registries.open([])
    reg.discover({"other": None}, {})
    assert reg.errors and "namespace is 'tffake'" in reg.errors[0]


def test_found_bundles_convert_as_given_ones(fake_registry, tffake_bundle, tmp_path, monkeypatch,
                                             capsys):
    """tests/cases/plain with no --registries at all: the native fake bundle
    and the plain tffake bundle are found installed, the program is the one
    written with both given, except that [registries] pins tffake by version."""
    given_out, given = written(tmp_path / "given", [str(CASES / "plain"), "--registries", f"fake={fake_registry}",
                                                    "--registries", f"tffake={tffake_bundle}"], capsys)
    install(tmp_path / "site", "fake", fake_registry, monkeypatch)
    shipped = install(tmp_path / "site2", "tffake", tffake_bundle, monkeypatch)
    found_out, found = written(tmp_path / "found", [str(CASES / "plain")], capsys)
    files = sorted(p.relative_to(given_out).as_posix() for p in given_out.rglob("*") if p.is_file())
    assert files == sorted(p.relative_to(found_out).as_posix() for p in found_out.rglob("*") if p.is_file())
    for rel in set(files) - {"buldoz.toml"}:
        assert (found_out / rel).read_text() == (given_out / rel).read_text(), rel
    assert found["needs_a_human"] == given["needs_a_human"]
    assert "registry_bundle" not in human_kinds(found)
    toml = tomllib.loads((found_out / "buldoz.toml").read_text())
    assert toml["registries"] == {"tffake": "2026.12.0"}
    assert tomllib.loads((given_out / "buldoz.toml").read_text())["registries"] == \
        {"tffake": {"path": str(tffake_bundle)}}
    # the engine resolves that pin to the same bundle for `bdz plan` (13 § Configuration)
    engine_config = pytest.importorskip("buldoz_engine.config")
    dirs, _ = engine_config._registries(toml["registries"], found_out)
    assert Path(dirs["tffake"]) == shipped


def test_registries_override_discovery(fake_registry, tffake_bundle, tmp_path, monkeypatch, capsys):
    install(tmp_path / "site", "tffake", versioned(tffake_bundle, "1.0.0", tmp_path / "old"), monkeypatch)
    out, _ = written(tmp_path, [str(CASES / "plain"), "--registries", f"fake={fake_registry}",
                                "--registries", f"tffake={tffake_bundle}"], capsys)
    assert tomllib.loads((out / "buldoz.toml").read_text())["registries"] == \
        {"tffake": {"path": str(tffake_bundle)}}


def test_missing_bundle_needs_a_human(fake_registry, tmp_path, capsys):
    out, report = written(tmp_path, [str(CASES / "plain"), "--registries", f"fake={fake_registry}"], capsys)
    [item] = [h for h in report["needs_a_human"] if h["kind"] == "registry_bundle"]
    assert item["message"].startswith("[registries] tffake: no registry bundle for buldoz/fake (not given with "
                                      "--registries, not shipped by an installed package buldoz_tffake, not in "
                                      "the registry cache registries/tffake/<version>): attribute types are unknown")
    assert f"- [ ] {item['message']}" in (out / "CONVERSION.md").read_text()
    assert "# tffake = { path = \"…\" }  # TODO(bdz convert)" in (out / "buldoz.toml").read_text()


@pytest.fixture
def locked_case(tmp_path) -> Path:
    """tests/cases/plain with a lock file pinning buldoz/fake 2026.12.0."""
    case = tmp_path / "case"
    shutil.copytree(CASES / "plain", case, ignore=shutil.ignore_patterns("expected*"))
    (case / ".terraform.lock.hcl").write_text('provider "registry.opentofu.org/buldoz/fake" {\n'
                                              '  version = "2026.12.0"\n}\n')
    return case


def test_cache_holds_the_locked_version(locked_case, fake_registry, tffake_bundle, registry_cache, tmp_path,
                                        monkeypatch, capsys):
    """The installed package ships another version: the cache's copy of the
    locked one wins, as for the engine."""
    install(tmp_path / "site", "tffake", versioned(tffake_bundle, "2027.1.0", tmp_path / "newer"), monkeypatch)
    shutil.copytree(tffake_bundle, registry_cache / "tffake" / "2026.12.0")
    out, report = written(tmp_path, [str(locked_case), "--registries", f"fake={fake_registry}"], capsys)
    toml = tomllib.loads((out / "buldoz.toml").read_text())
    assert toml["registries"] == {"tffake": "2026.12.0"}
    assert toml["providers"]["tffake"]["version"] == "2026.12.0"
    assert not {"provider_version", "registry_bundle"} & set(human_kinds(report))


def test_another_version_is_reported(locked_case, fake_registry, tffake_bundle, tmp_path, monkeypatch, capsys):
    install(tmp_path / "site", "tffake", versioned(tffake_bundle, "2027.1.0", tmp_path / "newer"), monkeypatch)
    out, report = written(tmp_path, [str(locked_case), "--registries", f"fake={fake_registry}"], capsys)
    assert tomllib.loads((out / "buldoz.toml").read_text())["registries"] == {"tffake": "2027.1.0"}
    [item] = [h for h in report["needs_a_human"] if h["kind"] == "provider_version"]
    assert item["message"] == ("[providers] tffake: the lock file pins buldoz/fake 2026.12.0; the plain bundle used "
                               "is 2027.1.0 (buldoz_tffake)")
