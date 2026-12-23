# buldoz-convert

`bdz convert`: a one-shot converter from a Terraform configuration (`.tf`) to a
[Buldoz](https://buldoz.dev) program in Python or TypeScript that you then own.
Paired with `bdz import terraform`, converted code plus imported state gives a
zero-diff migration.

Status: in development. Design and build order: the engine repository's
[`docs/plan/tf-convert.md`](https://github.com/buldoz-dev/buldoz/blob/main/docs/plan/tf-convert.md).

Provider-specific data (the Terraform → native attribute map, `tfmap.json`)
comes from each provider's bundle; this repository has no provider code.

Licence: Apache-2.0.
