terraform {
  required_providers {
    shaped = {
      source = "example/shaped"
    }
  }
}

variable "tagged_id" {
  type = string
}

variable "labels" {
  type = list(string)
}

resource "shaped_label" "these" {
  count  = length(var.labels)
  tagged = var.tagged_id
  label  = var.labels[count.index]
}
