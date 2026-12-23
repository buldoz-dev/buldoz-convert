terraform {
  required_providers {
    fake = {
      source = "buldoz/fake"
    }
  }
}

variable "parent_id" {
  type = string
}

variable "ports" {
  type = list(number)
}

resource "fake_rule" "port" {
  count    = length(var.ports)
  ParentId = var.parent_id
  Port     = var.ports[count.index]
  Cidr     = cidrsubnet("10.0.0.0/16", 8, count.index)
}

output "rule_ids" {
  value = fake_rule.port[*].RuleId
}
