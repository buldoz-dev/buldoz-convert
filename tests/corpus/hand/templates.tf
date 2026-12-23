# Templates: escapes, interpolation, directives, strip markers, heredocs.
locals {
  plain       = "hello"
  empty       = ""
  escapes     = "tab\tnl\ncr\rquote\"backslash\\"
  unicode     = "\u00e9t\u00E9 \U0001F600"
  literal_dollar = "$${not_interp} and %%{not_directive} and $ alone and % alone"
  dollar_brace   = "cost: $5 {x} 100%"
  interp      = "a-${var.name}-b"
  only_interp = "${var.name}"
  two_interps = "${var.a}${var.b}"
  nested      = "outer ${upper("inner ${var.x} end")} done"
  spaces      = "  lead ${var.x}  trail  "
  strip_both  = "a   ${~ var.x ~}   b"
  strip_left  = "a   ${~var.x}   b"
  strip_right = "a   ${var.x~}   b"
  if_dir      = "%{ if var.on }on%{ else }off%{ endif }"
  if_no_else  = "x%{ if var.on } y%{ endif }z"
  if_strip    = "x  %{~ if var.on ~}  y  %{~ endif ~}  z"
  for_dir     = "%{ for i, v in var.list }${i}=${v},%{ endfor }"
  for_strip   = "[%{ for v in var.list ~} ${v} %{~ endfor }]"
  nested_dir  = "%{ for v in var.list }%{ if v != "" }${v}%{ endif }%{ endfor }"
  empty_if    = "%{ if var.on }%{ endif }"
  interp_cond = "${var.on ? "yes" : "no"}"
  interp_ops  = "${1 + 2 * 3}"
}

locals {
  heredoc = <<EOT
line one
  line two ${var.x}
$${escaped} \n stays
EOT

  flush = <<-EOT
    four
      six
    four ${var.x}

    after blank
    EOT

  flush_interp_start = <<-EOT
    ${var.x} at start
      indented
    EOT

  flush_blank_spaces = <<-EOT
      a
   
      b
    EOT

  heredoc_dirs = <<EOT
%{ for v in var.list ~}
  - ${v}
%{ endfor ~}
done
EOT

  heredoc_strip_lines = <<EOT
start %{~ if true ~}

   kept
%{~ endif }
end
EOT

  empty_heredoc = <<EOT
EOT

  json_heredoc = <<-JSON
    {
      "Version": "2012-10-17",
      "Statement": [{"Effect": "Allow", "Resource": "${var.arn}"}]
    }
  JSON
}
