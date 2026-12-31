"""The address map's ``state`` (where bdz import terraform reads the
Terraform state), from the configuration's backend block."""

from __future__ import annotations

import pytest

from buldoz_convert.hcl import parse
from buldoz_convert.lower import _state_location


def _backend(body: str):
    block = parse(f"terraform {{\n{body}\n}}\n".encode(), "main.tf").body.blocks[0]
    found = block.body.blocks_of("backend") + block.body.blocks_of("cloud")
    return found[0] if found else None


@pytest.mark.parametrize(("body", "expected"), [
    ("", {"backend": "local"}),
    ('backend "local" {\n}', {"backend": "local"}),
    ('backend "local" {\n path = "state/app.tfstate"\n workspace_dir = "ws"\n}',
     {"backend": "local", "path": "state/app.tfstate", "workspace_dir": "ws"}),
    ('backend "s3" {\n bucket = "b"\n key = "k/app"\n region = "eu-west-3"\n workspace_key_prefix = "envs"\n}',
     {"backend": "s3", "bucket": "b", "key": "k/app", "region": "eu-west-3", "workspace_key_prefix": "envs"}),
    ('backend "s3" {\n bucket = "b"\n key = "k"\n endpoints = { s3 = "http://127.0.0.1:9000" }\n}',
     {"backend": "s3", "bucket": "b", "key": "k", "endpoint": "http://127.0.0.1:9000"}),
    ('backend "s3" {\n bucket = "b"\n key = "k"\n endpoint = "http://127.0.0.1:9000"\n}',
     {"backend": "s3", "bucket": "b", "key": "k", "endpoint": "http://127.0.0.1:9000"}),
    # a partial configuration (given at terraform init) or a value that is not a literal
    ('backend "s3" {\n key = "k"\n}', None),
    ('backend "s3" {\n bucket = "b"\n key = "k"\n region = "${local.r}"\n}', None),
    ('backend "local" {\n path = "${path.root}/x"\n}', None),
    # read through terraform state pull and --state
    ('backend "gcs" {\n bucket = "b"\n}', None),
    ('cloud {\n organization = "o"\n}', None),
])
def test_state_location(body, expected):
    if body:
        assert _backend(body) is not None
    assert _state_location(_backend(body) if body else None) == expected
