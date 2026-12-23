# tree-sitter-hcl 1.2.0 gap: an exponent needs a fractional part (1.0e3
# parses, 1e3 does not). hashicorp/hcl accepts both.
locals {
  a = 1e3
  b = 2E-2
}
