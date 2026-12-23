// Command oracle is the parser fidelity oracle of buldoz-convert (dev-only,
// never shipped; docs/plan/tf-convert.md § HCL parsing): it parses every .tf
// and .tfvars file under the directory given with hashicorp/hcl/v2
// (hclsyntax, the reference implementation) and prints one JSON object,
// path relative to that directory → normalized syntax tree, in the
// format buldoz_convert.hcl.dump writes from tree-sitter-hcl's parse. CI
// compares the two over the parser corpus (tests/corpus).
//
// The normalized form keeps what the expression means and drops how it was
// spelled (see buldoz_convert/hcl/dump.py): parentheses are transparent, a
// template of literals is its string, every attribute access, index and
// splat is one chain of steps from its source.
package main

import (
	"encoding/json"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"

	"github.com/hashicorp/hcl/v2"
	"github.com/hashicorp/hcl/v2/hclsyntax"
	"github.com/zclconf/go-cty/cty"
)

type obj = map[string]any

var ops = map[*hclsyntax.Operation]string{
	hclsyntax.OpLogicalOr: "||", hclsyntax.OpLogicalAnd: "&&", hclsyntax.OpLogicalNot: "!",
	hclsyntax.OpEqual: "==", hclsyntax.OpNotEqual: "!=",
	hclsyntax.OpGreaterThan: ">", hclsyntax.OpGreaterThanOrEqual: ">=",
	hclsyntax.OpLessThan: "<", hclsyntax.OpLessThanOrEqual: "<=",
	hclsyntax.OpAdd: "+", hclsyntax.OpSubtract: "-", hclsyntax.OpMultiply: "*",
	hclsyntax.OpDivide: "/", hclsyntax.OpModulo: "%", hclsyntax.OpNegate: "neg",
}

func main() {
	if len(os.Args) != 2 {
		fmt.Fprintln(os.Stderr, "usage: oracle <corpus dir>")
		os.Exit(2)
	}
	root := os.Args[1]
	out := obj{}
	err := filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() || !(strings.HasSuffix(path, ".tf") || strings.HasSuffix(path, ".tfvars")) {
			return err
		}
		rel, _ := filepath.Rel(root, path)
		rel = filepath.ToSlash(rel)
		src, err := os.ReadFile(path)
		if err != nil {
			return err
		}
		file, diags := hclsyntax.ParseConfig(src, rel, hcl.InitialPos)
		if diags.HasErrors() {
			out[rel] = obj{"error": diags.Error()}
		} else {
			out[rel] = body(file.Body.(*hclsyntax.Body))
		}
		return nil
	})
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	enc := json.NewEncoder(os.Stdout)
	enc.SetEscapeHTML(false)
	enc.SetIndent("", " ")
	if err := enc.Encode(out); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func body(b *hclsyntax.Body) obj {
	attrs := obj{}
	for name, a := range b.Attributes {
		attrs[name] = expr(a.Expr)
	}
	blocks := []any{}
	for _, blk := range b.Blocks {
		labels := []any{}
		for _, l := range blk.Labels {
			labels = append(labels, l)
		}
		blocks = append(blocks, obj{"type": blk.Type, "labels": labels, "body": body(blk.Body)})
	}
	return obj{"attrs": attrs, "blocks": blocks}
}

func value(v cty.Value) obj {
	switch {
	case v.IsNull():
		return obj{"null": true}
	case !v.IsKnown():
		return obj{"unknown": true}
	case v.Type() == cty.String:
		return obj{"str": v.AsString()}
	case v.Type() == cty.Number:
		return obj{"num": v.AsBigFloat().Text('f', -1)}
	case v.Type() == cty.Bool:
		return obj{"bool": v.True()}
	}
	return obj{"value": v.GoString()}
}

// chain appends steps to the chain of src (a "get" node), or starts one.
func chain(src obj, steps ...any) obj {
	if src["get"] != nil {
		old := src["steps"].([]any)
		return obj{"get": src["get"], "steps": append(append([]any{}, old...), steps...)}
	}
	return obj{"get": src, "steps": append([]any{}, steps...)}
}

func traversal(t hcl.Traversal) []any {
	steps := []any{}
	for _, s := range t {
		switch s := s.(type) {
		case hcl.TraverseAttr:
			steps = append(steps, obj{"attr": s.Name})
		case hcl.TraverseIndex:
			steps = append(steps, obj{"index": value(s.Key)})
		case hcl.TraverseSplat:
			steps = append(steps, obj{"splat": []any{}})
		default:
			steps = append(steps, obj{"step": fmt.Sprintf("%T", s)})
		}
	}
	return steps
}

// parts: a template's parts, adjacent literals merged and empty ones dropped.
func parts(exprs []hclsyntax.Expression) []any {
	ret := []any{}
	for _, e := range exprs {
		if lit, ok := e.(*hclsyntax.LiteralValueExpr); ok && lit.Val.Type() == cty.String && !lit.Val.IsNull() {
			s := lit.Val.AsString()
			if s == "" {
				continue
			}
			if n := len(ret); n > 0 {
				if prev, ok := ret[n-1].(obj)["lit"]; ok {
					ret[n-1] = obj{"lit": prev.(string) + s}
					continue
				}
			}
			ret = append(ret, obj{"lit": s})
			continue
		}
		ret = append(ret, obj{"interp": expr(e)})
	}
	return ret
}

func template(exprs []hclsyntax.Expression) obj {
	p := parts(exprs)
	if len(p) == 0 {
		return obj{"str": ""}
	}
	if len(p) == 1 {
		if s, ok := p[0].(obj)["lit"]; ok {
			return obj{"str": s}
		}
	}
	return obj{"template": p}
}

func optional(e hclsyntax.Expression) any {
	if e == nil {
		return nil
	}
	return expr(e)
}

func expr(e hclsyntax.Expression) obj {
	switch e := e.(type) {
	case *hclsyntax.LiteralValueExpr:
		return value(e.Val)
	case *hclsyntax.TemplateExpr:
		return template(e.Parts)
	case *hclsyntax.TemplateWrapExpr:
		return obj{"wrap": expr(e.Wrapped)}
	case *hclsyntax.TemplateJoinExpr:
		return obj{"join": expr(e.Tuple)}
	case *hclsyntax.ParenthesesExpr:
		return expr(e.Expression)
	case *hclsyntax.ScopeTraversalExpr:
		return obj{"get": obj{"var": e.Traversal.RootName()}, "steps": traversal(e.Traversal[1:])}
	case *hclsyntax.RelativeTraversalExpr:
		return chain(expr(e.Source), traversal(e.Traversal)...)
	case *hclsyntax.IndexExpr:
		return chain(expr(e.Collection), obj{"index": expr(e.Key)})
	case *hclsyntax.AnonSymbolExpr:
		return obj{"item": true}
	case *hclsyntax.SplatExpr:
		each := expr(e.Each)
		steps := []any{}
		if each["get"] != nil {
			if g, ok := each["get"].(obj); ok && g["item"] == true {
				steps = each["steps"].([]any)
			} else {
				steps = []any{obj{"each": each}}
			}
		} else if each["item"] != true {
			steps = []any{obj{"each": each}}
		}
		return chain(expr(e.Source), obj{"splat": steps})
	case *hclsyntax.FunctionCallExpr:
		args := []any{}
		for _, a := range e.Args {
			args = append(args, expr(a))
		}
		return obj{"call": e.Name, "args": args, "expand": e.ExpandFinal}
	case *hclsyntax.ConditionalExpr:
		return obj{"cond": []any{expr(e.Condition), expr(e.TrueResult), expr(e.FalseResult)}}
	case *hclsyntax.BinaryOpExpr:
		return obj{"op": ops[e.Op], "args": []any{expr(e.LHS), expr(e.RHS)}}
	case *hclsyntax.UnaryOpExpr:
		return obj{"op": ops[e.Op], "args": []any{expr(e.Val)}}
	case *hclsyntax.TupleConsExpr:
		items := []any{}
		for _, i := range e.Exprs {
			items = append(items, expr(i))
		}
		return obj{"tuple": items}
	case *hclsyntax.ObjectConsExpr:
		items := []any{}
		for _, i := range e.Items {
			items = append(items, []any{expr(i.KeyExpr), expr(i.ValueExpr)})
		}
		return obj{"object": items}
	case *hclsyntax.ObjectConsKeyExpr:
		if !e.ForceNonLiteral {
			if kw := hcl.ExprAsKeyword(e.Wrapped); kw != "" {
				return obj{"str": kw}
			}
		}
		return expr(e.Wrapped)
	case *hclsyntax.ForExpr:
		var key any
		if e.KeyVar != "" {
			key = e.KeyVar
		}
		return obj{"for": obj{
			"key": key, "val": e.ValVar, "coll": expr(e.CollExpr),
			"kexpr": optional(e.KeyExpr), "vexpr": expr(e.ValExpr),
			"cond": optional(e.CondExpr), "group": e.Group,
		}}
	}
	return obj{"unsupported": fmt.Sprintf("%T", e)}
}
