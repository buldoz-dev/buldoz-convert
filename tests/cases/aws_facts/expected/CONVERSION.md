# Conversion checklist

Converted from Terraform by `bdz convert` (source: `tests/cases/aws_facts`). Tick the items as you handle them, then delete this file. `TODO(bdz convert)` marks each place in the code.

- Resources: 1 plain (classification; every resource is written on its plain type until build step C4)
- Data sources: 2 backend, 1 mechanism

## Needs a human (4)

- [ ] `main.tf:24` data.aws_caller_identity.current.arn: no backend fact (TODO)
- [ ] `main.tf:15` provider aws: its account is config key 'default_account', left empty for bdz import terraform to fill
- [ ] `main.tf:19` provider aws.audit: its account is config key 'audit_account', left empty for bdz import terraform to fill
- [ ] `main.tf:50` aws_iam_role.auditor: description: data.aws_caller_identity.current.arn: no backend fact
