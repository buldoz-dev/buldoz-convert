"""The policy document rules (``templates/_tf.py``'s ``policy_*`` helpers,
which the converter also runs at convert time): hashicorp/aws's
aws_iam_policy_document (policy_document_data_source.go, policy_model.go)."""

from __future__ import annotations

import json

import pytest

from buldoz_convert.policy import helpers, legacy_sid
from buldoz_convert.registries import Registries

tf = helpers()


def test_values():
    assert tf.policy_values(["s3:GetObject", "s3:ListBucket", "s3:GetObject"]) == ["s3:ListBucket", "s3:GetObject"]
    assert tf.policy_values(["one"]) == "one"
    assert tf.policy_values([]) is None and tf.policy_values(None) is None
    assert tf.policy_values(["arn:aws:s3:::b/&{aws:username}"], variables=True) == "arn:aws:s3:::b/${aws:username}"
    assert tf.policy_values(["a/&{x}"]) == "a/&{x}"  # actions: no policy variables
    assert tf.policy_values([10, True]) == ["true", "10"]
    assert tf.policy_values(["B", "a", "_"]) == ["a", "_", "B"]  # byte order, reversed


class _Later:
    """A value known only at apply: never compared, never sorted."""

    def __eq__(self, other):  # pragma: no cover - would fail the test
        raise AssertionError("compared")

    __hash__ = object.__hash__


def test_values_known_only_at_apply():
    later = _Later()
    assert tf.policy_values(later) is later
    assert tf.policy_values(["b", later, "a"]) == ["b", later, "a"]


def test_principals():
    blocks = [{"type": "Service", "identifiers": ["lambda.amazonaws.com", "ec2.amazonaws.com"]},
              {"type": "AWS", "identifiers": ["arn:aws:iam::000000000001:root"]},
              {"type": "AWS", "identifiers": ["arn:aws:iam::000000000002:root"]}]
    assert tf.policy_principals(blocks) == {
        "AWS": ["arn:aws:iam::000000000001:root", "arn:aws:iam::000000000002:root"],
        "Service": ["lambda.amazonaws.com", "ec2.amazonaws.com"]}
    assert tf.policy_principals([{"type": "*", "identifiers": ["*"]}]) == "*"
    assert tf.policy_principals([{"type": "AWS", "identifiers": ["*"]}]) == {"AWS": "*"}
    assert tf.policy_principals([]) is None


def test_conditions():
    blocks = [{"test": "StringLike", "variable": "aws:PrincipalTag/team", "values": ["b*", "a*"]},
              {"test": "StringLike", "variable": "aws:PrincipalTag/team", "values": ["c*"]},
              {"test": "Bool", "variable": "aws:SecureTransport", "values": [False]},
              {"test": "StringEquals", "variable": "s3:prefix", "values": ["home/&{aws:username}"]}]
    assert tf.policy_conditions(blocks) == {
        "Bool": {"aws:SecureTransport": "false"},
        "StringEquals": {"s3:prefix": "home/${aws:username}"},
        "StringLike": {"aws:PrincipalTag/team": ["b*", "a*", "c*"]}}
    assert list(tf.policy_conditions(blocks)) == ["Bool", "StringEquals", "StringLike"]


def test_merge():
    source = json.dumps({"Version": "2008-10-17", "Statement": [
        {"Sid": "A", "Effect": "Allow", "Action": "s3:GetObject", "Resource": "*",
         "Principal": {"AWS": ["arn:b", "arn:a", "arn:c"]}, "Extra": 1},
        {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": "*",
         "Condition": {"Bool": {"aws:SecureTransport": True}, "StringEquals": {"k": ["v"]}}}]})
    own = {"Version": "2012-10-17", "Statement": [{"Sid": "A", "Effect": "Deny", "Action": "s3:*"}]}
    override = {"Id": "doc", "Statement": [{"Sid": "B", "Effect": "Allow", "Action": "sqs:*", "Principal": "anyone"}]}
    assert tf.policy_merge([source], own, [override]) == {
        "Version": "2012-10-17", "Id": "doc",
        "Statement": [
            {"Sid": "A", "Effect": "Deny", "Action": "s3:*"},
            {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": "*",
             "Condition": {"Bool": {"aws:SecureTransport": "true"}, "StringEquals": {"k": "v"}}},
            {"Sid": "B", "Effect": "Allow", "Action": "sqs:*", "Principal": "*"}]}
    reparsed = tf.policy_merge([source], {"Version": "2012-10-17"}, [])
    assert reparsed["Statement"][0]["Principal"] == {"AWS": ["arn:c", "arn:b", "arn:a"]}  # a list stays a list
    assert "Extra" not in reparsed["Statement"][0]


def test_json_spelling():
    doc = {"Statement": [{"Condition": {"StringLike": {"b": "x", "a": "<&>"}}, "Action": "s3:*",
                          "Effect": "Allow", "Principal": None, "Resource": []}],
           "Version": "2012-10-17"}
    assert tf.policy_json(doc) == (
        '{\n  "Version": "2012-10-17",\n  "Statement": [\n    {\n      "Effect": "Allow",\n'
        '      "Action": "s3:*",\n      "Condition": {\n        "StringLike": {\n'
        '          "a": "\\u003c\\u0026\\u003e",\n          "b": "x"\n        }\n      }\n    }\n  ]\n}')
    assert tf.policy_json(doc, minified=True) == (
        '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":"s3:*",'
        '"Condition":{"StringLike":{"a":"\\u003c\\u0026\\u003e","b":"x"}}}]}')
    assert json.loads(tf.policy_json(doc, empty_sid=True))["Statement"][0]["Sid"] == ""
    assert list(json.loads(tf.policy_json(doc, empty_sid=True))["Statement"][0])[0] == "Sid"


@pytest.mark.parametrize(("version", "legacy"), [("4.67.0", True), ("5.0.0", False), ("6.72.0", False),
                                                 (None, False), ("dev", False)])
def test_legacy_sid(version, legacy):
    assert legacy_sid(version) is legacy


def test_default_data_sources():
    """The converter's entries for hashicorp/aws until its tfmap has them."""
    reg = Registries()
    assert reg.data_source("hashicorp/aws", "aws_iam_policy_document") == {
        "target": {"mechanism": "policy_document"}, "origin": "converter"}
    assert reg.data_source("hashicorp/aws", "aws_caller_identity")["target"] == {"backend": {"account_id": "account"}}
    assert reg.data_source("hashicorp/aws", "aws_ami") is None
    assert reg.data_source("example/other", "aws_caller_identity") is None
