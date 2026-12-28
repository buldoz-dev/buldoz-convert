variable "name" {
  type = string
}

variable "value" {
  type = string
}

resource "fake_single" "this" {
  Name  = var.name
  Value = var.value
}

output "value" {
  value = fake_single.this.Value
}
