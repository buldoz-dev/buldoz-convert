"""HCL front: tree-sitter-hcl → hclsyntax-shaped tree."""

from .parser import HclSyntaxError, parse, parse_file

__all__ = ["HclSyntaxError", "parse", "parse_file"]
