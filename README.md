# buldoz-convert

`bdz convert`: a one-shot converter from a Terraform configuration (`.tf`) to a
[Buldoz](https://buldoz.dev) program in Python or TypeScript that you then own.
Paired with `bdz import terraform`, converted code plus imported state gives a
zero-diff migration.

Status: build step C2 (parse, load, evaluate, classify; `--dry-run` report). Design and build order: the engine repository's
[`docs/plan/tf-convert.md`](https://github.com/buldoz-dev/buldoz/blob/main/docs/plan/tf-convert.md).

Provider-specific data (the Terraform → native attribute map, `tfmap.json`)
comes from each provider's bundle; this repository has no provider code.

Licence: Apache-2.0.

## Usage

Build step C2 serves the dry run, a report of what the conversion would do
(nothing is written; writing the program is C3):

```sh
bdz convert ./infra --dry-run --registries aws=<bundle dir> [--env prod=prod.tfvars] [--json]
```

`bdz convert` is the engine CLI's subcommand when this package is installed
next to it (entry point group `buldoz.commands`); `bdz-convert` is the same
command on its own. Exit status: 0, 1 on an error, 3 with `--fail-on-todo`
when anything needs a human.

## Layout

- `src/buldoz_convert/hcl/`: the HCL front (tree-sitter-hcl, folded into an
  hclsyntax-shaped tree);
- `config.py`: the configuration model (root module, local modules, tfvars);
- `evaluate.py`, `functions.py`, `values.py`, `num.py`: the partial evaluator
  and the Terraform function subset;
- `registries.py`, `classify.py`: the ladders, through each bundle's `tfmap.json`;
- `report.py`, `cli.py`: the report and `bdz convert`;
- `oracle/`: the dev-only hashicorp/hcl dumper (Go) the CI compares the parser with.

## Development

The engine packages (buldoz-registry and what it needs) and the Python
packages (buldoz-core) are path dependencies: check the engine repository and
buldoz-python out next to this one.

```
buldoz/          buldoz-dev/buldoz at the commit in BULDOZ_REV
buldoz-python/   buldoz-dev/buldoz-python at the commit in buldoz/BULDOZ_PYTHON_REV
buldoz-convert/  this repository
```

CI checks out exactly those commits. Bumping the engine is a change to
`BULDOZ_REV` (and `uv lock` when the engine's packages changed their
dependencies).

```sh
uv sync
uv run pytest
uvx ruff@0.17.8 check .
```

- **Parser oracle**: `tests/corpus/oracle.json` is hashicorp/hcl's parse of the
  corpus; after changing the corpus, regenerate it with
  `cd oracle && go run . ../tests/corpus > ../tests/corpus/oracle.json`
  (the CI `oracle` job fails when it is stale). `tests/corpus/gaps/` holds
  tree-sitter-hcl's known grammar gaps.
- **Function vectors**: `tests/vectors/functions.txt` lists expressions;
  `uv run python scripts/record_vectors.py` records their values with `terraform console`
  (or `--terraform tofu`) into `functions.json`.
- **Report snapshot**: `BULDOZ_UPDATE_SNAPSHOTS=1 uv run pytest tests/test_report.py`
  rewrites `tests/cases/fake/report.{json,txt}`; review the diff.
