"""Parser fidelity (tf-convert § HCL parsing, ◆1): the corpus parsed by
tree-sitter-hcl, normalized (buldoz_convert.hcl.dump), equals hashicorp/hcl's
parse of it (oracle/main.go). ``corpus/oracle.json`` is the oracle's output,
committed so the comparison runs everywhere; the CI ``oracle`` job
regenerates it with ``go run`` and fails if it changed.

``corpus/gaps/`` holds tree-sitter-hcl's known grammar gaps: hashicorp/hcl
parses them, tree-sitter-hcl must still fail (a strict expectation: when the
grammar fixes one, the test says so and the file moves to ``hand/``)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from buldoz_convert.hcl import HclSyntaxError, parse_file
from buldoz_convert.hcl.dump import dump_body

CORPUS = Path(__file__).parent / "corpus"
ORACLE = json.loads((CORPUS / "oracle.json").read_text())


def test_every_corpus_file_is_in_the_oracle_output():
    files = sorted(p.relative_to(CORPUS).as_posix() for p in CORPUS.rglob("*") if p.suffix in (".tf", ".tfvars"))
    assert files == sorted(ORACLE), "regenerate corpus/oracle.json: cd oracle && go run . ../tests/corpus"


@pytest.mark.parametrize("name", sorted(n for n in ORACLE if not n.startswith("gaps/")))
def test_tree_sitter_parse_equals_hashicorp_hcl(name):
    want = ORACLE[name]
    assert "error" not in want, want
    got = dump_body(parse_file(CORPUS / name, name).body)
    if got != want:  # narrow the failure to the attributes that differ
        for key in sorted(set(want["attrs"]) | set(got["attrs"])):
            assert got["attrs"].get(key) == want["attrs"].get(key), key
        assert got["blocks"] == want["blocks"]


@pytest.mark.parametrize("name", sorted(n for n in ORACLE if n.startswith("gaps/")))
def test_known_grammar_gap_still_fails(name):
    assert "error" not in ORACLE[name], "hashicorp/hcl must parse a gap file"
    with pytest.raises(HclSyntaxError):
        parse_file(CORPUS / name, name)
