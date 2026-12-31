# Conversion checklist

Converted from Terraform by `bdz convert` (source: `tests/cases/native`). Tick the items as you handle them, then delete this file. `TODO(bdz convert)` marks each place in the code.

- Resources: 8 native, 5 folded, 2 fallback
- Data sources: 1 backend, 1 mechanism

## Needs a human (2)

- [ ] `main.tf:106` shaped_named.generated: legacy_mode: state_only: the native type does not serve it yet (TODO; input to the property track)
- [ ] `main.tf:104` shaped_named.generated: name_prefix: the name is generated from the logical name; to keep the existing object, set its name to the one in state

## Behaviour differences

- force_destroy: Terraform behaviour only (synthetic) (shaped_named.doc)
- module.box.shaped_tagged.this: Labels becomes an exclusive list (items attached outside the program are detached) (module.box.shaped_label.own, shaped_label.box)
- shaped_tagged.main: Labels becomes an exclusive list (items attached outside the program are detached) (module.labels.shaped_label.these, shaped_label.main)
- shaped_tagged.sized: Labels becomes an exclusive list (items attached outside the program are detached) (shaped_label.sized)
