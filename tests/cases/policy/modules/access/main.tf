# A role-like resource whose trust policy reads the module's variables: a
# principal from a value of the program, condition blocks grouped by test
# and variable, and a dynamic condition toggled by a variable.
variable "name" {
  type = string
}

variable "account" {
  type = string
}

variable "require_mfa" {
  type    = bool
  default = false
}

data "aws_iam_policy_document" "trust" {
  statement {
    actions = ["sts:TagSession", "sts:AssumeRole"]

    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${var.account}:root"]
    }

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com", "ec2.amazonaws.com"]
    }

    condition {
      test     = "StringLike"
      variable = "aws:PrincipalTag/team"
      values   = ["b*", "a*"]
    }

    condition {
      test     = "StringEquals"
      variable = "sts:ExternalId"
      values   = [var.name]
    }

    dynamic "condition" {
      for_each = var.require_mfa ? [1] : []
      content {
        test     = "Bool"
        variable = "aws:MultiFactorAuthPresent"
        values   = ["true"]
      }
    }
  }
}

resource "fake_named" "role" {
  Name   = var.name
  Policy = data.aws_iam_policy_document.trust.json
}

output "trust" {
  value = data.aws_iam_policy_document.trust.json
}
