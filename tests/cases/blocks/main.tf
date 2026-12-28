# Nested blocks on the plain path (tests/test_program.py): a list block, a
# single block, a dynamic block, timeouts and lifecycle, an argument the
# provider's schema lacks; the shapes come from schema.json, a recorded
# schema of a made-up provider.
terraform {
  required_providers {
    demo = {
      source  = "example/demo"
      version = "1.0.0"
    }
  }
}

provider "demo" {
  region = "eu-west-3"
}

variable "ports" {
  type    = list(number)
  default = [80, 443]
}

variable "extra" {
  type    = set(string)
  default = ["b", "a"]
}

resource "demo_thing" "web" {
  name = "web"
  size = "3"
  tags = { Team = "web" }

  rule {
    port = 22
    cidr = "10.0.0.0/8"
  }

  dynamic "rule" {
    for_each = var.ports
    iterator = p
    content {
      port = p.value
    }
  }

  settings {
    enabled = true
  }

  not_in_schema = "dropped"

  timeouts {
    create = "30m"
  }

  lifecycle {
    create_before_destroy = false
    ignore_changes        = [tags]
  }
}

resource "demo_thing" "copy" {
  for_each   = var.extra
  name       = "${demo_thing.web.name}-${each.key}"
  size       = length(demo_thing.web.rule)
  depends_on = [demo_thing.web]
}

import {
  to = demo_thing.web
  id = "web-1"
}

moved {
  from = demo_thing.old
  to   = demo_thing.web
}

removed {
  from = demo_thing.gone
  lifecycle {
    destroy = false
  }
}
