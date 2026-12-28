variable "name" {
  type = string
}

variable "value" {
  type = string
}

# backend facts of the provider the module inherits
data "fake_caller_identity" "me" {}

resource "fake_single" "this" {
  Name  = var.name
  Value = var.value
}

output "value" {
  value = fake_single.this.Value
}

output "account" {
  value = data.fake_caller_identity.me.account
}
