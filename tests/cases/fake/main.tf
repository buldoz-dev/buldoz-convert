# A configuration of the fake's plain twin (buldoz/fake): the converter's
# report snapshot (tests/test_report.py) runs on it with the fake bundle.
terraform {
  required_providers {
    fake = {
      source  = "buldoz/fake"
      version = "2026.12.0"
    }
  }
}

provider "fake" {
  account = "123456789012"
  region  = "eu-west-3"
}

variable "stage" {
  type = string
}

variable "replicas" {
  type    = number
  default = 1
}

variable "ports" {
  type    = set(string)
  default = ["80", "443"]
}

variable "api_token" {
  type      = string
  sensitive = true
}

variable "owner" {
  type = string
}

locals {
  prefix = "app-${var.stage}"
  tags   = merge({ Stage = var.stage }, { Owner = var.owner })
  policy = jsonencode({ Version = "2012-10-17", Statement = [] })
}

data "fake_caller_identity" "current" {}

resource "fake_parent" "main" {
  Name        = "${local.prefix}-parent"
  Description = format("parent of %s in %s", local.prefix, data.fake_caller_identity.current.account)
  Tags        = local.tags
}

resource "fake_tagged" "web" {
  count = var.replicas
  Name  = "${local.prefix}-web-${count.index}"
  Mode  = upper(var.stage) == "PROD" ? "fast" : "slow"
  Tags  = local.tags
}

resource "fake_tagged" "optional" {
  count = var.stage == "prod" ? 1 : 0
  Name  = "${local.prefix}-optional"
}

resource "fake_named" "by_port" {
  for_each = var.ports
  Name     = "${local.prefix}-${each.key}"
  Policy   = local.policy
  Target   = fake_parent.main.Id
  Unknown  = "not an attribute of fake_named"
}

resource "fake_member" "owner" {
  GroupId    = fake_parent.main.Id
  MemberName = lower(var.owner)
}

resource "fake_secretive" "token" {
  Owner    = var.owner
  Password = var.api_token
}

module "rules" {
  source    = "./modules/rules"
  parent_id = fake_parent.main.Id
  ports     = [for p in var.ports : tonumber(p)]
}

module "registry_vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "5.1.0"
}

resource "random_id" "suffix" {
  byte_length = 4
}

output "parent_id" {
  value = fake_parent.main.Id
}

output "web_names" {
  value = fake_tagged.web[*].Name
}
