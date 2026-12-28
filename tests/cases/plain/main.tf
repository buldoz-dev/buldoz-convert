# A configuration of the fake's plain twin exercising build steps C3 and C6
# (tests/test_program.py): providers with aliases and assume_role, a
# conventions module, a local module called several times with provider
# passing, for_each over known maps and sets, count, an on/off toggle,
# terraform_remote_state, backend facts, a lookup, variables and outputs.
terraform {
  required_providers {
    fake = {
      source  = "buldoz/fake"
      version = "2026.12.0"
    }
  }

  backend "s3" {
    bucket = "example-state"
    key    = "plain/app"
    region = "eu-west-3"
  }
}

module "_shared" {
  source  = "./modules/conventions"
  project = "shop"
  stage   = var.stage
}

provider "fake" {
  alias   = "ops"
  account = "000000000002"
  region  = module._shared.region
}

provider "fake" {
  region = module._shared.region

  assume_role {
    role_arn     = "arn:aws:iam::${fake_parent.org.Id}:role/Admin"
    session_name = "bdz-test"
  }

  default_tags {
    tags = merge(module._shared.tags, { Environment = var.stage })
  }
}

data "terraform_remote_state" "network" {
  backend = "s3"
  config = {
    bucket = "example-state"
    key    = "plain/network"
  }
}

data "fake_caller_identity" "current" {}

data "fake_lookup" "image" {
  name = "base"
}

variable "stage" {
  type    = string
  default = "dev"
}

variable "replicas" {
  type    = number
  default = 2
}

variable "sizes" {
  type = map(number)
  default = {
    small = 1
    large = 3
  }
}

variable "with_audit" {
  type    = bool
  default = false
}

locals {
  prefix = "${module._shared.stack}-app"
  policy = jsonencode({ Version = "2012-10-17", Statement = [] })
}

resource "fake_parent" "org" {
  provider    = fake.ops
  Name        = "${local.prefix}-org"
  Description = "account ${data.fake_caller_identity.current.account}"

  lifecycle {
    prevent_destroy = true
  }
}

resource "fake_tagged" "sized" {
  for_each = var.sizes
  Name     = "${local.prefix}-${each.key}"
  Size     = each.value
  Mode     = fake_parent.org.Name == "x" ? "fast" : "slow"
}

resource "fake_tagged" "replica" {
  count = var.replicas
  Name  = format("%s-replica-%d", local.prefix, count.index)

  lifecycle {
    ignore_changes = [Labels]
  }
}

resource "fake_single" "audit" {
  count = var.with_audit ? 1 : 0
  Name  = "${local.prefix}-audit"
}

resource "fake_named" "policy" {
  for_each = toset(["arn:aws:iam::aws:policy/ReadOnly", "plain-key"])
  Name     = each.key
  Policy   = local.policy
  Target   = data.terraform_remote_state.network.outputs.vpc_id
}

resource "fake_opaque" "image" {
  Payload = data.fake_lookup.image.id
}

module "readers" {
  source = "./modules/team"
  providers = {
    fake.primary = fake
    fake.ops     = fake.ops
  }
  team      = "readers"
  parent_id = fake_parent.org.Id
}

module "writers" {
  source = "./modules/team"
  providers = {
    fake.primary = fake
    fake.ops     = fake.ops
  }
  team       = "writers"
  parent_id  = fake_parent.org.Id
  members    = ["ann", "bob"]
  depends_on = [module.readers]
}

module "labels" {
  source   = "./modules/label"
  for_each = { blue = "#0000ff", red = "#ff0000" }
  name     = each.key
  value    = each.value
}

resource "fake_member" "lead" {
  for_each   = toset(["ann"])
  GroupId    = module.writers.group_id
  MemberName = each.key
}

output "org_id" {
  value = fake_parent.org.Id
}

output "readers_group" {
  value = module.readers.group_id
}

output "label-values" {
  value     = { for k, l in module.labels : k => l.value }
  sensitive = true
}
