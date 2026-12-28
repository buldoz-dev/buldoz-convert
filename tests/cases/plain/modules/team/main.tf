terraform {
  required_providers {
    fake = {
      source                = "buldoz/fake"
      configuration_aliases = [fake.primary, fake.ops]
    }
  }
}

variable "team" {
  type = string
}

variable "parent_id" {
  type = string
}

variable "members" {
  type    = list(string)
  default = []
}

variable "size" {
  type    = string
  default = "2"
}

data "fake_caller_identity" "ops" {
  provider = fake.ops
}

resource "fake_parent" "group" {
  provider    = fake.primary
  Name        = "team-${var.team}"
  Description = "managed from ${data.fake_caller_identity.ops.account}"
}

resource "fake_member" "member" {
  provider   = fake.ops
  count      = length(var.members)
  GroupId    = fake_parent.group.Id
  MemberName = var.members[count.index]
}

resource "fake_slow" "quota" {
  Name     = "${var.team}-quota"
  Capacity = var.size
}

module "badge" {
  source = "../label"
  providers = {
    fake = fake
  }
  name   = "${var.team}-badge"
  value  = var.parent_id
}

output "group_id" {
  value = fake_parent.group.Id
}

output "member_names" {
  value = fake_member.member[*].MemberName
}
