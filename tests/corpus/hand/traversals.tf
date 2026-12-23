# Traversals, indexes, splats, legacy forms.
locals {
  root       = var.name
  attr       = aws_s3_bucket.logs.arn
  deep       = module.vpc.subnets.private.ids
  idx_num    = aws_subnet.private[0].id
  idx_str    = var.map["key"]
  idx_var    = var.map[var.key]
  idx_expr   = var.list[length(var.list) - 1]
  idx_neg    = var.list[-1]
  idx_after  = var.list[var.i].name
  idx_chain  = var.matrix[0][1]
  legacy     = aws_subnet.private.0.id
  legacy_big = var.list.12
  full_splat = aws_subnet.private[*].id
  full_deep  = var.things[*].tags.Name
  full_index = var.things[*].ids[0]
  full_bare  = var.things[*]
  full_twice = var.nested[*].items[*].id
  attr_splat = aws_subnet.private.*.id
  attr_index = aws_subnet.private.*.ids[0]
  attr_legacy = var.things.*.ids.0
  attr_bare  = var.things.*
  splat_after_call = values(var.map)[*].id
  call_attr  = merge(var.a, var.b).key
  tuple_index = [1, 2, 3][1]
  object_attr = { a = 1 }.a
  paren_attr = (var.obj).field
  paren_index = (var.list)[0]
  each_value = each.value.name
  each_key   = each.key
  count_idx  = count.index
  self_ref   = self.private_ip
  path_mod   = path.module
  ws         = terraform.workspace
}
