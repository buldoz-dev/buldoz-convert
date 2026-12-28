"""Converted from Terraform by bdz convert (source: tests/cases/policy; see tf-address-map.json)."""

from buldoz import Config, export
from buldoz.providers import tffake

import _tf
from modules.access import Access

config = Config()

# main.tf:22 variable "reader_arns"
reader_arns = config.get_object(
    "reader_arns",
    ["arn:aws:iam::000000000003:role/b", "arn:aws:iam::000000000003:role/a"],
)

# main.tf:27 variable "buckets"
buckets = _tf.toset(config.get_object("buckets", ["assets", "logs"]))

# main.tf:32 data.fake_caller_identity.current: the backend's facts (account), read where used

# main.tf:34 fake_parent.org
# TODO(bdz convert): native target fake:Parent (build step C4); written on the plain path
org = tffake.fake_parent(
    "org", name="org", description=f"account {Config('tffake').require('account')}"
)

# main.tf:39 data.aws_iam_policy_document.base
base = {
    "Version": "2012-10-17",
    "Statement": [
        {
            "Sid": "Read",
            "Effect": "Allow",
            "Action": ["s3:ListBucket", "s3:GetObject"],
            "Resource": [
                "arn:aws:s3:::example/${aws:username}/*",
                "arn:aws:s3:::example",
            ],
        },
        {
            "Sid": "Replaced",
            "Effect": "Deny",
            "Action": "s3:DeleteObject",
            "Resource": "*",
        },
    ],
}

# main.tf:54 data.aws_iam_policy_document.merged
merged = _tf.policy_merge(
    [base],
    {
        "Version": "2012-10-17",
        "Id": "merged",
        "Statement": [
            {
                "Effect": "Allow",
                "NotAction": "iam:*",
                "NotResource": org.id,
                "NotPrincipal": "*",
            },
        ],
    },
    [
        {
            "Statement": [
                {
                    "Action": "s3:PutObject",
                    "Effect": "Allow",
                    "Resource": "*",
                    "Sid": "Replaced",
                },
            ],
        },
    ],
)

# main.tf:70 data.aws_iam_policy_document.readers
readers = {
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Action": "sqs:SendMessage",
            "Resource": _tf.policy_values(reader_arns, variables=True),
            "Principal": _tf.policy_principals(
                [
                    {"type": "AWS", "identifiers": [principals_value]}
                    for principals_key, principals_value in _tf.items(
                        _tf.toset(reader_arns)
                    )
                ],
            ),
        },
        *[
            {
                "Sid": f"Bucket{_tf.title(bucket_value)}",
                "Effect": "Allow",
                "Action": ["s3:PutObject", "s3:GetObject"],
                "Resource": f"arn:aws:s3:::{bucket_value}/*",
            }
            for bucket_key, bucket_value in _tf.items(buckets)
        ],
    ],
}

# main.tf:95 data.aws_iam_policy_document.per_bucket
per_bucket = {
    key: {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": "s3:GetObject",
                "Resource": f"arn:aws:s3:::{key}/*",
            },
        ],
    }
    for key in buckets
}

# main.tf:105 data.aws_iam_policy_document.later
# TODO(bdz convert): data.aws_iam_policy_document.later: source_policy_documents: a document known only at apply
#   data "aws_iam_policy_document" "later" {
#     source_policy_documents = [fake_parent.org.Description]
#   }

# main.tf:109 fake_named.merged
# TODO(bdz convert): native target fake:Named (build step C4); written on the plain path
merged_ = tffake.fake_named(
    "merged", name="merged", policy=_tf.policy_json(merged, minified=True)
)

# main.tf:114 fake_named.readers
# TODO(bdz convert): native target fake:Named (build step C4); written on the plain path
readers_ = tffake.fake_named("readers", name="readers", policy=_tf.policy_json(readers))

# main.tf:119 fake_named.bucket
# TODO(bdz convert): native target fake:Named (build step C4); written on the plain path
bucket = {
    key: tffake.fake_named(
        "bucket",
        key=_tf.key(key, buckets),
        name=key,
        policy=_tf.policy_json(per_bucket[key]),
    )
    for key in buckets
}

# main.tf:125 module "admin"
admin = Access(
    "admin", name="admin", account=Config("tffake").require("account"), require_mfa=True
)

# main.tf:132 module "reader"
reader = Access("reader", name="reader", account=Config("tffake").require("account"))

# main.tf:138 output "trust"
export("trust", admin.trust)
