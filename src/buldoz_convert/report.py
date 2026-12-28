"""The conversion report (tf-convert § The report): one JSON document,
rendered as text on the terminal and as CONVERSION.md's checklist.
``bdz convert --dry-run`` runs the whole conversion, prints it and writes
nothing.

Deterministic: the same input gives the same document (resources in module
then source order, keys sorted when serialized).
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

from .classify import Classifier

__all__ = ["REPORT_VERSION", "build_report", "render_text"]

REPORT_VERSION = 1
RESOURCE_RUNGS = ("native", "folded", "mechanism", "fallback", "plain", "todo")
DATA_RUNGS = ("backend", "get", "mechanism", "lookup", "remote_state", "todo")
FUNCTION_RUNGS = ("language", "interp", "catalog", "provider", "cel", "by_design", "todo")


def build_report(c: Classifier, root_label: str) -> dict[str, Any]:
    cfg = c.config
    rungs = Counter(r["rung"] for r in c.resources)
    data_rungs = Counter(d["rung"] for d in c.data_sources)
    fn_rungs = Counter(call["rung"] for call in c.calls)
    module_kinds = Counter(m["kind"] for m in c.modules)
    by_name: dict[str, Counter[str]] = {}
    for call in c.calls:
        by_name.setdefault(call["name"], Counter())[call["rung"]] += 1
    differences = [{"kind": kind, "message": message, "resources": sorted(set(addresses))}
                   for (kind, message), addresses in sorted(c.differences.items())]
    human = [h.to_json() for h in c.human]
    return {
        "convert_report": REPORT_VERSION,
        "source": {
            "root": root_label,
            "files": sum(len(m.files) for m in cfg.modules()),
            "modules": len(cfg.modules()),
            "sources_hash": cfg.sources_hash,
            "tfvars": cfg.tfvars_files,
            "envs": sorted(cfg.envs),
        },
        "summary": {
            "resources": {k: rungs.get(k, 0) for k in RESOURCE_RUNGS},
            "data_sources": {k: data_rungs.get(k, 0) for k in DATA_RUNGS},
            "modules": {k: module_kinds.get(k, 0) for k in ("local", "registry", "git", "other")},
            "functions": {k: fn_rungs.get(k, 0) for k in FUNCTION_RUNGS},
            "needs_a_human": len(human),
        },
        "resources": c.resources,
        "data_sources": c.data_sources,
        "modules": c.modules,
        "variables": c.variables,
        "providers": c.providers,
        "blocks": c.blocks,
        "functions": {name: dict(sorted(counts.items())) for name, counts in sorted(by_name.items())},
        "needs_a_human": human,
        "behaviour_differences": differences,
        "diagnostics": c.diagnostics,
        "tfmaps": dict(sorted(c.registries.tfmap_hashes().items())),
    }


def to_json(report: dict[str, Any]) -> str:
    return json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _counts(d: dict[str, int]) -> str:
    parts = [f"{n} {k}" for k, n in d.items() if n]
    return ", ".join(parts) if parts else "none"


def _instances(inst: dict[str, Any]) -> str:
    kind = inst.get("kind", "single")
    if kind == "single":
        return ""
    status = inst.get("status")
    if status == "error":
        return f"{kind}: error"
    if "count" in inst:
        value = str(inst["count"])
    elif "keys" in inst:
        value = f"{len(inst['keys'])} key(s)"
    else:
        value = "unknown"
    return f"{kind}: {value} ({status})"


def _target(r: dict[str, Any]) -> str:
    t = r.get("target", {})
    if "type" in t and "mechanism" not in t:
        text = t["type"]
        if t.get("extra"):
            text += " + " + ", ".join(e["type"] for e in t["extra"])
        return text
    if "parent" in t:
        return f"→ {t['parent']} {'/'.join(t['property'])}"
    if "mechanism" in t:
        return f"mechanism {t['mechanism']}"
    if "backend" in t:
        return "backend facts"
    return ""


def render_text(report: dict[str, Any]) -> str:
    s = report["summary"]
    src = report["source"]
    program = report.get("program") or {}
    if program.get("written"):
        head = (f"bdz convert: {src['root']} ({src['files']} file(s), {src['modules']} module(s)) → "
                f"{program['out']} ({len(program['files'])} file(s) written)")
    else:
        head = f"bdz convert --dry-run: {src['root']} ({src['files']} file(s), {src['modules']} module(s)); nothing written"
    lines = [head, ""]
    lines.append(f"Resources:     {_counts(s['resources'])}")
    lines.append(f"Data sources:  {_counts(s['data_sources'])}")
    lines.append(f"Modules:       {_counts(s['modules'])}")
    lines.append(f"Functions:     {_counts(s['functions'])}")
    rows = report["resources"] + report["data_sources"]
    if rows:
        lines += ["", "Resources and data sources"]
        width = max(len(r["address"]) for r in rows)
        at = max(len(r["origin"]) for r in rows)
        for r in rows:
            extra = _instances(r.get("instances", {}))
            reason = f"  ({r['reason']})" if r.get("reason") else ""
            tfmap = "  [tfmap generated]" if r.get("tfmap") == "generated" else ""
            text = f"  {r['origin']:<{at}} {r['address']:<{width}}  {r['rung']:<9} {_target(r)}"
            lines.append((text + (f"  {extra}" if extra else "") + reason + tfmap).rstrip())
    if report["modules"]:
        lines += ["", "Module calls"]
        at = max(len(m["origin"]) for m in report["modules"])
        for m in report["modules"]:
            status = f" — {m['status']}" if m.get("status") else ""
            extra = _instances(m.get("instances", {}))
            lines.append(f"  {m['origin']:<{at}} {m['address']}  {m['kind']} {m['source']}"
                         + (f"  {extra}" if extra else "") + status)
    human = report["needs_a_human"]
    if human:
        lines += ["", f"Needs a human ({len(human)})"]
        for h in human:
            where = f"{h['origin']} " if h.get("origin") else ""
            who = f"{h['address']}: " if h.get("address") and not h["message"].startswith(h["address"]) else ""
            lines.append(f"  - {where}{who}{h['message']}")
    diffs = report["behaviour_differences"]
    if diffs:
        lines += ["", "Behaviour differences"]
        for d in diffs:
            lines.append(f"  - {d['message']} ({', '.join(d['resources'])})")
    diags = report["diagnostics"]
    if diags:
        lines += ["", "Diagnostics"]
        for d in diags:
            where = f"{d['origin']}: " if d.get("origin") else ""
            lines.append(f"  {d['severity']}: {where}{d['message']}")
    return "\n".join(lines) + "\n"
