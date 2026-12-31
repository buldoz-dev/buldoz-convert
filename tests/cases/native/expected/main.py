"""Converted from Terraform by bdz convert (source: tests/cases/native; see tf-address-map.json)."""

from buldoz import Adopt, Config, ResourceOptions, export
from buldoz.providers import fake, tfshaped

import _tf
from modules.box import Box
from modules.labels import Labels

config = Config()

# main.tf:27 variable "stage"
stage = config.get("stage", "dev")

# main.tf:32 variable "sizes"
sizes = config.get_object("sizes", {"small": 1, "large": 4})

# main.tf:21 provider "shaped" (alias ops)
shaped_ops = fake.Provider("ops", account="000000000008", region="us-east-1")
# the same configuration for the plain types (tfshaped)
shaped_ops_plain = tfshaped.Provider("ops", account="000000000008", region="us-east-1")

# main.tf:37 data.shaped_caller.me: the backend's facts (account_id), read where used

# main.tf:39 shaped_parent.org
org = fake.Parent(
    "org",
    name=f"org-{stage}",
    description=f"owned by {Config('fake').require('account')}",
)

# main.tf:44 shaped_tagged.main
# main.tf:59 shaped_label.main → labels (exclusive: see CONVERSION.md)
main = fake.Tagged(
    "main",
    name=f"main-{stage}",
    size=48,
    mode="fast",
    tags={"Stage": stage},
    labels=["blue", "green"],
)

# main.tf:51 shaped_tagged.sized
sized = {
    key: fake.Tagged(
        "sized",
        key=_tf.key(key, sizes),
        name=f"sized-{key}",
        size=value * 24,
        mode="fast" if stage == "prod" else "safe",
    )
    for key, value in sizes.items()
}

# main.tf:66 shaped_label.sized
# folded into shaped_tagged.sized Labels (exclusive: see CONVERSION.md)
for key in sizes:
    sized[key].add_label(f"size-{key}")

# main.tf:73 shaped_label.orphan
# plain type: parent not in the program
orphan = tfshaped.shaped_label("orphan", tagged="tagged-outside", label="orphan")

# main.tf:78 shaped_named.doc
# force_destroy = true: dropped (Terraform behaviour only (synthetic))
doc = fake.Named(
    "doc",
    name=f"doc-{stage}",
    policy={"Version": "2012-10-17", "Statement": []},
    target=main.endpoint,
    tags={"Stage": stage},
    opts=ResourceOptions(
        provider=shaped_ops, ignore_changes=["tags"], import_=Adopt("doc-dev")
    ),
)

# main.tf:96 data.shaped_policy_document.read
read = {
    "Version": "2012-10-17",
    "Statement": [{"Effect": "Allow", "Action": "fake:Read", "Resource": main.arn}],
}

# main.tf:103 shaped_named.generated
# name_prefix = "gen-": autonamed (Buldoz's prefix is the logical name, 12 § A5)
# TODO(bdz convert): legacy_mode = "classic": cloud state fake:Named does not serve yet (state_only)
generated = fake.Named("generated", policy=read)

# main.tf:109 shaped_named.literal
literal = fake.Named(
    "literal", name="literal", policy={"Version": "2012-10-17", "Statement": []}
)

# main.tf:114 shaped_rule.http
http = fake.Rule("http", parent_id=org.id, port=8080, cidr="10.0.0.0/16")

# main.tf:121 shaped_note.readme
# plain type: no native type (synthetic)
readme = tfshaped.shaped_note(
    "readme",
    text=f"kept plain: {doc.arn}",
    opts=ResourceOptions(provider=shaped_ops_plain),
)

# main.tf:126 module "box"
box_ = Box("box", name=f"box-{stage}")

# main.tf:132 shaped_label.box
# folded into module.box.shaped_tagged.this Labels (exclusive: see CONVERSION.md)
box_.this.add_label("boxed")

# main.tf:138 module "labels"
labels = Labels(
    "labels", tagged_id=main.id, labels=["red", "amber"], tagged_id_parent=main
)

# main.tf:144 output "doc_arn"
export("doc_arn", doc.arn)
# main.tf:148 output "main_id"
export("main_id", main.id)
