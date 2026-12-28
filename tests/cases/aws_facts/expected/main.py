"""Converted from Terraform by bdz convert (source: tests/cases/aws_facts; see tf-address-map.json)."""

from buldoz import Config
from buldoz.providers import tfaws

import _tf

config = Config()

# the account of provider aws, filled by bdz import terraform
default_account = config.require("default_account")

# main.tf:15 provider "aws"
aws = tfaws.Provider("default", region="eu-west-1", account=default_account)

# the account of provider aws.audit, filled by bdz import terraform
audit_account = config.require("audit_account")

# main.tf:19 provider "aws" (alias audit)
aws_audit = tfaws.Provider("audit", region="eu-west-1", account=audit_account)

# main.tf:24 data.aws_caller_identity.current: the backend's facts (account_id), read where used

# main.tf:26 data.aws_caller_identity.audit: the backend's facts (account_id), read where used

# main.tf:30 data.aws_iam_policy_document.trust
trust = {
    "Version": "2012-10-17",
    "Statement": [
        {
            "Sid": "",
            "Effect": "Allow",
            "Action": "sts:AssumeRole",
            "Principal": {"AWS": f"arn:aws:iam::{audit_account}:root"},
        },
        {
            "Sid": "",
            "Effect": "Allow",
            "Action": "sts:TagSession",
            "Resource": f"arn:aws:iam::{default_account}:role/*",
        },
    ],
}

# main.tf:47 aws_iam_role.auditor
# TODO(bdz convert): description: data.aws_caller_identity.current.arn: no backend fact
auditor = tfaws.aws_iam_role(
    "auditor",
    name="auditor",
    assume_role_policy=_tf.policy_json(trust, empty_sid=True),
    description=_tf.todo('"created by ${data.aws_caller_identity.current.arn}"'),
)
