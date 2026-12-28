# Conversion checklist

Converted from Terraform by `bdz convert` (source: `tests/cases/blocks`). Tick the items as you handle them, then delete this file. `TODO(bdz convert)` marks each place in the code.

- Resources: 2 plain (classification; every resource is written on its plain type until build step C4)
- Data sources: none

## Needs a human (3)

- [ ] `main.tf:14` provider demo: its account is config key 'default_account', left empty for bdz import terraform to fill
- [ ] `main.tf:50` demo_thing.web: not_in_schema: not an argument of demo_thing in recording example/demo 1.0.0: left out
- [ ] [registries] tfdemo: no registry bundle for example/demo (not given with --registries, not shipped by an installed package buldoz_tfdemo, not in the registry cache registries/tfdemo/<version>): the engine needs it to plan (attribute shapes came from the recorded schema); install the provider's bundle or pass --registries tfdemo=<bundle>

## Behaviour differences

- create_before_destroy = false → delete_before_replace (Buldoz creates first by default) (demo_thing.web)
