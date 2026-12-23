/* Function calls and for expressions. */
locals {
  call0    = timestamp()
  call1    = upper("x")
  call2    = join(",", ["a", "b"])
  expand   = concat(var.lists...)
  expand2  = max(1, var.nums...)
  nested   = lower(trimspace(format("%s-%d", var.name, 3)))
  multiline_call = merge(
    var.a,
    {
      b = 1
    },
  )
  provider_fn = provider::aws::arn_parse(var.arn)
  provider_fn2 = provider::assert::true(var.x == 1)
  for_tuple   = [for s in var.list : upper(s)]
  for_tuple_kv = [for i, s in var.list : "${i}:${s}"]
  for_cond    = [for s in var.list : s if s != ""]
  for_object  = { for k, v in var.map : k => upper(v) }
  for_object_v = { for s in var.list : s.name => s }
  for_group   = { for s in var.list : s.kind => s.name... }
  for_group_cond = { for s in var.list : s.kind => s... if s.enabled }
  for_nested  = [for a in var.x : [for b in a : b * 2]]
  for_multiline = {
    for k, v in var.map :
    k => v
    if v != null
  }
  try_can     = try(var.obj.maybe, can(regex("x", var.s)), null)
}
