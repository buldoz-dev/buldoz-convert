# Conversion checklist

Converted from Terraform by `bdz convert` (source: `tests/cases/aws_facts`). Tick the items as you handle them, then delete this file. `TODO(bdz convert)` marks each place in the code.

- Resources: 1 plain (classification; every resource is written on its plain type until build step C4)
- Data sources: 2 backend, 1 mechanism

## Needs a human (5)

- [ ] `main.tf:24` data.aws_caller_identity.current.arn: no backend fact (TODO)
- [ ] `main.tf:15` provider aws: its account is config key 'default_account', left empty for bdz import terraform to fill
- [ ] `main.tf:19` provider aws.audit: its account is config key 'audit_account', left empty for bdz import terraform to fill
- [ ] `main.tf:50` aws_iam_role.auditor: description: data.aws_caller_identity.current.arn: no backend fact
- [ ] [registries] tfaws: no registry bundle for hashicorp/aws (not given with --registries, not shipped by an installed package buldoz_tfaws, not in the registry cache registries/tfaws/4.67.0): attribute types are unknown, so values stay as written (a string default for a number attribute stays a string) and synth may refuse them; install the provider's bundle or pass --registries tfaws=<bundle>
