# hashicorp/aws's caller identity and policy document without an aws tfmap
# (the converter's defaults until the aws bundle carries them, build step
# C5): account_id is the backend's account, arn is not a backend fact (a
# TODO); the lock file pins a provider before 5.0, which writes "Sid": "".
# Printed only: the program declares a tfaws backend (tests/test_program.py).
terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 4.0"
    }
  }
}

provider "aws" {
  region = "eu-west-1"
}

provider "aws" {
  alias  = "audit"
  region = "eu-west-1"
}

data "aws_caller_identity" "current" {}

data "aws_caller_identity" "audit" {
  provider = aws.audit
}

data "aws_iam_policy_document" "trust" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${data.aws_caller_identity.audit.account_id}:root"]
    }
  }

  statement {
    sid       = ""
    actions   = ["sts:TagSession"]
    resources = ["arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/*"]
  }
}

resource "aws_iam_role" "auditor" {
  name               = "auditor"
  assume_role_policy = data.aws_iam_policy_document.trust.json
  description        = "created by ${data.aws_caller_identity.current.arn}"
}
