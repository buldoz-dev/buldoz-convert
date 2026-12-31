terraform {
  required_providers {
    shaped = {
      source = "example/shaped"
    }
  }
}

variable "name" {
  type = string
}

resource "shaped_tagged" "this" {
  name = var.name
  mode = "SAFE"
}

resource "shaped_label" "own" {
  tagged = shaped_tagged.this.id
  label  = "own"
}

output "tagged_id" {
  value = shaped_tagged.this.id
}
