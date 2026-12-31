# Conversion checklist

Converted from Terraform by `bdz convert` (source: `tests/cases/plain`). Tick the items as you handle them, then delete this file. `TODO(bdz convert)` marks each place in the code.

- Resources: 16 plain
- Data sources: 6 backend, 1 lookup, 1 remote_state

## Needs a human (7)

- [ ] `main.tf:46` data.terraform_remote_state.network: terraform_remote_state → StackReference when converted in the same run, else a generated data source reading the tfstate (◆4)
- [ ] `main.tf:56` data.fake_lookup.image: provider lookups are not built yet: a TODO until they land (06 lookup)
- [ ] `main.tf:33` provider fake: assume_role → a [credentials] block in buldoz.toml
- [ ] `main.tf:37` provider fake: assume_role.role_arn is computed ("arn:aws:iam::${fake_parent.org.Id}:role/Admin"): write it in buldoz.toml [credentials."tffake.default".default]
- [ ] `main.tf:33` provider fake: its account is config key 'default_account', left empty for bdz import terraform to fill
- [ ] `main.tf:123` fake_named.policy: Target: data.terraform_remote_state.network: terraform_remote_state is converted with build step C9 (◆4)
- [ ] `main.tf:127` fake_opaque.image: Payload: data.fake_lookup.image: provider lookups are not built yet (06 lookup; build step C9)
