# Conversion checklist

Converted from Terraform by `bdz convert` (source: `tests/cases/blocks`). Tick the items as you handle them, then delete this file. `TODO(bdz convert)` marks each place in the code.

- Resources: 2 plain (classification; every resource is written on its plain type until build step C4)
- Data sources: none

## Needs a human (2)

- [ ] `main.tf:14` provider demo: its account is config key 'default_account', left empty for bdz import terraform to fill
- [ ] `main.tf:50` demo_thing.web: not_in_schema: not an argument of demo_thing in recording example/demo 1.0.0: left out

## Behaviour differences

- create_before_destroy = false → delete_before_replace (Buldoz creates first by default) (demo_thing.web)
