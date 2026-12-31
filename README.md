# buldoz-convert

`bdz convert`: a one-shot converter from a Terraform configuration (`.tf`) to a
[Buldoz](https://buldoz.dev) program in Python or TypeScript that you then own.
Paired with `bdz import terraform`, converted code plus imported state gives a
zero-diff migration.

Status: build steps C3 (the Python program on plain targets), C4 (native
targets from the provider's tfmap: types, attribute transforms, folds into
parents) and C6 (local modules as components), and from C9 policy documents
and the caller identity's account. Design and build order: the engine repository's
[`docs/plan/tf-convert.md`](https://github.com/buldoz-dev/buldoz/blob/main/docs/plan/tf-convert.md).

Provider-specific data (the Terraform → native attribute map, `tfmap.json`)
comes from each provider's bundle; this repository has no provider code.

Licence: Apache-2.0.

## Usage

```sh
bdz convert ./infra [--registries tfaws=<plain bundle>] [--registries aws=<bundle with a tfmap>] \
    [--schema hashicorp/aws=<recording>] [--env prod=prod.tfvars] [--out ./infra/buldoz] [--dry-run] [--json] \
    [--plain hashicorp/aws]
```

The registry bundles of the configuration's providers are found the way
the engine finds a `[registries] <ns> = "<version>"` pin for `bdz plan`:
the `bundle/` the installed package `buldoz_<ns>` ships (`buldoz_tfaws`,
from buldoz-tfaws, for `hashicorp/aws`'s plain kind `tfaws`) when its
version is the one `.terraform.lock.hcl` pins, else the registry cache
(`~/.cache/buldoz/registries/<ns>/<version>`), else the shipped bundle of
another version (reported). Native candidates (the provider's name, `aws`)
are kept only when their bundle's tfmap maps the provider. `--registries`
overrides what is found. A found bundle is pinned by version in the
program's `[registries]`, a given one by path; a provider without a
bundle is a "needs a human" item (`registry_bundle`).

`bdz convert` is the engine CLI's subcommand when this package is installed
next to it (entry point group `buldoz.commands`); `bdz-convert` is the same
command on its own. Exit status: 0, 1 on an error, 3 with `--fail-on-todo`
when anything needs a human. `--dry-run` runs the whole conversion and
prints the report without writing anything.

What it writes (`--out`, default `<dir>/buldoz`; a non-empty directory is
refused unless it holds an earlier conversion):

- `main.py`: the root module, in dependency order, each declaration with its
  origin comment (`# main.tf:12 aws_s3_bucket.logs`); variables read
  `Config`, outputs are exports, providers are backends. Each resource is
  on the native type its provider's tfmap names (`aws.iam.Role`, its
  attributes renamed and transformed by the entry: JSON policy strings as
  objects, map-form tags, `name_prefix` → autoname, dropped and
  `state_only` attributes noted), folded into its parent's property when
  the entry says so (an attachment: `managed_policy_arns=[…]` on a parent
  of the same module, else `role.add_managed_policy_arn(…)`, through module
  outputs and variables too), or on its plain `tf<name>:` type (Terraform's
  type and attribute names) when the provider has no tfmap, the type no
  entry, the parent is not in the program, or `--plain` names the
  provider. A provider whose resources need both is declared once per kind
  (`aws_default` and `aws_default_plain`).
- `modules/<name>.py`: each local module once, a `ComponentResource`
  (variables → keyword parameters, outputs → attributes, configuration
  aliases → provider parameters), or, without resources, a function
  returning a dataclass (C6).
- `_tf.py`: the helpers the code calls (Terraform's iteration order, set and
  number conversions, the address key rule, IAM policy documents).
- `buldoz.toml`: `[config]` from tfvars and provider settings, `[env.*]`
  from `--env`, `[providers]` with the lock file's versions, `[registries]`,
  `[credentials.*]` from `assume_role`/`profile`, a `[store]` suggestion.
- `tf-address-map.json`: each Terraform address's Buldoz node (address, native
  or plain type, backend) or the parent property it was folded into
  (`property_of`: the parent's address, the property path, the item
  template), for `bdz import terraform` (engine `tf-address-map.schema.json`;
  the identifiers come from the tfmap's `import` rules); also where the state
  is (`state`: the backend block's literal s3 or local location) and which
  empty account keys the importer fills (`accounts`: backend → key).
- `CONVERSION.md`: the report's "needs a human" checklist.

Data sources the converter writes today:

- **backend facts** (`aws_caller_identity.account_id`, a tfmap's `backend`
  entries): the backend's account (or region), read where used: the
  provider's `account` setting, a config key the importer fills when
  Terraform does not state it. `arn` and `user_id` are not facts: `TODO`s;
- **`aws_iam_policy_document`**: the document itself, a dict in IAM's JSON
  shape rendered by the data source's own rules (sets unique and sorted in
  reverse, one element a string, principals and conditions grouped, `&{…}`
  policy variables, an empty `Sid` kept before hashicorp/aws 5.0 per the
  lock file). What only the program knows (a set of program values, a
  dynamic block over a collection, source and override documents) is
  finished at synth by the same rules (`_tf.policy_values`,
  `policy_principals`, `policy_conditions`, `policy_merge`); `.json` and
  `.minified_json` are `_tf.policy_json(doc)`, Terraform's spelling. A
  document that cannot be written whole (an argument known only at apply)
  stays a `TODO`, and so does every argument referencing it.

Until the aws bundle's tfmap carries these two data sources (build step
C5), the converter holds their entries itself (`DEFAULT_DATA_SOURCES`); a
tfmap entry wins.

What a later build step converts is a `TODO(bdz convert)` comment in the
code, a `_tf.todo("<the Terraform expression>")` value (None: the property is
left out), and an item of the report: `split`/`extra` structure and
mechanisms other than `adopt_default` (C4 follow-ups), other data sources
(lookups, `Type.get`, `terraform_remote_state`: C9), registry and git
modules (C8).

The shapes of plain types (which names are blocks, how they nest, their
Python names) come from the plain bundle of the kind (found installed, or `--registries
tfaws=…`), else from a recorded schema (`--schema`), else every block is a
list of objects.

## Layout

- `src/buldoz_convert/hcl/`: the HCL front (tree-sitter-hcl, folded into an
  hclsyntax-shaped tree);
- `config.py`: the configuration model (root module, local modules, tfvars,
  the lock file);
- `evaluate.py`, `functions.py`, `values.py`, `num.py`: the partial evaluator
  and the Terraform function subset;
- `registries.py`, `targets.py`, `classify.py`: the ladders, through each bundle's `tfmap.json`
  (`targets.py`: what each resource becomes, its fold's parent);
- `policy.py`: `aws_iam_policy_document` as the document (its rules in `templates/_tf.py`);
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
  rewrites them. The C3 cases (`plain`, `policy`) stay on the plain path
  (`--plain buldoz/fake`); `native` is a Terraform-shaped twin of the fake
  (`example/shaped`: snake_case names, JSON strings, `name_prefix`, units,
  enum spellings, attachment resources) whose own tfmap
  (`tests/cases/native/tfmap/`, compiled into a copy of the fake bundle by
  the `shaped_bundle` fixture) maps it onto the fake's native types, with a
  recording (`recording.json`) for its plain fallbacks.
