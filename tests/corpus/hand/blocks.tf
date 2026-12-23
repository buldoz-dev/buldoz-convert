terraform {
  required_version = ">= 1.5"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
  backend "s3" {
    bucket = "state"
    key    = "app/terraform.tfstate"
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { Project = "demo" }
  }
}

provider "aws" {
  alias  = "use1"
  region = "us-east-1"
}

variable "name" {
  type        = string
  description = "the name"
  default     = "demo"
  validation {
    condition     = length(var.name) > 0
    error_message = "Name must not be empty."
  }
}

variable "settings" {
  type = object({
    size  = number
    tags  = optional(map(string), {})
    items = list(object({ id = string }))
  })
  sensitive = true
}

resource "aws_s3_bucket" "logs" {
  bucket = "${var.name}-logs"

  lifecycle {
    prevent_destroy = true
    ignore_changes  = [tags, tags_all]
  }
}

resource "aws_security_group" "web" {
  name = "web"

  dynamic "ingress" {
    for_each = var.ports
    iterator = port
    content {
      from_port = port.value
      to_port   = port.value
      protocol  = "tcp"
    }
  }

  timeouts {
    create = "30m"
  }
}

resource "null_resource" "x" {}
resource "null_resource" "one_line" { triggers = { a = 1 } }

resource "aws_instance" "web" {
  count         = var.enabled ? 1 : 0
  ami           = data.aws_ami.ubuntu.id
  instance_type = "t3.micro"
  depends_on    = [aws_s3_bucket.logs]

  provisioner "local-exec" {
    command = "echo ${self.private_ip}"
    when    = destroy
  }

  connection {
    type = "ssh"
    host = self.public_ip
  }
}

data "aws_ami" "ubuntu" {
  most_recent = true
  filter {
    name   = "name"
    values = ["ubuntu/images/*"]
  }
}

module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "5.1.0"
  providers = {
    aws = aws.use1
  }
}

output "bucket" {
  value       = aws_s3_bucket.logs.id
  description = "the bucket"
  sensitive   = false
}

moved {
  from = aws_s3_bucket.old
  to   = aws_s3_bucket.logs
}

import {
  to = aws_s3_bucket.logs
  id = "demo-logs"
}

removed {
  from = aws_s3_bucket.gone
  lifecycle {
    destroy = false
  }
}

check "health" {
  assert {
    condition     = data.aws_ami.ubuntu.id != ""
    error_message = "no AMI"
  }
}

block_identifier_labels label1 label2 {
  x = 1
}

empty_block {
}
