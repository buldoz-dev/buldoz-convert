"""Terraform module modules/team, converted by bdz convert."""

from buldoz import ComponentResource, ResourceOptions
from buldoz.providers import tffake

import _tf
from modules.label import Label


class Team(ComponentResource):
    """Terraform module modules/team, converted by bdz convert."""

    def __init__(
        self,
        resource_name: str,
        *,
        team,
        parent_id,
        members=None,
        size="2",
        fake_primary,
        fake_ops,
        opts: ResourceOptions | None = None,
    ):
        super().__init__("modules:Team", resource_name, None, opts)
        if members is None:
            members = []

        # modules/team/main.tf:28 data.fake_caller_identity.ops: the backend's facts (account), read where used

        # modules/team/main.tf:32 fake_parent.group
        # TODO(bdz convert): native target fake:Parent (build step C4); written on the plain path
        self.group = tffake.fake_parent(
            "group",
            name=f"team-{team}",
            description=f"managed from {fake_ops.config['account']}",
            opts=ResourceOptions(parent=self, provider=fake_primary),
        )

        # modules/team/main.tf:38 fake_member.member
        # TODO(bdz convert): native target fake:Member (build step C4); written on the plain path
        self.member = [
            tffake.fake_member(
                "member",
                key=str(index),
                group_id=self.group.id,
                member_name=members[index],
                opts=ResourceOptions(parent=self, provider=fake_ops),
            )
            for index in range(len(members))
        ]

        # modules/team/main.tf:45 fake_slow.quota
        # TODO(bdz convert): native target fake:Slow (build step C4); written on the plain path
        self.quota = tffake.fake_slow(
            "quota",
            name=f"{team}-quota",
            capacity=_tf.tonumber(size),
            opts=ResourceOptions(parent=self),
        )

        # modules/team/main.tf:50 module "badge"
        self.badge = Label(
            "badge",
            name=f"{team}-badge",
            value_=parent_id,
            opts=ResourceOptions(parent=self, providers=[self.provider_for("tffake")]),
        )

        # modules/team/main.tf:59 output "group_id"
        self.group_id = self.group.id
        # modules/team/main.tf:63 output "member_names"
        self.member_names = [s.member_name for s in self.member]
