"""Terraform module modules/label, converted by bdz convert."""

from buldoz import ComponentResource, ResourceOptions
from buldoz.providers import tffake


class Label(ComponentResource):
    """Terraform module modules/label, converted by bdz convert."""

    def __init__(
        self,
        resource_name: str,
        *,
        name,
        value_,
        key: str | None = None,
        opts: ResourceOptions | None = None,
    ):
        super().__init__("modules:Label", resource_name, None, opts, key=key)

        # modules/label/main.tf:10 data.fake_caller_identity.me: the backend's facts (account), read where used

        # modules/label/main.tf:12 fake_single.this
        # TODO(bdz convert): native target fake:Single (build step C4); written on the plain path
        self.this = tffake.fake_single(
            "this", name=name, value=value_, opts=ResourceOptions(parent=self)
        )

        # modules/label/main.tf:17 output "value"
        self.value = self.this.value
        # modules/label/main.tf:21 output "account"
        self.account = self.provider_for("tffake").config["account"]
