"""Terraform module modules/label, converted by bdz convert."""

from buldoz import ComponentResource, ResourceOptions
from buldoz.providers import tffake

import _tf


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
        _tf.declare(self, "modules:Label", resource_name, key, opts)

        # modules/label/main.tf:9 fake_single.this
        # TODO(bdz convert): native target fake:Single (build step C4); written on the plain path
        self.this = tffake.fake_single(
            "this", name=name, value=value_, opts=ResourceOptions(parent=self)
        )

        # modules/label/main.tf:14 output "value"
        self.value = self.this.value
