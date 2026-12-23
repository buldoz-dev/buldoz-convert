# Conditional chains (tree-sitter-hcl parses them left-associative: the
# converter rotates them back) and the conditional's precedence.
locals {
  chain2   = var.a ? 1 : var.b ? 2 : 3
  chain3   = var.a ? 1 : var.b ? 2 : var.c ? 3 : 4
  chain_ops = var.n == 1 ? "one" : var.n == 2 ? "two" : "many"
  true_nested = var.a ? var.b ? 1 : 2 : 3
  both_nested = var.a ? var.b ? 1 : 2 : var.c ? 3 : 4
  paren_cond = (var.a ? var.b : var.c) ? 1 : 2
  paren_false = var.a ? 1 : (var.b ? 2 : 3)
  or_cond  = var.a || var.b ? 1 : 2
  sum_cond = 1 + var.x > 2 ? var.y + 1 : var.z - 1
  not_cond = !var.a ? 1 : 2
  call_cond = length(var.l) > 0 ? var.l[0] : null
  in_call  = coalesce(var.a ? "x" : null, "y")
  in_object = { k = var.a ? 1 : var.b ? 2 : 3 }
  in_template = "${var.a ? "x" : var.b ? "y" : "z"}"
  multiline = (
    var.a
    ? 1
    : var.b
    ? 2
    : 3
  )
}
