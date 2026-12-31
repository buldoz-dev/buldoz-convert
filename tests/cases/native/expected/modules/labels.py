"""Terraform module modules/labels, converted by bdz convert."""

from buldoz import ComponentResource, ResourceOptions


class Labels(ComponentResource):
    """Terraform module modules/labels, converted by bdz convert."""

    def __init__(
        self,
        resource_name: str,
        *,
        tagged_id,
        labels,
        tagged_id_parent=None,
        opts: ResourceOptions | None = None,
    ):
        super().__init__("modules:Labels", resource_name, None, opts)

        # modules/labels/main.tf:17 shaped_label.these
        # folded into the parent given by var.tagged_id (shaped_tagged.main) Labels (exclusive: see CONVERSION.md)
        for index in range(len(labels)):
            tagged_id_parent.add_label(labels[index])
