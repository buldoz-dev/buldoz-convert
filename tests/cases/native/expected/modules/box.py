"""Terraform module modules/box, converted by bdz convert."""

from buldoz import ComponentResource, ResourceOptions
from buldoz.providers import fake


class Box(ComponentResource):
    """Terraform module modules/box, converted by bdz convert."""

    def __init__(
        self, resource_name: str, *, name, opts: ResourceOptions | None = None
    ):
        super().__init__("modules:Box", resource_name, None, opts)

        # modules/box/main.tf:13 shaped_tagged.this
        # modules/box/main.tf:18 shaped_label.own → labels (exclusive: see CONVERSION.md)
        self.this = fake.Tagged(
            "this",
            name=name,
            mode="safe",
            labels=["own"],
            opts=ResourceOptions(parent=self),
        )

        # modules/box/main.tf:23 output "tagged_id"
        self.tagged_id = self.this.id
