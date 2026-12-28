# Conversion checklist

Converted from Terraform by `bdz convert` (source: `tests/cases/policy`). Tick the items as you handle them, then delete this file. `TODO(bdz convert)` marks each place in the code.

- Resources: 6 native (classification; every resource is written on its plain type until build step C4)
- Data sources: 1 backend, 7 mechanism

## Needs a human (6)

- [ ] `main.tf:34` fake_parent.org: native target fake:Parent not written yet (build step C4): tffake:fake_parent on the plain path
- [ ] `main.tf:105` data.aws_iam_policy_document.later: policy document not converted: source_policy_documents: a document known only at apply
- [ ] `main.tf:109` fake_named.merged: native target fake:Named not written yet (build step C4): tffake:fake_named on the plain path
- [ ] `main.tf:114` fake_named.readers: native target fake:Named not written yet (build step C4): tffake:fake_named on the plain path
- [ ] `main.tf:119` fake_named.bucket: native target fake:Named not written yet (build step C4): tffake:fake_named on the plain path
- [ ] `modules/access/main.tf:54` [modules/access] fake_named.role: native target fake:Named not written yet (build step C4): tffake:fake_named on the plain path
