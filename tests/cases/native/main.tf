# A configuration of a Terraform-shaped twin of the fake (example/shaped):
# its types carry Terraform's spelling and quirks (snake_case names, JSON
# strings, name_prefix, units, enum spellings, attachment resources), and
# the test's own tfmap (tfmap/) maps them onto the fake's native types.
# tests/test_program.py converts it, synthesizes the program and checks the
# address map.
terraform {
  required_providers {
    shaped = {
      source  = "example/shaped"
      version = "1.0.0"
    }
  }
}

provider "shaped" {
  account = "000000000007"
  region  = "eu-west-3"
}

provider "shaped" {
  alias   = "ops"
  account = "000000000008"
  region  = "us-east-1"
}

variable "stage" {
  type    = string
  default = "dev"
}

variable "sizes" {
  type    = map(number)
  default = { small = 1, large = 4 }
}

data "shaped_caller" "me" {}

resource "shaped_parent" "org" {
  name        = "org-${var.stage}"
  description = "owned by ${data.shaped_caller.me.account_id}"
}

resource "shaped_tagged" "main" {
  name    = "main-${var.stage}"
  retention_days = 2
  mode    = "FAST"
  tags    = { Stage = var.stage }
}

resource "shaped_tagged" "sized" {
  for_each = var.sizes
  name     = "sized-${each.key}"
  retention_days = each.value
  mode     = var.stage == "prod" ? "FAST" : "SAFE"
}

# folded into the parent's constructor: same module, items known
resource "shaped_label" "main" {
  for_each = toset(["blue", "green"])
  tagged   = shaped_tagged.main.id
  label    = each.key
}

# folded with add_label calls: the parent is a for_each instance
resource "shaped_label" "sized" {
  for_each = var.sizes
  tagged   = shaped_tagged.sized[each.key].id
  label    = "size-${each.key}"
}

# the parent is not in the program: the plain type
resource "shaped_label" "orphan" {
  tagged = "tagged-outside"
  label  = "orphan"
}

resource "shaped_named" "doc" {
  provider      = shaped.ops
  name          = "doc-${var.stage}"
  policy        = jsonencode({ Version = "2012-10-17", Statement = [] })
  target        = shaped_tagged.main.endpoint
  tags          = { Stage = var.stage }
  force_destroy = true

  lifecycle {
    ignore_changes = [tags]
  }
}

import {
  to = shaped_named.doc
  id = "doc-dev"
}

data "shaped_policy_document" "read" {
  statement {
    actions   = ["fake:Read"]
    resources = [shaped_tagged.main.arn]
  }
}

resource "shaped_named" "generated" {
  name_prefix = "gen-"
  policy      = data.shaped_policy_document.read.json
  legacy_mode = "classic"
}

resource "shaped_named" "literal" {
  name   = "literal"
  policy = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
}

resource "shaped_rule" "http" {
  parent_id = shaped_parent.org.id
  port      = "8080"
  cidr      = "10.0.0.0/16"
}

# a type the tfmap keeps on the plain path
resource "shaped_note" "readme" {
  provider = shaped.ops
  text     = "kept plain: ${shaped_named.doc.arn}"
}

module "box" {
  source = "./modules/box"
  name   = "box-${var.stage}"
}

# folded through a module output: box.this.add_label(...)
resource "shaped_label" "box" {
  tagged = module.box.tagged_id
  label  = "boxed"
}

# folded through a module variable: the module takes the parent
module "labels" {
  source    = "./modules/labels"
  tagged_id = shaped_tagged.main.id
  labels    = ["red", "amber"]
}

output "doc_arn" {
  value = shaped_named.doc.arn
}

output "main_id" {
  value = shaped_tagged.main.id
}
