"""Classification through a tfmap (tf-convert § The ladder): every target
form of tfmap.schema.json, on a hand-written map shaped like the plan's
example (the fake's own map, the identity on names, is the report
snapshot's: test_report.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from buldoz_convert.classify import Classifier, function_rung
from buldoz_convert.config import load
from buldoz_convert.registries import Registries
from buldoz_core.registry import TfMap

TYPES = {
    "aws_sqs_queue": {
        "target": {"type": "aws:AWS::SQS::Queue"}, "origin": "curated",
        "attrs": {"name": {"path": ["QueueName"]}, "name_prefix": {"autoname_prefix": True},
                  "visibility_timeout_seconds": {"path": ["VisibilityTimeout"]},
                  "redrive_policy": {"path": ["RedrivePolicy"], "codec": "json_string"},
                  "tags": {"tags": True},
                  "policy": {"split": {"tf": "aws_sqs_queue_policy", "args": {"policy": "$item"}}}},
        "ignore": ["id", "arn", "tags_all"],
        "drop": {"force_delete": "behaviour only"},
        "state_only": ["sqs_managed_sse_enabled"],
    },
    "aws_iam_role": {"target": {"type": "aws:AWS::IAM::Role"}, "origin": "curated",
                     "attrs": {"name": {"path": ["RoleName"]},
                               "assume_role_policy": {"path": ["AssumeRolePolicyDocument"], "codec": "json_string"}}},
    "aws_iam_role_policy_attachment": {
        "target": {"property": ["ManagedPolicyArns"], "parent": "aws_iam_role", "parent_by": {"role": "name"},
                   "item": "$policy_arn", "exclusive": True}, "origin": "curated"},
    "aws_instance": {"target": {"type": "aws:AWS::EC2::Instance"}, "origin": "generated",
                     "attrs": {"instance_type": {"path": ["InstanceType"]},
                               "tenancy": {"path": ["Tenancy"], "value": {"map": [["default", "default"],
                                                                                   ["dedicated", "dedicated"]]}},
                               "root_block_device.volume_size": {"path": ["BlockDeviceMappings", "*", "Ebs",
                                                                          "VolumeSize"]}},
                     "state_only": ["instance_market_options"]},
    "aws_internet_gateway": {"target": {"type": "aws:AWS::EC2::InternetGateway", "extra": [
        {"suffix": "attachment", "type": "aws:AWS::EC2::VPCGatewayAttachment", "when": "vpc_id",
         "props": {"VpcId": "$vpc_id"}}]}, "origin": "curated", "attrs": {"vpc_id": {"path": ["Tags"]}}},
    "aws_s3_object": {"target": {"mechanism": "asset"}, "origin": "curated"},
    "aws_default_vpc": {"target": {"mechanism": "adopt_default", "type": "aws:AWS::EC2::VPC"}, "origin": "curated"},
    "aws_ec2_tag": {"target": {"plain": "partial ownership (not designed)"}, "origin": "curated"},
}
DATA = {
    "aws_caller_identity": {"target": {"backend": {"account_id": "account"}}, "origin": "curated"},
    "aws_vpc": {"target": {"type": "aws:AWS::EC2::VPC", "by": {"VpcId": "$id"}}, "origin": "curated"},
    "aws_iam_policy_document": {"target": {"mechanism": "policy_document"}, "origin": "curated"},
    "aws_ami": {"target": {"plain": "a lookup"}, "origin": "generated"},
}

MAIN = """
resource "aws_iam_role" "worker" {
  name               = "worker"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}
resource "aws_iam_role_policy_attachment" "worker" {
  for_each   = toset(["arn:aws:iam::aws:policy/ReadOnlyAccess"])
  role       = aws_iam_role.worker.name
  policy_arn = each.key
}
resource "aws_iam_role_policy_attachment" "orphan" {
  role       = "made-elsewhere"
  policy_arn = "arn:aws:iam::aws:policy/ReadOnlyAccess"
}
resource "aws_sqs_queue" "jobs" {
  name                       = "jobs"
  visibility_timeout_seconds = 60
  tags                       = { a = "b" }
  force_delete               = true
  sqs_managed_sse_enabled    = true
  delay_seconds              = 5
  policy                     = "{}"
}
resource "aws_instance" "web" {
  instance_type = "t3.micro"
  tenancy       = "host"
  instance_market_options {
    market_type = "spot"
  }
  root_block_device {
    volume_size = 20
    iops        = 3000
  }
  dynamic "ebs_block_device" {
    for_each = [1]
    content {
      volume_size = ebs_block_device.value
    }
  }
  timeouts {
    create = "30m"
  }
}
resource "aws_internet_gateway" "gw" {
  vpc_id = "vpc-1"
}
resource "aws_s3_object" "file" {}
resource "aws_default_vpc" "default" {}
resource "aws_ec2_tag" "t" {}
resource "aws_lambda_function" "fn" {}
data "aws_caller_identity" "me" {}
data "aws_vpc" "main" {}
data "aws_iam_policy_document" "assume" {}
data "aws_ami" "ubuntu" {}
data "aws_region" "here" {}
output "acct" { value = data.aws_caller_identity.me.account_id }
output "arn" { value = data.aws_caller_identity.me.arn }
"""


@pytest.fixture
def classified(tmp_path: Path) -> Classifier:
    (tmp_path / "main.tf").write_text(MAIN)
    tfmap = TfMap("hashicorp/aws", 1, TYPES, DATA, {"types.aws_newer": "unknown transform"})
    c = Classifier(load(tmp_path), Registries(tfmaps={"hashicorp/aws": ("aws", tfmap)}))
    c.run()
    return c


def by_address(rows):
    return {r["address"]: r for r in rows}


def test_resource_rungs(classified):
    r = by_address(classified.resources)
    assert r["aws_iam_role.worker"]["rung"] == "native"
    assert r["aws_iam_role_policy_attachment.worker"]["rung"] == "folded"
    assert r["aws_iam_role_policy_attachment.worker"]["target"] == {
        "parent": "aws_iam_role.worker", "property": ["ManagedPolicyArns"], "item": "$policy_arn", "exclusive": True}
    assert r["aws_iam_role_policy_attachment.orphan"]["rung"] == "fallback"
    assert r["aws_iam_role_policy_attachment.orphan"]["reason"] == "parent not in the program"
    assert r["aws_s3_object.file"]["reason"] == "mechanism 'asset' not built yet"
    assert r["aws_s3_object.file"]["target"] == {"type": "tfaws:aws_s3_object"}
    assert r["aws_default_vpc.default"]["rung"] == "mechanism"
    assert r["aws_ec2_tag.t"]["reason"] == "partial ownership (not designed)"
    assert r["aws_lambda_function.fn"]["reason"].startswith("no tfmap entry")
    assert r["aws_internet_gateway.gw"]["target"]["extra"] == [
        {"suffix": "attachment", "type": "aws:AWS::EC2::VPCGatewayAttachment"}]
    assert r["aws_instance.web"]["tfmap"] == "generated"


def test_attributes(classified):
    q = by_address(classified.resources)["aws_sqs_queue.jobs"]["attributes"]
    mapped = {m["attr"]: m for m in q["mapped"]}
    assert mapped["visibility_timeout_seconds"]["path"] == ["VisibilityTimeout"]
    assert mapped["tags"]["tags"] is True
    assert mapped["policy"]["split"] == "aws_sqs_queue_policy"
    assert q["dropped"] == [{"attr": "force_delete", "reason": "behaviour only"}]
    todo = {t["attr"]: t["why"] for t in q["todo"]}
    assert todo == {"delay_seconds": "no native target property yet",
                    "sqs_managed_sse_enabled": "state_only: the native type does not serve it yet"}
    i = by_address(classified.resources)["aws_instance.web"]["attributes"]
    assert {m["attr"] for m in i["mapped"]} == {"instance_type", "root_block_device.volume_size"}
    todo = {t["attr"]: t["why"] for t in i["todo"]}
    assert todo["tenancy"] == 'value "host" has no native spelling'
    assert todo["instance_market_options"].startswith("state_only")
    assert todo["root_block_device.iops"] == "no native target property yet"
    assert "ebs_block_device" in todo  # a dynamic block is its label's path
    assert "timeouts" not in todo  # custom_timeouts, a meta-argument for the converter


def test_folded_attachment_skips_its_parent_reference(classified):
    a = by_address(classified.resources)["aws_iam_role_policy_attachment.worker"]
    assert "todo" not in a.get("attributes", {})


def test_data_sources(classified):
    d = by_address(classified.data_sources)
    assert d["data.aws_caller_identity.me"]["rung"] == "backend"
    assert d["data.aws_caller_identity.me"]["unmapped_refs"] == ["arn"]
    assert d["data.aws_vpc.main"]["rung"] == "get"
    assert d["data.aws_iam_policy_document.assume"]["rung"] == "mechanism"
    assert d["data.aws_ami.ubuntu"]["rung"] == "lookup"
    assert d["data.aws_region.here"]["reason"] == "no tfmap entry"


def test_needs_a_human_and_differences(classified):
    kinds = [h.kind for h in classified.human]
    assert kinds.count("todo_attribute") == 6
    assert "lookup" in kinds and "todo_reference" in kinds
    diffs = {k for k, _ in classified.differences}
    assert diffs == {"exclusive_list", "dropped"}


def test_provider_without_a_map_is_plain(tmp_path):
    (tmp_path / "main.tf").write_text('resource "google_compute_network" "n" {}\n'
                                      'resource "random_id" "r" {}\n')
    c = Classifier(load(tmp_path), Registries(), kinds={"google": "gcp"})
    c.run()
    r = by_address(c.resources)
    assert r["google_compute_network.n"] == {
        "address": "google_compute_network.n", "origin": "main.tf:1", "provider": "hashicorp/google",
        "instances": {"kind": "single"}, "rung": "plain", "target": {"type": "gcp:google_compute_network"},
        "reason": "no registry bundle maps hashicorp/google"}
    assert r["random_id.r"]["target"] == {"type": "tfrandom:random_id"}


@pytest.mark.parametrize(("name", "statuses", "rung"), [
    ("upper", {"known"}, "language"),
    ("upper", {"config"}, "language"),
    ("upper", {"unknown"}, "cel"),
    ("format", {"unknown", "known"}, "interp"),
    ("join", {"unknown"}, "interp"),
    ("jsonencode", {"known"}, "catalog"),
    ("cidrsubnet", {"unknown"}, "catalog"),
    ("sha512", {"known"}, "language"),
    ("sha512", {"unknown"}, "todo"),
    ("timestamp", set(), "by_design"),
    ("file", {"known"}, "by_design"),
    ("provider::aws::arn_parse", {"unknown"}, "provider"),
    ("no_such_function", {"known"}, "todo"),
])
def test_function_ladder(name, statuses, rung):
    assert function_rung(name, statuses) == rung
