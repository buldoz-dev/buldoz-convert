"""Terraform module modules/access, converted by bdz convert."""

from buldoz import ComponentResource, ResourceOptions
from buldoz.providers import tffake

import _tf


class Access(ComponentResource):
    """Terraform module modules/access, converted by bdz convert."""

    def __init__(
        self,
        resource_name: str,
        *,
        name,
        account,
        require_mfa=False,
        opts: ResourceOptions | None = None,
    ):
        super().__init__("modules:Access", resource_name, None, opts)

        # modules/access/main.tf:17 data.aws_iam_policy_document.trust
        trust = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": ["sts:TagSession", "sts:AssumeRole"],
                    "Principal": {
                        "AWS": f"arn:aws:iam::{account}:root",
                        "Service": ["lambda.amazonaws.com", "ec2.amazonaws.com"],
                    },
                    "Condition": {
                        "StringEquals": {"sts:ExternalId": name},
                        "StringLike": {"aws:PrincipalTag/team": ["b*", "a*"]},
                        **(
                            {"Bool": {"aws:MultiFactorAuthPresent": "true"}}
                            if require_mfa
                            else {}
                        ),
                    },
                },
            ],
        }

        # modules/access/main.tf:54 fake_named.role
        # TODO(bdz convert): native target fake:Named (build step C4); written on the plain path
        self.role = tffake.fake_named(
            "role",
            name=name,
            policy=_tf.policy_json(trust),
            opts=ResourceOptions(parent=self),
        )

        # modules/access/main.tf:59 output "trust"
        self.trust = _tf.policy_json(trust)
