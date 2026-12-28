# buldoz-convert

`bdz convert`: a one-shot converter from a Terraform configuration (`.tf`) to a
[Buldoz](https://buldoz.dev) program in Python or TypeScript that you then own.
Paired with `bdz import terraform`, converted code plus imported state gives a
zero-diff migration.

Status: build steps C3 (the Python program on plain targets) and C6 (local
modules as components). Design and build order: the engine repository's
[`docs/plan/tf-convert.md`](https://github.com/buldoz-dev/buldoz/blob/main/docs/plan/tf-convert.md).

Provider-specific data (the Terraform → native attribute map, `tfmap.json`)
comes from each provider's bundle; this repository has no provider code.

Licence: Apache-2.0.

## Usage

```sh
bdz convert ./infra --registries tfaws=<plain bundle> [--registries aws=<bundle with a tfmap>] \
    [--schema hashicorp/aws=<recording>] [--env prod=prod.tfvars] [--out ./infra/buldoz] [--dry-run] [--json]
```

`bdz convert` is the engine CLI's subcommand when this package is installed
next to it (entry point group `buldoz.commands`); `bdz-convert` is the same
command on its own. Exit status: 0, 1 on an error, 3 with `--fail-on-todo`
when anything needs a human. `--dry-run` runs the whole conversion and
prints the report without writing anything.

What it writes (`--out`, default `<dir>/buldoz`; a non-empty directory is
refused unless it holds an earlier conversion):

- `main.py`: the root module. Every resource is on its plain `tf<name>:`
  type (Terraform's type and attribute names: build step C3), in dependency
  order, each with its origin comment (`# main.tf:12 aws_s3_bucket.logs`);
  variables read `Config`, outputs are exports, providers are backends.
- `modules/<name>.py`: each local module once, a `ComponentResource`
  (variables → keyword parameters, outputs → attributes, configuration
  aliases → provider parameters), or, without resources, a function
  returning a dataclass (C6).
- `_tf.py`: the helpers the code calls (Terraform's iteration order, set and
  number conversions, the address key rule, a few interim bridges).
- `buldoz.toml`: `[config]` from tfvars and provider settings, `[env.*]`
  from `--env`, `[providers]` with the lock file's versions, `[registries]`,
  `[credentials.*]` from `assume_role`/`profile`, a `[store]` suggestion.
- `tf-address-map.json`: each Terraform address's Buldoz address, for
  `bdz import terraform` (engine `tf-address-map.schema.json`).
- `CONVERSION.md`: the report's "needs a human" checklist.

What a later build step converts is a `TODO(bdz convert)` comment in the
code, a `_tf.todo("<the Terraform expression>")` value (None: the property is
left out), and an item of the report: native targets (C4), data sources
other than backend facts (lookups, `terraform_remote_state`, policy
documents: C9), registry and git modules (C8).

The shapes of plain types (which names are blocks, how they nest, their
Python names) come from the plain bundle given for the kind (`--registries
tfaws=…`), else from a recorded schema (`--schema`), else every block is a
list of objects.

## Layout

- `src/buldoz_convert/hcl/`: the HCL front (tree-sitter-hcl, folded into an
  hclsyntax-shaped tree);
- `config.py`: the configuration model (root module, local modules, tfvars,
  the lock file);
- `evaluate.py`, `functions.py`, `values.py`, `num.py`: the partial evaluator
  and the Terraform function subset;
- `registries.py`, `classify.py`: the ladders, through each bundle's `tfmap.json`;
- `lower.py`, `exprs.py`, `model.py`: the lowering into the language-neutral
  program model (declarations, modules, providers, the address map) and the
  expressions with their function ladder;
- `pyprint.py`, `writer.py`, `templates/_tf.py`: the Python printer and the
  files of the program; `shapes.py`: the shapes of plain types;
- `report.py`, `pipeline.py`, `cli.py`: the report and `bdz convert`;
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
- **Program goldens**: `tests/cases/<case>/expected/` is the program a case
  converts to, and `expected.ir.json` what it synthesizes to through the SDK
  (`buldoz.testing.synth`, buldoz-python's `buldoz` package, a dev
  dependency) with the plain bundle generated from the fake twin's recorded
  schema; `ruff check` and `ruff format --check` run on it with ruff's
  defaults. `BULDOZ_UPDATE_SNAPSHOTS=1 uv run pytest tests/test_program.py`
  rewrites them.
