"""Expressions and the Python printer (tf-convert § Expressions, the function
ladder; § Output layout and code style): one HCL expression at a time, as
the local of a tiny root module, with variables known at synth and the
attributes of a resource known only at apply."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from buldoz_convert import model as M
from buldoz_convert.config import load
from buldoz_convert.naming import slug_keys
from buldoz_convert.pipeline import convert
from buldoz_convert.pyprint import WIDTH, print_file, py_string
from buldoz_convert.registries import Registries

HEADER = """
variable "name" {
  type = string
}
variable "on" {
  type = bool
}
variable "n" {
  type = number
}
variable "list" {
  type = list(string)
}
variable "tags" {
  type = map(string)
}
variable "x" {
  type    = string
  default = null
}
resource "demo_thing" "a" {
  name = "a"
}
resource "demo_thing" "counted" {
  count = 2
  name  = "c"
}
"""


def local(tmp_path: Path, expr: str) -> str:
    """The Python right-hand side the local ``v = <expr>`` becomes."""
    (tmp_path / "main.tf").write_text(HEADER + f"locals {{\n  v = {expr}\n}}\n")
    conversion = convert(load(tmp_path), Registries(), {}, {}, root_label=".", stack="t", project="t")
    text = conversion.files["main.py"]
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("v = "))
    out = [lines[start][len("v = "):]]
    for line in lines[start + 1:]:
        if not line or line.startswith("#"):
            break
        out.append(line)
    return "\n".join(out)


KNOWN_AT_SYNTH = [
    ('"${var.name}-x"', 'f"{name}-x"'),
    ('"${var.name}"', "name"),
    ('"n=${var.n} on=${var.on}"', 'f"n={_tf.tostring(n)} on={_tf.tostring(on)}"'),
    ("upper(var.name)", "name.upper()"),
    ("lower(trimspace(var.name))", "name.strip().lower()"),
    ('merge(var.tags, { a = "1" })', '{**tags, "a": "1"}'),
    ('merge({ a = "1" }, { b = var.name })', '{"a": "1", "b": name}'),
    ('concat(var.list, ["x"])', '[*list_, "x"]'),
    ("length(var.list)", "len(list_)"),
    ('var.on ? "a" : "b"', '"a" if on else "b"'),
    ('[for s in var.list : upper(s) if s != ""]', '[s.upper() for s in list_ if s != ""]'),
    ("{ for k, v in var.tags : k => upper(v) }", "{k: v.upper() for k, v in _tf.items(tags)}"),
    ('format("%s-%d", var.name, 3)', 'f"{name}-3"'),
    ('join("-", var.list)', '"-".join(list_)'),
    ('split(",", var.name)', 'name.split(",")'),
    ('toset(["b", "a", "b"])', '["a", "b"]'),
    ('jsonencode({ b = 1, a = var.name })', '_tf.jsonencode({"b": 1, "a": name})'),
    ('cidrsubnet("10.0.0.0/16", 8, var.n)', 'buldoz.fn.cidrsubnet("10.0.0.0/16", 8, n)'),
    ("var.x == null", "x is None"),
    ('lookup(var.tags, "a", "d")', 'tags.get("a", "d")'),
    ('replace(var.name, "-", "_")', 'name.replace("-", "_")'),
    ('replace(var.name, "/[0-9]+/", "")', '_tf.replace(name, "/[0-9]+/", "")'),
    ("var.list[0]", "list_[0]"),
    ('var.tags["k"]', 'tags["k"]'),
    ("var.n * 2 + 1", "n * 2 + 1"),
    ("!var.on", "not on"),
    ("-(1)", "-1"),
    ("1 + 2 * 3", "7"),
    ('upper("x")', '"X"'),
    ('"%{ if var.on }yes%{ else }no%{ endif }"', "f\"{'yes' if on else 'no'}\""),
    ("terraform.workspace", 'config.get("workspace", "default")'),
    ("timestamp()", '_tf.todo("timestamp()")'),
    ('try(var.tags["k"], "d")', "_tf.todo('try(var.tags[\"k\"], \"d\")')"),
]


@pytest.mark.parametrize(("hcl", "python"), KNOWN_AT_SYNTH, ids=[h for h, _ in KNOWN_AT_SYNTH])
def test_known_at_synth(tmp_path, hcl, python):
    assert local(tmp_path, hcl) == python


AT_APPLY = [
    ('"${demo_thing.a.arn}-x"', 'f"{a.arn}-x"'),
    ("demo_thing.a.id", "a.id"),
    ("demo_thing.counted[1].id", "counted[1].id"),
    ("demo_thing.counted[*].id", "[s.id for s in counted]"),
    ('demo_thing.a.name == "x" ? 1 : 2', 'cel(\'name == "x" ? 1 : 2\', name=a.name)'),
    ("upper(demo_thing.a.name)", 'cel("name.upperAscii()", name=a.name)'),
    ("length(demo_thing.a.rules)", 'cel("size(rules)", rules=a.rules)'),
    ('format("%s/%s", var.name, demo_thing.a.arn)', 'f"{name}/{a.arn}"'),
    ('join(":", [var.name, demo_thing.a.arn])', 'f"{name}:{a.arn}"'),
    ("jsonencode({ r = demo_thing.a.arn })", 'buldoz.fn.jsonencode({"r": a.arn})'),
    ("base64encode(demo_thing.a.arn)", "buldoz.fn.base64encode(a.arn)"),
    ('merge(var.tags, { arn = demo_thing.a.arn })', '{**tags, "arn": a.arn}'),
    ("sensitive(demo_thing.a.arn)", "Output.secret(a.arn)"),
    ("regex(\"x\", demo_thing.a.arn)", "_tf.todo('regex(\"x\", demo_thing.a.arn)')"),
]


@pytest.mark.parametrize(("hcl", "python"), AT_APPLY, ids=[h for h, _ in AT_APPLY])
def test_known_at_apply(tmp_path, hcl, python):
    assert local(tmp_path, hcl) == python


def test_layout_splits_like_ruff_format():
    long = M.Call(M.Attr(M.Name("tfdemo"), "demo_thing"), [M.Lit("web")],
                  [(f"argument_{i}", M.Lit(f"value number {i}")) for i in range(4)])
    f = M.SourceFile("main.py", "Doc.", [M.Assign(M.Name("web"), long)])
    text = print_file(f, set())
    assert text.splitlines()[2:] == [
        "web = tfdemo.demo_thing(",
        '    "web",',
        '    argument_0="value number 0",',
        '    argument_1="value number 1",',
        '    argument_2="value number 2",',
        '    argument_3="value number 3",',
        ")",
    ]
    assert all(len(line) <= WIDTH for line in text.splitlines())


def test_string_quotes():
    assert py_string("a") == '"a"'
    assert py_string('say "hi"') == "'say \"hi\"'"
    assert py_string("tab\tnl\n") == '"tab\\tnl\\n"'


def test_slug_keys():
    keys = ["arn:aws:iam::aws:policy/ReadOnlyAccess", "plain", "a/b", "a:b"]
    slugs = slug_keys(keys)
    assert slugs["arn:aws:iam::aws:policy/ReadOnlyAccess"] == "arn-aws-iam--aws-policy-ReadOnlyAccess"
    assert slugs["plain"] == "plain"
    assert slugs["a/b"].startswith("a-b-") and slugs["a:b"].startswith("a-b-") and slugs["a/b"] != slugs["a:b"]


def test_helpers_key_matches_the_map(tmp_path):
    """``_tf.key`` (in the program) and the address map's slug rule agree."""
    import importlib.util

    from buldoz_convert.writer import helpers_text

    path = tmp_path / "_tf.py"
    path.write_text(helpers_text())
    spec = importlib.util.spec_from_file_location("_tf_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    keys = ["arn:aws:iam::aws:policy/ReadOnlyAccess", "plain", "a/b", "a:b", "a-b"]
    assert {k: module.key(k, keys) for k in keys} == slug_keys(keys)
    assert module.jsonencode({"b": "<x>", "a": [1, True]}) == '{"a":[1,true],"b":"\\u003cx\\u003e"}'
    assert module.tostring(True) == "true" and module.tonumber("3600") == 3600


def test_module_dedent_of_commented_blocks():
    from buldoz_convert.lower import _commented

    block = textwrap.dedent('''\
        data "x" "y" {
          a = 1
        }''')
    assert _commented(block) == ['  data "x" "y" {', "    a = 1", "  }"]


def test_identifiers():
    from buldoz_convert.naming import Scope, address_name, export_name

    names = Scope({"config"})
    assert names.add("_", "conventions") == "conventions"  # nothing left of the name: the fallback
    assert names.add("conventions") == "conventions_"
    assert names.add("config") == "config_" and names.add("class") == "class_" and names.add("list") == "list_"
    assert address_name("_private") == "private" and address_name("policy_resource-groups") == \
        "policy_resource-groups"
    assert export_name("label-values") == "label_values" and export_name("Arn") == "arn"
