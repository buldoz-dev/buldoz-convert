"""Partial evaluation over a configuration: statuses (known, config,
unknown), variables, locals, module outputs, instances, type constraints."""

from __future__ import annotations

from pathlib import Path

import pytest

from buldoz_convert.config import ConfigError, load
from buldoz_convert.evaluate import CONFIG, ERROR, KNOWN, UNKNOWN, Evaluator
from buldoz_convert.hcl import parse
from buldoz_convert.values import TfSet, Unknown


def write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root


MAIN = """
variable "stage" { type = string }
variable "n" {
  type    = number
  default = "2"
}
variable "zones" {
  type    = set(string)
  default = ["b", "a", "b"]
}
variable "settings" {
  type = object({
    size = number
    tags = optional(map(string), { team = "core" })
  })
  default = { size = 3 }
}
variable "unset" { type = string }

locals {
  name   = "app-${var.stage}"
  upper  = upper(local.name)
  pure   = join("-", ["a", "b"])
  ref    = aws_s3_bucket.logs[0].arn
  attr   = aws_s3_bucket.logs.arn
  all    = aws_s3_bucket.logs[*].arn
  mixed  = "${local.name}:${aws_s3_bucket.logs[1].id}"
  ws     = terraform.workspace
  zones  = [for z in var.zones : "zone-${z}"]
  cond   = aws_s3_bucket.logs[0].id == "" ? "a" : "b"
  count0 = length(module.child.ids)
  sz     = var.settings.size + 1
  tags   = var.settings.tags
  noval  = var.unset
  tpl    = templatefile("${path.module}/t.tpl", { who = local.name })
  bad    = tonumber("x")
}

resource "aws_s3_bucket" "logs" {
  count  = var.n
  bucket = "${local.name}-${count.index}"
}

module "child" {
  source = "./child"
  names  = ["x", "y", "z"]
}
"""

CHILD = """
variable "names" { type = list(string) }
resource "aws_sqs_queue" "q" {
  for_each = toset(var.names)
  name     = each.key
}
output "ids" { value = [for k, q in aws_sqs_queue.q : q.id] }
output "count" { value = length(var.names) }
"""


@pytest.fixture
def ev(tmp_path):
    write(tmp_path, {"main.tf": MAIN, "child/main.tf": CHILD, "terraform.tfvars": 'stage = "prod"\n',
                     "t.tpl": "hello ${who}"})
    config = load(tmp_path)
    return Evaluator(config), config


def local(ev_cfg, name):
    ev, config = ev_cfg
    scope = ev.root_scope()
    return ev.evaluate(config.root.locals[name].expr, scope)


def test_statuses(ev):
    assert local(ev, "pure").status == KNOWN and local(ev, "pure").value == "a-b"
    r = local(ev, "upper")
    assert (r.status, r.value, r.reads) == (CONFIG, "APP-PROD", frozenset({"var.stage"}))
    r = local(ev, "ref")
    assert r.status == UNKNOWN and r.refs == {"aws_s3_bucket.logs[0].arn"}
    assert local(ev, "attr").status == ERROR  # count = 2: a list has no attribute, as in Terraform
    r = local(ev, "all")  # a list of known length, its elements unknown
    assert r.status == UNKNOWN and len(r.value) == 2
    assert local(ev, "mixed").status == UNKNOWN
    assert local(ev, "ws").status == CONFIG and local(ev, "ws").value == "default"
    assert local(ev, "cond").status == UNKNOWN


def test_variable_without_value_is_config_unknown(ev):
    r = local(ev, "noval")
    assert r.status == CONFIG and isinstance(r.value, Unknown) and r.value.config
    assert not r.known_value


def test_type_constraints(ev):
    assert local(ev, "zones").value == ["zone-a", "zone-b"]  # set(string): deduplicated, sorted
    assert local(ev, "sz").value == 4  # number from the string default "2" is n; size 3 + 1
    assert local(ev, "tags").value == {"team": "core"}  # optional() default


def test_module_outputs(ev):
    r = local(ev, "count0")
    assert (r.status, r.value) == (KNOWN, 3)


def test_templatefile_reads_from_the_module(ev):
    assert local(ev, "tpl").value == "hello app-prod"


def test_errors_are_results(ev):
    r = local(ev, "bad")
    assert r.status == ERROR and "number" in r.error


def test_instances(ev):
    evaluator, config = ev
    scope = evaluator.root_scope()
    r = config.root.resources["aws_s3_bucket.logs"]
    from buldoz_convert.evaluate import _Trace

    trace = _Trace()
    assert evaluator.instances(r.count, r.for_each, scope.with_instance(), trace) == [0, 1]
    assert trace.reads == {"var.n"}


def test_local_cycle(tmp_path):
    write(tmp_path, {"main.tf": 'locals {\n  a = local.b\n  b = local.a\n}\n'})
    config = load(tmp_path)
    ev = Evaluator(config)
    r = ev.evaluate(config.root.locals["a"].expr, ev.root_scope())
    assert r.status == ERROR and "Cycle" in r.error


def test_for_each_set_of_strings(tmp_path):
    write(tmp_path, {"main.tf": 'resource "x_y" "z" {\n  for_each = toset(["b", "a"])\n}\n'})
    config = load(tmp_path)
    ev = Evaluator(config)
    from buldoz_convert.evaluate import _Trace

    r = config.root.resources["x_y.z"]
    assert ev.instances(None, r.for_each, ev.root_scope(), _Trace()) == {"a": "a", "b": "b"}


def test_unknown_propagation_keeps_shape(tmp_path):
    write(tmp_path, {"main.tf": 'resource "x_y" "z" {}\nlocals {\n  l = length([x_y.z.id, "a"])\n'
                     '  c = concat([x_y.z.id], ["a"])\n  s = toset([x_y.z.id])\n}\n'})
    config = load(tmp_path)
    ev = Evaluator(config)
    scope = ev.root_scope()
    assert ev.evaluate(config.root.locals["l"].expr, scope).value == 2
    c = ev.evaluate(config.root.locals["c"].expr, scope).value
    assert isinstance(c[0], Unknown) and c[1] == "a"
    assert isinstance(ev.evaluate(config.root.locals["s"].expr, scope).value, Unknown)


def test_load_errors(tmp_path):
    write(tmp_path, {"main.tf": 'module "m" {\n  source = "./missing"\n}\n'})
    with pytest.raises(ConfigError, match="does not exist"):
        load(tmp_path)
    write(tmp_path, {"main.tf": 'resource "a" "b" {\n x = \n}\n'})
    with pytest.raises(ConfigError):
        load(tmp_path)


def test_override_files(tmp_path):
    write(tmp_path, {"main.tf": 'resource "x_y" "z" {\n  a = 1\n  b = 2\n}\nlocals {\n  l = 1\n}\n',
                     "main_override.tf": 'resource "x_y" "z" {\n  b = 3\n}\nlocals {\n  l = 2\n}\n'})
    config = load(tmp_path)
    attrs = config.root.resources["x_y.z"].config.attributes
    assert attrs["a"].expr.value == 1 and attrs["b"].expr.value == 3
    assert config.root.locals["l"].expr.value == 2


def test_set_ordering():
    assert TfSet.of(["b", "a", "b"]) == ["a", "b"]
    assert TfSet.of([3, 1, 2]) == [1, 2, 3]


def test_parse_then_evaluate_literal_number_format():
    from buldoz_convert.values import json_encode

    f = parse(b"v = 1 / 3\n", "n.tf")
    from buldoz_convert.config import Module
    from buldoz_convert.evaluate import Scope, _Trace

    ev = Evaluator.__new__(Evaluator)
    ev.fn_ctx = None
    ev.workspace = "default"
    v = ev.eval(f.body.attributes["v"].expr, Scope(Module(Path("."), "."), {}), {}, _Trace())
    assert json_encode(v).startswith("0.3333333333")
