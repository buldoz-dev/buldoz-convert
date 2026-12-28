"""Converted from Terraform by bdz convert (source: tests/cases/plain; see tf-address-map.json)."""

from buldoz import Config, ResourceOptions, cel, export
from buldoz.providers import tffake

import _tf
from modules.conventions import conventions
from modules.label import Label
from modules.team import Team

config = Config()

# main.tf:60 variable "stage"
stage = config.get("stage", "dev")

# main.tf:65 variable "replicas"
replicas = config.get_int("replicas", 2)

# main.tf:70 variable "sizes"
sizes = config.get_object("sizes", {"small": 1, "large": 3})

# main.tf:78 variable "with_audit"
with_audit = config.get_bool("with_audit", False)

# the account of provider fake, filled by bdz import terraform
default_account = config.require("default_account")

# main.tf:46 data.terraform_remote_state.network
# TODO(bdz convert): data.terraform_remote_state.network: terraform_remote_state is converted with build step C9 (◆4)
#   data "terraform_remote_state" "network" {
#     backend = "s3"
#     config = {
#       bucket = "example-state"
#       key    = "plain/network"
#     }
#   }

# main.tf:83 locals
policy_ = _tf.jsonencode({"Version": "2012-10-17", "Statement": []})

# main.tf:21 module "_shared"
shared = conventions(project="shop", stage=stage)

# main.tf:27 provider "fake" (alias ops)
fake_ops = tffake.Provider("ops", account="000000000002", region=shared.region)

# main.tf:33 provider "fake"
fake = tffake.Provider(
    "default",
    region=shared.region,
    account=default_account,
    default_tags={**shared.tags, "Environment": stage},
)

# main.tf:54 data.fake_caller_identity.current: the backend's facts (account), read where used

# main.tf:56 data.fake_lookup.image
# TODO(bdz convert): data.fake_lookup.image: provider lookups are not built yet (06 lookup; build step C9)
#   data "fake_lookup" "image" {
#     name = "base"
#   }

# main.tf:83 locals
prefix = f"{shared.stack}-app"

# main.tf:88 fake_parent.org
# TODO(bdz convert): native target fake:Parent (build step C4); written on the plain path
org = tffake.fake_parent(
    "org",
    name=f"{prefix}-org",
    description=f"account {default_account}",
    opts=ResourceOptions(provider=fake_ops, protect=True),
)

# main.tf:98 fake_tagged.sized
# TODO(bdz convert): native target fake:Tagged (build step C4); written on the plain path
sized = {
    key: tffake.fake_tagged(
        "sized",
        key=_tf.key(key, sizes),
        name=f"{prefix}-{key}",
        size=value,
        mode=cel('name == "x" ? "fast" : "slow"', name=org.name),
    )
    for key, value in sizes.items()
}

# main.tf:105 fake_tagged.replica
# TODO(bdz convert): native target fake:Tagged (build step C4); written on the plain path
replica = [
    tffake.fake_tagged(
        "replica",
        key=str(index),
        name=f"{prefix}-replica-{index}",
        opts=ResourceOptions(ignore_changes=["Labels"]),
    )
    for index in range(replicas)
]

# main.tf:114 fake_single.audit
# TODO(bdz convert): native target fake:Single (build step C4); written on the plain path
audit = tffake.fake_single("audit", name=f"{prefix}-audit") if with_audit else None

# main.tf:119 fake_named.policy
# TODO(bdz convert): native target fake:Named (build step C4); written on the plain path
# TODO(bdz convert): Target: data.terraform_remote_state.network: terraform_remote_state is converted with build step C9 (◆4)
policy = {
    key: tffake.fake_named(
        "policy",
        key=_tf.key(key),
        name=key,
        policy=policy_,
        target=_tf.todo("data.terraform_remote_state.network.outputs.vpc_id"),
    )
    for key in ["arn:aws:iam::aws:policy/ReadOnly", "plain-key"]
}

# main.tf:126 fake_opaque.image
# TODO(bdz convert): native target fake:Opaque (build step C4); written on the plain path
# TODO(bdz convert): Payload: data.fake_lookup.image: provider lookups are not built yet (06 lookup; build step C9)
image = tffake.fake_opaque("image", payload=_tf.todo("data.fake_lookup.image.id"))

# main.tf:130 module "readers"
readers = Team(
    "readers", team="readers", parent_id=org.id, fake_primary=fake, fake_ops=fake_ops
)

# main.tf:140 module "writers"
writers = Team(
    "writers",
    team="writers",
    parent_id=org.id,
    members=["ann", "bob"],
    fake_primary=fake,
    fake_ops=fake_ops,
    opts=ResourceOptions(depends_on=_tf.resources_of(readers)),
)

# main.tf:152 module "labels"
labels = {
    key: Label("labels", key=key, name=key, value_=value)
    for key, value in {"blue": "#0000ff", "red": "#ff0000"}.items()
}

# main.tf:159 fake_member.lead
# TODO(bdz convert): native target fake:Member (build step C4); written on the plain path
lead = {
    key: tffake.fake_member("lead", key=key, group_id=writers.group_id, member_name=key)
    for key in ["ann"]
}

# main.tf:165 output "org_id"
export("org_id", org.id)
# main.tf:169 output "readers_group"
export("readers_group", readers.group_id)
# main.tf:173 output "label-values"
# sensitive in Terraform: an export is a pointer, sensitive where the values it points to are (16)
# export name 'label_values' (Terraform output 'label-values')
export("label_values", {k: l_.value for k, l_ in sorted(labels.items())})
