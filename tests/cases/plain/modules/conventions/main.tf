# Locals and outputs only: a function returning a dataclass.
variable "project" {
  type = string
}

variable "stage" {
  type = string
}

variable "owner" {
  type    = string
  default = "dev"
}

locals {
  region = "eu-west-3"
  stack  = "${var.project}-${var.stage}"
}

output "region" {
  value = local.region
}

output "stack" {
  value = local.stack
}

output "tags" {
  value = {
    Project = var.project
    Stage   = var.stage
    Owner   = var.owner == "dev" ? "${var.owner}+${var.project}" : var.owner
  }
}
