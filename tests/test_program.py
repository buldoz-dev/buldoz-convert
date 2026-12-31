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


def run_case(name: str, fake_registry: Path, tffake: Path | None,
             plain: frozenset[str] = frozenset({"buldoz/fake"})) -> dict[str, str]:
    """Convert a case; ``plain``: providers kept on the plain path (the C3
    cases: the fake's own tfmap would target the native fake types)."""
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
                         stack=name, project=name, plain_paths={"tffake": tffake} if tffake else {},
                         plain_sources=set(plain))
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
    """The IR without what depends on the run (origins, lock and bundle hashes,
    the program's sources hash: it covers the modules already imported, which
    depends on the order the tests synthesize in)."""
    out = {k: v for k, v in ir.items() if k not in ("lock_hash", "registries")}
    if "program" in out:
        out["program"] = {k: v for k, v in out["program"].items() if k != "sources_hash"}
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


# ---------------------------------------------------------------- policy documents (C9, ahead of the rest)


@pytest.fixture(scope="module")
def policy(fake_registry, tffake_bundle):
    return run_case("policy", fake_registry, tffake_bundle)


@pytest.fixture(scope="module")
def policy_ir(policy, tffake_bundle, tmp_path_factory):
    from buldoz.testing import synth

    out = materialize(policy, tmp_path_factory.mktemp("policy") / "program", tffake_bundle)
    config = tomllib.loads(policy["buldoz.toml"]).get("config", {})
    return normalized_ir(synth(out / "main.py", config=config, registries={"tffake": tffake_bundle},
                               stack="policy", project="policy"))


def test_policy_files(policy):
    check_files("policy", policy)


def test_policy_synthesizes(policy_ir):
    path = CASES / "policy" / "expected.ir.json"
    if UPDATE:
        path.write_text(json.dumps(policy_ir, indent=2, sort_keys=True) + "\n")
    assert policy_ir == json.loads(path.read_text())


def test_policy_ruff(policy, tffake_bundle, tmp_path):
    out = materialize(policy, tmp_path / "program", tffake_bundle)
    for args in (["check", "--isolated", "."], ["format", "--isolated", "--check", "."]):
        res = subprocess.run([sys.executable, "-m", "ruff", *args], cwd=out, capture_output=True, text=True)
        assert res.returncode == 0, res.stdout + res.stderr


def _property(ir: dict, address: str, name: str):
    return next(r for r in ir["resources"] if r["address"] == address)["properties"][name]


def test_policy_json_spelling(policy_ir):
    """The text Terraform's data source writes (json: two-space indent; sets
    reverse-sorted; a source document merged, a statement of the same Sid
    replaced by the override)."""
    assert _property(policy_ir, "readers", "Policy") == json.dumps({
        "Version": "2012-10-17",
        "Statement": [
            {"Effect": "Allow", "Action": "sqs:SendMessage",
             "Resource": ["arn:aws:iam::000000000003:role/b", "arn:aws:iam::000000000003:role/a"],
             # one principals block per element: their identifiers in for_each order (Terraform: its set's)
             "Principal": {"AWS": ["arn:aws:iam::000000000003:role/a", "arn:aws:iam::000000000003:role/b"]}},
            {"Sid": "BucketAssets", "Effect": "Allow", "Action": ["s3:PutObject", "s3:GetObject"],
             "Resource": "arn:aws:s3:::assets/*"},
            {"Sid": "BucketLogs", "Effect": "Allow", "Action": ["s3:PutObject", "s3:GetObject"],
             "Resource": "arn:aws:s3:::logs/*"},
        ],
    }, indent=2)
    assert _property(policy_ir, "bucket:logs", "Policy") == json.dumps({
        "Version": "2012-10-17",
        "Statement": [{"Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::logs/*"}]}, indent=2)


def test_policy_merge_and_values_at_apply(policy_ir):
    """minified_json of a merged document holding a resource attribute: an
    interpolation whose text parts are Terraform's spelling."""
    value = _property(policy_ir, "merged", "Policy")
    assert value["$t"] == "interp"
    text = "".join(p if isinstance(p, str) else '"<id>"' for p in value["parts"])
    assert json.loads(text) == {
        "Version": "2012-10-17", "Id": "merged",
        "Statement": [
            {"Sid": "Read", "Effect": "Allow", "Action": ["s3:ListBucket", "s3:GetObject"],
             "Resource": ["arn:aws:s3:::example/${aws:username}/*", "arn:aws:s3:::example"]},
            {"Sid": "Replaced", "Effect": "Allow", "Action": "s3:PutObject", "Resource": "*"},
            {"Effect": "Allow", "NotAction": "iam:*", "NotResource": "<id>", "NotPrincipal": "*"},
        ],
    }
    assert "\n" not in text and ", " not in text


def test_policy_module_toggle(policy_ir):
    """A dynamic condition under a variable: present for one call, absent for the other."""
    admin = json.loads(_property(policy_ir, "admin/role", "Policy"))
    reader = json.loads(_property(policy_ir, "reader/role", "Policy"))
    assert admin["Statement"][0]["Condition"] == {
        "Bool": {"aws:MultiFactorAuthPresent": "true"},
        "StringEquals": {"sts:ExternalId": "admin"},
        "StringLike": {"aws:PrincipalTag/team": ["b*", "a*"]},
    }
    assert "Bool" not in reader["Statement"][0]["Condition"]
    assert admin["Statement"][0]["Principal"] == {
        "AWS": "arn:aws:iam::000000000002:root", "Service": ["lambda.amazonaws.com", "ec2.amazonaws.com"]}
    assert admin["Statement"][0]["Action"] == ["sts:TagSession", "sts:AssumeRole"]


def test_policy_not_converted(policy):
    """A document known only at apply stays a TODO, listed for a human."""
    assert "TODO(bdz convert): data.aws_iam_policy_document.later: source_policy_documents" in policy["main.py"]
    assert "data.aws_iam_policy_document.later: policy document not converted" in policy["CONVERSION.md"]


def test_aws_facts_files(fake_registry, tmp_path):
    """hashicorp/aws's caller identity and policy document on the converter's
    defaults (no aws tfmap), a lock before 5.0 (``"Sid": ""``): printed only."""
    files = run_case("aws_facts", fake_registry, None)
    check_files("aws_facts", files)
    out = tmp_path / "program"
    for rel, text in files.items():
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_text(text)
    for args in (["check", "--isolated", "."], ["format", "--isolated", "--check", "."]):
        res = subprocess.run([sys.executable, "-m", "ruff", *args], cwd=out, capture_output=True, text=True)
        assert res.returncode == 0, res.stdout + res.stderr
    main = files["main.py"]
    assert '"AWS": f"arn:aws:iam::{audit_account}:root"' in main
    assert "_tf.policy_json(trust, empty_sid=True)" in main
    assert "data.aws_caller_identity.current.arn: no backend fact" in files["CONVERSION.md"]


# ---------------------------------------------------------------- native targets (C4)

SHAPED_MARK, TFSHAPED_MARK = "<shaped bundle>", "<tfshaped bundle>"


@pytest.fixture(scope="module")
def native(shaped_bundle, tfshaped_bundle):
    """The Terraform-shaped twin (example/shaped) on the fake's native types,
    by the test's own tfmap (tests/cases/native/tfmap)."""
    registries = Registries.open([RegistryInput("fake", shaped_bundle), RegistryInput("tfshaped", tfshaped_bundle)])
    assert registries.errors == []
    conversion = convert(load(CASES / "native"), registries, {}, {}, root_label="tests/cases/native", stack="native",
                         project="native", plain_paths={"tfshaped": tfshaped_bundle})
    files = dict(conversion.files)
    files["buldoz.toml"] = files["buldoz.toml"].replace(str(shaped_bundle), SHAPED_MARK) \
        .replace(str(tfshaped_bundle), TFSHAPED_MARK)
    return files


@pytest.fixture(scope="module")
def native_dir(native, shaped_bundle, tfshaped_bundle, tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("native") / "program"
    for rel, text in native.items():
        path = out / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text.replace(SHAPED_MARK, str(shaped_bundle)).replace(TFSHAPED_MARK, str(tfshaped_bundle)))
    return out


@pytest.fixture(scope="module")
def native_ir(native, native_dir, shaped_bundle, tfshaped_bundle):
    from buldoz.testing import synth

    config = tomllib.loads(native["buldoz.toml"])["config"]
    return normalized_ir(synth(native_dir / "main.py", config=config,
                               registries={"fake": shaped_bundle, "tfshaped": tfshaped_bundle},
                               stack="native", project="native"))


def test_native_files(native):
    check_files("native", native)


def test_native_synthesizes(native_ir):
    path = CASES / "native" / "expected.ir.json"
    if UPDATE:
        path.write_text(json.dumps(native_ir, indent=2, sort_keys=True) + "\n")
    assert native_ir == json.loads(path.read_text())


def test_native_ruff(native_dir):
    for args in (["check", "--isolated", "."], ["format", "--isolated", "--check", "."]):
        res = subprocess.run([sys.executable, "-m", "ruff", *args], cwd=native_dir, capture_output=True, text=True)
        assert res.returncode == 0, res.stdout + res.stderr


def _resource(ir: dict, address: str) -> dict:
    return next(r for r in ir["resources"] if r["address"] == address)


def test_native_transforms(native_ir):
    """Renames, a json_string, a unit, a value map, map-form tags, name_prefix → autoname."""
    main = _resource(native_ir, "main")
    assert main["type"] == "fake:Tagged"
    assert main["properties"]["Size"] == 48 and main["properties"]["Mode"] == "fast"
    assert main["properties"]["Tags"] == [{"Key": "Stage", "Value": "dev"}]
    doc = _resource(native_ir, "doc")
    assert doc["properties"]["Policy"] == {"Version": "2012-10-17", "Statement": []}
    assert doc["backend"] == "fake.ops"
    generated = _resource(native_ir, "generated")["properties"]
    assert generated["Name"]["$t"] == "autoname"
    assert _resource(native_ir, "http")["properties"]["Port"] == 8080  # number_string


def test_native_folds(native_ir):
    """Folded attachments: constructor arguments, add_label through a for_each
    instance, a module output and a module variable; a parent outside the
    program keeps the plain type."""
    assert _resource(native_ir, "main")["properties"]["Labels"] == ["blue", "green", "red", "amber"]
    assert _resource(native_ir, "sized:large")["properties"]["Labels"] == ["size-large"]
    assert _resource(native_ir, "box/this")["properties"]["Labels"] == ["own", "boxed"]
    assert _resource(native_ir, "orphan")["type"] == "tfshaped:shaped_label"
    assert _resource(native_ir, "readme")["backend"] == "tfshaped.ops"
    labels = [r for r in native_ir["resources"] if "label" in r["type"].lower() and r["type"].startswith("fake:")]
    assert labels == []


def test_native_address_map(native):
    import jsonschema

    schema = json.loads((engine_repo() / "docs" / "specs" / "m0" / "tf-address-map.schema.json").read_text())
    doc = json.loads(native["tf-address-map.json"])
    jsonschema.validate(doc, schema)
    entries = {e["tf"]: e for e in doc["entries"]}
    assert entries["shaped_tagged.main"]["nodes"] == [
        {"address": "main", "backend": "fake.default", "type": "fake:Tagged"}]
    assert entries["shaped_named.doc"]["nodes"][0]["backend"] == "fake.ops"
    folded = {"path": ["Labels"], "item": "$label"}
    assert entries['shaped_label.main["blue"]']["property_of"] == {"address": "main", **folded}
    assert entries['shaped_label.sized["large"]']["property_of"] == {"address": "sized:large", **folded}
    assert entries["shaped_label.box"]["property_of"] == {"address": "box/this", **folded}
    assert entries["module.box.shaped_label.own"]["property_of"] == {"address": "box/this", **folded}
    assert entries["module.labels.shaped_label.these[1]"]["property_of"] == {"address": "main", **folded}
    assert entries["shaped_label.orphan"]["nodes"][0]["type"] == "tfshaped:shaped_label"
    assert set(doc["tfmaps"]) == {"fake"}


def test_native_report(native):
    text = native["CONVERSION.md"]
    assert "legacy_mode: state_only: the native type does not serve it yet" in text
    assert "name_prefix: the name is generated from the logical name" in text
    assert "shaped_tagged.main: Labels becomes an exclusive list" in text
    assert "force_destroy: Terraform behaviour only" in text
    toml = tomllib.loads(native["buldoz.toml"])
    assert toml["providers"]["fake"] == {"source": "buldoz/fake"}
    assert toml["config"]["fake:account"] == toml["config"]["tfshaped:account"] == "000000000007"
