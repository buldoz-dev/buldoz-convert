# Conversion checklist

Converted from Terraform by `bdz convert` (source: `tests/cases/plain`). Tick the items as you handle them, then delete this file. `TODO(bdz convert)` marks each place in the code.

- Resources: 16 native (classification; every resource is written on its plain type until build step C4)
- Data sources: 6 backend, 1 lookup, 1 remote_state

## Needs a human (18)

- [ ] `main.tf:46` data.terraform_remote_state.network: terraform_remote_state → StackReference when converted in the same run, else a generated data source reading the tfstate (◆4)
- [ ] `main.tf:56` data.fake_lookup.image: provider lookups are not built yet: a TODO until they land (06 lookup)
- [ ] `main.tf:33` provider fake: assume_role → a [credentials] block in buldoz.toml
- [ ] `main.tf:37` provider fake: assume_role.role_arn is computed ("arn:aws:iam::${fake_parent.org.Id}:role/Admin"): write it in buldoz.toml [credentials."tffake.default".default]
- [ ] `main.tf:33` provider fake: its account is config key 'default_account', left empty for bdz import terraform to fill
- [ ] `main.tf:88` fake_parent.org: native target fake:Parent not written yet (build step C4): tffake:fake_parent on the plain path
- [ ] `main.tf:98` fake_tagged.sized: native target fake:Tagged not written yet (build step C4): tffake:fake_tagged on the plain path
- [ ] `main.tf:105` fake_tagged.replica: native target fake:Tagged not written yet (build step C4): tffake:fake_tagged on the plain path
- [ ] `main.tf:114` fake_single.audit: native target fake:Single not written yet (build step C4): tffake:fake_single on the plain path
- [ ] `main.tf:119` fake_named.policy: native target fake:Named not written yet (build step C4): tffake:fake_named on the plain path
- [ ] `main.tf:123` fake_named.policy: Target: data.terraform_remote_state.network: terraform_remote_state is converted with build step C9 (◆4)
- [ ] `main.tf:126` fake_opaque.image: native target fake:Opaque not written yet (build step C4): tffake:fake_opaque on the plain path
- [ ] `main.tf:127` fake_opaque.image: Payload: data.fake_lookup.image: provider lookups are not built yet (06 lookup; build step C9)
- [ ] `main.tf:159` fake_member.lead: native target fake:Member not written yet (build step C4): tffake:fake_member on the plain path
- [ ] `modules/label/main.tf:12` [modules/label] fake_single.this: native target fake:Single not written yet (build step C4): tffake:fake_single on the plain path
- [ ] `modules/team/main.tf:32` [modules/team] fake_parent.group: native target fake:Parent not written yet (build step C4): tffake:fake_parent on the plain path
- [ ] `modules/team/main.tf:38` [modules/team] fake_member.member: native target fake:Member not written yet (build step C4): tffake:fake_member on the plain path
- [ ] `modules/team/main.tf:45` [modules/team] fake_slow.quota: native target fake:Slow not written yet (build step C4): tffake:fake_slow on the plain path
