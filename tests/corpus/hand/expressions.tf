// Expressions: operators, precedence, conditionals, collections.
locals {
  ints     = [0, 1, 42, 1000000, 007]
  floats   = [1.5, 0.25, 1.5e3, 1.5E+3, 2.0e-2, 3.0, 123.456]
  bools    = [true, false, null]
  arith    = 1 + 2 * 3 - 4 / 2 % 3
  parens   = (1 + 2) * 3
  neg      = -1 + 2
  neg_expr = -var.x * 2
  neg_neg  = - -1
  not_not  = !!true
  not_and  = !var.a && var.b
  cmp      = 1 < 2 && 2 <= 3 || 4 > 5 && 6 >= 7
  eq       = var.a == var.b != false
  chain    = var.a || var.b && var.c || var.d
  cond     = var.a ? 1 : 2
  cond_nested = var.a ? var.b ? 1 : 2 : var.c ? 3 : 4
  cond_ops = var.n > 0 ? var.n * 2 : -var.n
  cond_in_tuple = [var.a ? "x" : "y", 2]
  tuple_trailing = [
    1,
    2,
  ]
  tuple_empty = []
  tuple_nested = [[1, 2], [3, [4, 5]], {}]
  object_basic = { a = 1, b = "two" }
  object_multiline = {
    a = 1
    "quoted key" = 2
    (var.dynamic_key) = 3
    colon: 4
    "colon quoted": 5
    true = 6
    null = 7
    nested = { x = [1, { y = 2 }] }
  }
  object_commas = { a = 1, b = 2, }
  object_empty = {}
  long_chain = 1 + 2 + 3 + 4 - 5 - 6
  mod_mix = 10 % 3 * 2
  string_cmp = "a" == "a"
}
