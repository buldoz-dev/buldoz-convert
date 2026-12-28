# aws_iam_policy_document (tests/test_program.py): written as the document
# itself by the data source's rules (sets sorted in reverse, one element a
# string, principals and conditions grouped, &{…} policy variables), with
# values of the program, a toggled and a looping dynamic block, source and
# override documents, for_each, a module, and references to json and
# minified_json from the fake's resources. No AWS resource: the policy
# documents need no provider.
terraform {
  required_providers {
    fake = {
      source  = "buldoz/fake"
      version = "2026.12.0"
    }
  }
}

provider "fake" {
  account = "000000000002"
  region  = "eu-west-3"
}

variable "reader_arns" {
  type    = list(string)
  default = ["arn:aws:iam::000000000003:role/b", "arn:aws:iam::000000000003:role/a"]
}

variable "buckets" {
  type    = set(string)
  default = ["logs", "assets"]
}

data "fake_caller_identity" "current" {}

resource "fake_parent" "org" {
  Name        = "org"
  Description = "account ${data.fake_caller_identity.current.account}"
}

data "aws_iam_policy_document" "base" {
  statement {
    sid       = "Read"
    actions   = ["s3:ListBucket", "s3:GetObject", "s3:GetObject"]
    resources = ["arn:aws:s3:::example/&{aws:username}/*", "arn:aws:s3:::example"]
  }

  statement {
    sid       = "Replaced"
    effect    = "Deny"
    actions   = ["s3:DeleteObject"]
    resources = ["*"]
  }
}

data "aws_iam_policy_document" "merged" {
  source_policy_documents   = [data.aws_iam_policy_document.base.json]
  override_policy_documents = [jsonencode({ Statement = [{ Sid = "Replaced", Effect = "Allow", Action = "s3:PutObject", Resource = "*" }] })]
  policy_id                 = "merged"

  statement {
    not_actions   = ["iam:*"]
    not_resources = [fake_parent.org.Id]

    not_principals {
      type        = "*"
      identifiers = ["*"]
    }
  }
}

data "aws_iam_policy_document" "readers" {
  statement {
    actions   = ["sqs:SendMessage"]
    resources = var.reader_arns

    dynamic "principals" {
      for_each = toset(var.reader_arns)
      content {
        type        = "AWS"
        identifiers = [principals.value]
      }
    }
  }

  dynamic "statement" {
    for_each = var.buckets
    iterator = bucket
    content {
      sid       = "Bucket${title(bucket.value)}"
      actions   = ["s3:PutObject", "s3:GetObject"]
      resources = ["arn:aws:s3:::${bucket.value}/*"]
    }
  }
}

data "aws_iam_policy_document" "per_bucket" {
  for_each = var.buckets

  statement {
    actions   = ["s3:GetObject"]
    resources = ["arn:aws:s3:::${each.key}/*"]
  }
}

# a document known only at apply: not converted (its references stay TODOs)
data "aws_iam_policy_document" "later" {
  source_policy_documents = [fake_parent.org.Description]
}

resource "fake_named" "merged" {
  Name   = "merged"
  Policy = data.aws_iam_policy_document.merged.minified_json
}

resource "fake_named" "readers" {
  Name   = "readers"
  Policy = data.aws_iam_policy_document.readers.json
}

resource "fake_named" "bucket" {
  for_each = var.buckets
  Name     = each.key
  Policy   = data.aws_iam_policy_document.per_bucket[each.key].json
}

module "admin" {
  source      = "./modules/access"
  name        = "admin"
  account     = data.fake_caller_identity.current.account
  require_mfa = true
}

module "reader" {
  source  = "./modules/access"
  name    = "reader"
  account = data.fake_caller_identity.current.account
}

output "trust" {
  value = module.admin.trust
}
