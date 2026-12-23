"""The HCL front beyond what the oracle compares: source ranges, comments,
errors, and bare templates."""

from __future__ import annotations

import pytest

from buldoz_convert.hcl import HclSyntaxError, parse
from buldoz_convert.hcl import ast as A
from buldoz_convert.hcl.parser import parse_template

SRC = b"""# leading comment
resource "aws_sqs_queue" "jobs" { // trailing
  name = "jobs-${var.stage}"
  /* block */
  tags = {
    a = 1
  }
}
"""


def test_ranges_and_comments():
    f = parse(SRC, "main.tf")
    block = f.body.blocks[0]
    assert (block.type, block.labels) == ("resource", ["aws_sqs_queue", "jobs"])
    assert str(block.rng) == "main.tf:2"
    name = block.body.attributes["name"]
    assert (name.rng.line, name.rng.col) == (3, 3)
    assert f.text(name.expr.rng) == '"jobs-${var.stage}"'
    assert [c.text for c in f.comments] == ["# leading comment", "// trailing", "/* block */"]
    assert [c.rng.line for c in f.comments] == [1, 2, 4]


def test_traversal_shapes():
    f = parse(b'a = x.y[0]["k"].z\nb = x[var.i].z\nc = x[*].y\nd = x.*.y[0]\n', "t.tf")
    a = f.body.attributes
    assert isinstance(a["a"].expr, A.ScopeTraversal)
    assert a["a"].expr.text() == "x.y[0]['k'].z"
    assert isinstance(a["b"].expr, A.RelativeTraversal) and isinstance(a["b"].expr.source, A.Index)
    c = a["c"].expr
    assert isinstance(c, A.Splat) and not c.attr_only
    d = a["d"].expr  # the index after an attribute-only splat applies to the result
    assert isinstance(d, A.RelativeTraversal) and isinstance(d.source, A.Splat) and d.source.attr_only


def test_chained_conditional_is_right_associative():
    e = parse(b"v = a ? 1 : b ? 2 : 3\n", "t.tf").body.attributes["v"].expr
    assert isinstance(e, A.Conditional) and isinstance(e.false, A.Conditional)
    assert isinstance(e.cond, A.ScopeTraversal) and e.cond.root == "a"


def test_template_wrap_and_directives():
    a = parse(b'w = "${x}"\nt = "a${x}"\nd = "%{ if c }y%{ endif }"\n', "t.tf").body.attributes
    assert isinstance(a["w"].expr, A.TemplateWrap)
    assert isinstance(a["t"].expr, A.TemplateExpr)
    assert isinstance(a["d"].expr.parts[0], A.Conditional)


def test_syntax_error_has_a_position():
    with pytest.raises(HclSyntaxError) as exc:
        parse(b'resource "a" "b" {\n  x = = 1\n}\n', "bad.tf")
    rng, message = exc.value.errors[0]
    assert (rng.file, rng.line) == ("bad.tf", 2)
    assert "syntax error" in message


def test_exponent_gap_hint():
    with pytest.raises(HclSyntaxError) as exc:
        parse(b"v = 1e3\n", "n.tf")
    assert "write 1.0e3" in str(exc.value)


def test_duplicate_attribute():
    with pytest.raises(HclSyntaxError, match="redefined"):
        parse(b"a = 1\na = 2\n", "d.tf")


def test_labels_unescaped():
    f = parse(b'block "a\\"b" ident {}\n', "l.tf")
    assert f.body.blocks[0].labels == ['a"b', "ident"]


def test_bare_template():
    t = parse_template("Hi ${name}\n%{ for x in xs ~}\n- ${x}\n%{ endfor ~}\n", "t.tpl")
    assert isinstance(t, A.TemplateExpr)
    names = {n.root for n in A.walk(t) if isinstance(n, A.ScopeTraversal)}
    assert names == {"name", "x", "xs"}
    assert isinstance(parse_template("${x}", "w.tpl"), A.TemplateWrap)


def test_numbers():
    a = parse(b"i = 42\nf = 1.5\ne = 1.5e3\n", "n.tf").body.attributes
    assert a["i"].expr.value == 42 and a["e"].expr.value == 1500
    from fractions import Fraction

    assert a["f"].expr.value == Fraction(3, 2)
