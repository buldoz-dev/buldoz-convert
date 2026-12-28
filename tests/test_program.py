"""The program C3 and C6 write (tf-convert § Testing, construct cases, Python
half), on configurations of the fake's plain twin:

- the printed files are golden (``tests/cases/<case>/expected/``);
- the program synthesizes through the SDK (``buldoz.testing.synth``) with
  the plain bundle generated from the twin's recorded schema, and its IR
  equals ``expected.ir.json``;
- ``ruff check`` and ``ruff format --check`` leave it unchanged;
- the address map validates against the engine's schema.

Regenerate with ``BULDOZ_UPDATE_SNAPSHOTS=1 uv run pytest tests/test_program.py``
and review the diff.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from conftest import engine_repo

from buldoz_convert.config import load
from buldoz_convert.pipeline import convert
from buldoz_convert.registries import ProviderSchema, Registries, RegistryInput

CASES = Path(__file__).parent / "cases"
UPDATE = os.environ.get("BULDOZ_UPDATE_SNAPSHOTS") == "1"
BUNDLE_MARK = "<tffake bundle>"
# Config values a test gives where the converted program leaves a key for the importer.
FILL = {"default_account": "000000000001"}


@pytest.fixture(scope="session")
def tffake_bundle(tmp_path_factory, fake_recording) -> Path:
    """The fake's plain twin as a plain bundle (namespace tffake), generated
    from its recorded schema as buldoz-aws generates tfaws."""
    from buldoz_registry.build import build, tfplugin_layer

    out = tmp_path_factory.mktemp("tffake") / "bundle"
    build([tfplugin_layer(fake_recording, ns="tffake")], ns="tffake", version="2026.12.0", out_dir=out)
    return out


def run_case(name: str, fake_registry: Path, tffake: Path | None) -> dict[str, str]:
    inputs = [RegistryInput("fake", fake_registry)]
    if tffake is not None:
        inputs.append(RegistryInput("tffake", tffake))
    registries = Registries.open(inputs)
    assert registries.errors == []
    schemas = {}
    if (CASES / name / "schema.json").is_file():
        schema = ProviderSchema.from_recording(CASES / name / "schema.json")
        schemas[schema.provider] = schema
    conversion = convert(load(CASES / name), registries, schemas, {}, root_label=f"tests/cases/{name}",
                         stack=name, project=name, plain_paths={"tffake": tffake} if tffake else {})
    files = dict(conversion.files)
    if tffake is not None:
        files["buldoz.toml"] = files["buldoz.toml"].replace(str(tffake), BUNDLE_MARK)
    return files


def check_files(case: str, files: dict[str, str]) -> None:
    from buldoz_convert.writer import helpers_text

    assert files["_tf.py"] == helpers_text()  # the helpers as shipped: not repeated in each golden
    files = {k: v for k, v in files.items() if k != "_tf.py"}
    expected = CASES / case / "expected"
    if UPDATE:
        for rel, text in files.items():
            path = expected / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    written = sorted(p.relative_to(expected).as_posix() for p in expected.rglob("*") if p.is_file())
    assert written == sorted(files), f"{expected}: run with BULDOZ_UPDATE_SNAPSHOTS=1"
    for rel, text in files.items():
        assert text == (expected / rel).read_text(), f"{case}/expected/{rel} differs"


def materialize(files: dict[str, str], out: Path, tffake: Path) -> Path:
    for rel, text in files.items():
        path = out / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text.replace(BUNDLE_MARK, str(tffake)))
    return out


def normalized_ir(ir: dict) -> dict:
    """The IR without what depends on the run (origins, lock and bundle hashes)."""
    out = {k: v for k, v in ir.items() if k not in ("lock_hash", "registries")}
    out["resources"] = [{k: v for k, v in r.items() if k != "origin"} for r in ir["resources"]]
    return out


@pytest.fixture(scope="module")
def plain(fake_registry, tffake_bundle):
    return run_case("plain", fake_registry, tffake_bundle)


def test_plain_files(plain):
    check_files("plain", plain)


def test_plain_synthesizes(plain, tffake_bundle, tmp_path):
    from buldoz.testing import synth

    out = materialize(plain, tmp_path / "program", tffake_bundle)
    config = tomllib.loads(plain["buldoz.toml"])["config"]
    config.update({k: v for k, v in FILL.items() if config.get(k) == ""})
    ir = normalized_ir(synth(out / "main.py", config=config, registries={"tffake": tffake_bundle},
                             stack="plain", project="plain"))
    path = CASES / "plain" / "expected.ir.json"
    if UPDATE:
        path.write_text(json.dumps(ir, indent=2, sort_keys=True) + "\n")
    assert ir == json.loads(path.read_text())


def test_plain_ruff(plain, tffake_bundle, tmp_path):
    out = materialize(plain, tmp_path / "program", tffake_bundle)
    for args in (["check", "--isolated", "."], ["format", "--isolated", "--check", "."]):
        res = subprocess.run([sys.executable, "-m", "ruff", *args], cwd=out, capture_output=True, text=True)
        assert res.returncode == 0, res.stdout + res.stderr


def test_plain_address_map(plain):
    import jsonschema

    schema = json.loads((engine_repo() / "docs" / "specs" / "m0" / "tf-address-map.schema.json").read_text())
    doc = json.loads(plain["tf-address-map.json"])
    jsonschema.validate(doc, schema)
    tfs = [e["tf"] for e in doc["entries"]]
    assert tfs == sorted(tfs) and len(set(tfs)) == len(tfs)
    nodes = {e["tf"]: e["nodes"][0] for e in doc["entries"] if "nodes" in e}
    assert nodes['fake_named.policy["arn:aws:iam::aws:policy/ReadOnly"]']["address"] == \
        "policy:arn-aws-iam--aws-policy-ReadOnly"
    assert nodes["module.writers.fake_member.member[1]"] == {
        "address": "writers/member:1", "backend": "tffake.ops", "type": "tffake:fake_member"}
    assert nodes['module.labels["red"].fake_single.this']["address"] == "labels:red/this"


def test_blocks_files(fake_registry, tmp_path):
    """Nested blocks shaped by a recorded schema (no plain bundle: printed only)."""
    files = run_case("blocks", fake_registry, None)
    check_files("blocks", files)
    out = tmp_path / "program"
    for rel, text in files.items():
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_text(text)
    for args in (["check", "--isolated", "."], ["format", "--isolated", "--check", "."]):
        res = subprocess.run([sys.executable, "-m", "ruff", *args], cwd=out, capture_output=True, text=True)
        assert res.returncode == 0, res.stdout + res.stderr
    doc = json.loads(files["tf-address-map.json"])
    assert {"tf": "demo_thing.old", "moved_to": "demo_thing.web"} in doc["entries"]
    assert {"tf": "demo_thing.gone", "skip": "removed block"} in doc["entries"]


def test_deterministic(fake_registry, tffake_bundle, plain):
    assert run_case("plain", fake_registry, tffake_bundle) == plain
