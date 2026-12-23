"""The evaluator's Terraform functions against vectors recorded with
Terraform's own console (scripts/record_vectors.py, tests/vectors)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from buldoz_convert.config import Module
from buldoz_convert.evaluate import Evaluator, Scope, _Trace
from buldoz_convert.functions import FnContext
from buldoz_convert.hcl import parse
from buldoz_convert.values import EvalError, json_encode

VECTORS = Path(__file__).parent / "vectors"
DOC = json.loads((VECTORS / "functions.json").read_text())


def evaluate(expr: str):
    file = parse(f"v = {expr}\n".encode(), "vector.tf")
    ev = Evaluator.__new__(Evaluator)
    ev.fn_ctx = FnContext(VECTORS / "files")
    ev.workspace = "default"
    scope = Scope(Module(VECTORS / "files", "."), {})
    return ev.eval(file.body.attributes["v"].expr, scope, {}, _Trace())


@pytest.mark.parametrize("vector", DOC["vectors"], ids=[v["expr"] for v in DOC["vectors"]])
def test_vector(vector):
    if "error" in vector:
        with pytest.raises(EvalError):
            evaluate(vector["expr"])
    else:
        assert json_encode(evaluate(vector["expr"])) == vector["json"]
