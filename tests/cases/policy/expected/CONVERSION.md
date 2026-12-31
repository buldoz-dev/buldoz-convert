# Conversion checklist

Converted from Terraform by `bdz convert` (source: `tests/cases/policy`). Tick the items as you handle them, then delete this file. `TODO(bdz convert)` marks each place in the code.

- Resources: 6 plain
- Data sources: 1 backend, 7 mechanism

## Needs a human (1)

- [ ] `main.tf:105` data.aws_iam_policy_document.later: policy document not converted: source_policy_documents: a document known only at apply
